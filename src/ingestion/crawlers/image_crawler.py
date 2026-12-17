"""Image crawler: saves the main images of a notice/article page for later OCR.

Flow for one source:
1. Download the registered URL into a probe folder and sniff its real type.
2. If it is an image file, keep it as ``img-001.<ext>``.
3. If it is an HTML page, collect ``<img>`` URLs inside the article container
   (selector per domain in the config), filter junk, download, validate with
   Pillow, de-duplicate by hash and save as ``img-001.<ext>`` ...
4. Write a Markdown stub with ``ocr_status: pending`` (OCR runs later).

CLI for single-source testing:
    python -m src.ingestion.crawlers.image_crawler --id estjt-rag-006
"""
from __future__ import annotations

import argparse
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag
from PIL import Image, UnidentifiedImageError

from .common import (
    STATUS_NEEDS_REVIEW,
    CrawlResult,
    SourceRow,
    base_meta,
    configure_logging,
    failed_status,
    load_config,
    load_register,
    sha256_file,
    write_ocr_pending_stub,
)
from .html_crawler import extract_canonical_url, extract_published_at, extract_title
from .net import DownloadedFile, DomainRateLimiter, build_session, download_file, sniff_file_type

LOGGER = logging.getLogger(__name__)

SAVEABLE_TYPES = {"png": ".png", "jpg": ".jpg", "webp": ".webp"}  # gif is junk by policy
PROBE_DIR_NAME = "_probe"
_SRCSET_ITEM = re.compile(r"(\S+)\s+(\d+)w")


@dataclass(frozen=True)
class ImageCandidate:
    """An image found in a page, with the size declared in the HTML (0 if unknown)."""

    url: str
    declared_width: int
    declared_height: int


def _to_int(value: Any) -> int:
    """Parse an HTML width/height attribute ('728', '728px') or return 0."""
    match = re.match(r"\s*(\d+)", str(value or ""))
    return int(match.group(1)) if match else 0


def best_image_url(img: Tag) -> str:
    """Pick the best URL of an ``<img>``: largest ``srcset`` entry, else ``data-src``/``src``.

    Args:
        img: The image element.

    Returns:
        URL string (possibly relative) or an empty string.
    """
    for attr in ("srcset", "data-srcset"):
        entries = _SRCSET_ITEM.findall(img.get(attr, ""))
        if entries:
            return max(entries, key=lambda entry: int(entry[1]))[0]
    return (img.get("data-src") or img.get("data-lazy-src") or img.get("src") or "").strip()


def find_image_container(soup: BeautifulSoup, domain_cfg: dict[str, Any]) -> tuple[Tag, bool]:
    """Find the element whose images belong to the article.

    Args:
        soup: Parsed page.
        domain_cfg: Per-domain image config (``container_selector``).

    Returns:
        Tuple of (element, matched_configured_selector). Falls back to
        ``<main>``, then ``<body>``, then the whole document.
    """
    selector = domain_cfg.get("container_selector")
    if selector:
        element = soup.select_one(selector)
        if element is not None:
            return element, True
    return soup.select_one("main") or soup.body or soup, False


def is_candidate_image(url: str, width: int, height: int, cfg: dict[str, Any]) -> bool:
    """Decide whether an image URL is worth downloading.

    Args:
        url: Absolute image URL.
        width: Declared width (0 = unknown, not filtered here).
        height: Declared height (0 = unknown, not filtered here).
        cfg: Crawl config (``image`` section).

    Returns:
        False for junk URL patterns or declared sizes below the minimum.
    """
    image_cfg = cfg["image"]
    lowered = url.lower()
    if any(pattern.lower() in lowered for pattern in image_cfg["skip_url_patterns"]):
        return False
    if width and width < image_cfg["min_width"]:
        return False
    if height and height < image_cfg["min_height"]:
        return False
    return True


def collect_image_urls(
    container: Tag, base_url: str, cfg: dict[str, Any]
) -> list[ImageCandidate]:
    """List candidate images inside a container, in document order, without duplicates.

    Args:
        container: Element to search.
        base_url: Page URL used to resolve relative image URLs.
        cfg: Crawl config.

    Returns:
        Filtered candidates (see :func:`is_candidate_image`).
    """
    candidates: list[ImageCandidate] = []
    seen: set[str] = set()
    for img in container.find_all("img"):
        raw_url = best_image_url(img)
        if not raw_url or raw_url.startswith("data:"):
            continue
        url = urljoin(base_url, raw_url)
        width, height = _to_int(img.get("width")), _to_int(img.get("height"))
        if url in seen or not is_candidate_image(url, width, height, cfg):
            continue
        seen.add(url)
        candidates.append(ImageCandidate(url, width, height))
    return candidates[: cfg["image"]["max_images_per_source"]]


def _is_valid_image(path: Path, min_width: int, min_height: int) -> bool:
    """True if Pillow can fully decode the file and it meets the minimum size."""
    try:
        with Image.open(path) as image:
            width, height = image.size
            image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        LOGGER.warning("Rejected %s: not a valid image (%s)", path.name, error)
        return False
    return width >= min_width and height >= min_height


def save_images(
    candidates: list[ImageCandidate],
    dest_dir: Path,
    session: requests.Session,
    limiter: DomainRateLimiter,
    cfg: dict[str, Any],
) -> list[Path]:
    """Download candidates and keep only valid, unique, large-enough images.

    Files are named ``img-001.<ext>`` in order. Download errors on one image are
    logged and skipped.

    Args:
        candidates: Images to fetch.
        dest_dir: Output folder (created; emptied of old images first).
        session: HTTP session.
        limiter: Per-domain rate limiter.
        cfg: Crawl config.

    Returns:
        Paths of saved images.
    """
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    tmp_dir = dest_dir / "_download"
    tmp_dir.mkdir(parents=True)
    saved: list[Path] = []
    seen_hashes: set[str] = set()
    image_cfg = cfg["image"]
    for candidate in candidates:
        try:
            downloaded = download_file(session, candidate.url, tmp_dir, limiter, filename="candidate.bin")
        except (requests.RequestException, ValueError) as error:
            LOGGER.warning("Skipping image %s: %s", candidate.url, error)
            continue
        kept = _keep_image(downloaded, dest_dir, len(saved) + 1, seen_hashes, image_cfg)
        if kept is not None:
            saved.append(kept)
        downloaded.path.unlink(missing_ok=True)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return saved


def _keep_image(
    downloaded: DownloadedFile, dest_dir: Path, index: int, seen_hashes: set[str], image_cfg: dict[str, Any]
) -> Path | None:
    """Validate one downloaded file and move it to ``img-NNN.<ext>``; None if rejected."""
    extension = SAVEABLE_TYPES.get(sniff_file_type(downloaded.path))
    if extension is None:
        LOGGER.info("Skipping %s: unsupported image type", downloaded.final_url)
        return None
    if downloaded.sha256 in seen_hashes:
        return None
    if not _is_valid_image(downloaded.path, image_cfg["min_width"], image_cfg["min_height"]):
        return None
    seen_hashes.add(downloaded.sha256)
    target = dest_dir / f"img-{index:03d}{extension}"
    shutil.move(str(downloaded.path), target)
    return target


def _save_direct_image(probe_file: Path, images_dir: Path, file_type: str) -> list[Path]:
    """Keep a registered URL that is itself an image file."""
    extension = SAVEABLE_TYPES.get(file_type)
    if extension is None:
        return []
    if images_dir.exists():
        shutil.rmtree(images_dir)
    images_dir.mkdir(parents=True)
    target = images_dir / f"img-001{extension}"
    shutil.move(str(probe_file), target)
    return [target]


def crawl_image(
    row: SourceRow, cfg: dict[str, Any], session: requests.Session, limiter: DomainRateLimiter
) -> CrawlResult:
    """Crawl one image source: save its images and write the OCR-pending stub.

    Args:
        row: Source row (``content_type`` should be ``image``).
        cfg: Crawl config.
        session: HTTP session.
        limiter: Per-domain rate limiter.

    Returns:
        ``ok_ocr_pending`` on success, ``needs_review`` if no image was chosen
        or a fallback container was used, or a ``failed_*`` result.
    """
    raw_dir = Path(cfg["paths"]["raw_dir"]) / row.source_id
    images_dir = raw_dir / "images"
    probe_dir = raw_dir / PROBE_DIR_NAME
    meta = base_meta(cfg)
    try:
        shutil.rmtree(probe_dir, ignore_errors=True)
        probe = download_file(session, row.url, probe_dir, limiter, filename="probe.bin")
        file_type = sniff_file_type(probe.path)
        meta.update(raw_sha256=probe.sha256, canonical_url=probe.final_url)
        notes: list[str] = []
        if file_type in SAVEABLE_TYPES:
            saved = _save_direct_image(probe.path, images_dir, file_type)
        elif file_type == "html":
            html = probe.path.read_text(encoding="utf-8", errors="replace")
            saved, notes = _crawl_page_images(row, html, probe.final_url, images_dir, session, limiter, cfg, meta)
        else:
            return CrawlResult.from_row(row, failed_status("unsupported_type"), f"unexpected file type: {file_type}")
    except requests.RequestException as error:
        return CrawlResult.from_row(row, failed_status("http"), f"{type(error).__name__}: {error}")
    except Exception as error:  # keep the batch alive
        LOGGER.exception("%s: image crawl failed", row.source_id)
        return CrawlResult.from_row(row, failed_status("parse"), f"{type(error).__name__}: {error}")
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)

    if not saved:
        return CrawlResult.from_row(row, STATUS_NEEDS_REVIEW, "no suitable images found")
    result = write_ocr_pending_stub(row, images_dir, meta, Path(cfg["paths"]["markdown_dir"]))
    if notes and result.status != STATUS_NEEDS_REVIEW:
        result.status, result.needs_review, result.message = STATUS_NEEDS_REVIEW, True, "; ".join(notes)
    return result


def _crawl_page_images(
    row: SourceRow, html: str, page_url: str, images_dir: Path, session: requests.Session,
    limiter: DomainRateLimiter, cfg: dict[str, Any], meta: dict[str, Any],
) -> tuple[list[Path], list[str]]:
    """Parse an HTML page, fill ``meta`` with page metadata and save its images."""
    soup = BeautifulSoup(html, "lxml")
    html_domain_cfg = cfg["html"]["domains"].get(row.domain, {})
    container, matched = find_image_container(soup, cfg["image"]["domains"].get(row.domain, {}))
    meta.update(
        source_title=extract_title(soup, html_domain_cfg, cfg["html"]["title_separators"]),
        canonical_url=extract_canonical_url(soup, page_url),
        published_at=extract_published_at(soup, container),
    )
    notes = [] if matched else ["image container selector not matched; used <main>/<body> fallback"]
    candidates = collect_image_urls(container, page_url, cfg)
    LOGGER.info("%s: %d candidate image(s)", row.source_id, len(candidates))
    return save_images(candidates, images_dir, session, limiter, cfg), notes


def main() -> None:
    """CLI: crawl one image source by id (for single-source testing)."""
    parser = argparse.ArgumentParser(description="Crawl one image source from the register.")
    parser.add_argument("--id", required=True, dest="source_id")
    parser.add_argument("--url", help="Override the registered URL (e.g. to test a direct image link).")
    parser.add_argument("--config", type=Path, default=Path("config/crawl_config.yaml"))
    args = parser.parse_args()

    cfg = load_config(args.config)
    configure_logging(Path(cfg["paths"]["log_file"]))
    rows, _ = load_register(Path(cfg["paths"]["register_csv"]), cfg)
    row = next((r for r in rows if r.source_id == args.source_id), None)
    if row is None or row.content_type != "image":
        raise SystemExit(f"No image row with source_id {args.source_id!r}")
    if args.url:
        row = SourceRow(**{**row.__dict__, "url": args.url})
    limiter = DomainRateLimiter(cfg["http"]["min_delay_per_domain_s"])
    result = crawl_image(row, cfg, build_session(cfg), limiter)
    LOGGER.info("%s -> %s %s", result.source_id, result.status, result.message)
    print(result.to_manifest_row())


if __name__ == "__main__":
    main()
