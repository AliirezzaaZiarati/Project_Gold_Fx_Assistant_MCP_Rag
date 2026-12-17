"""HTML crawler: turns one registered web page into a clean Markdown file.

Main-content detection uses three layers, in order:
1. CSS selectors registered per domain in ``config/crawl_config.yaml``.
2. ``trafilatura`` generic main-text extraction.
3. If the text is still too short, the row is marked ``needs_review``
   (the Markdown is still written so it can be inspected).

CLI for single-source testing:
    python -m src.ingestion.crawlers.html_crawler --id estjt-rag-022
"""
from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path
from typing import Any

import requests
import trafilatura
from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

from .common import (
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    CrawlResult,
    SourceRow,
    base_meta,
    configure_logging,
    domain_of,
    failed_status,
    load_config,
    load_register,
    result_from_markdown,
    write_markdown,
)
from .net import DomainRateLimiter, build_session

LOGGER = logging.getLogger(__name__)

METHOD_CSS = "css_selector"
METHOD_TRAFILATURA = "trafilatura"


def fetch_html(session: requests.Session, url: str, limiter: DomainRateLimiter) -> tuple[str, str]:
    """Download a page and decode it to text.

    This is the single place that talks to the network, so a different fetch
    backend (for example a browser or Firecrawl) can replace it later.

    Args:
        session: HTTP session.
        url: Page URL.
        limiter: Per-domain rate limiter.

    Returns:
        Tuple of (HTML text, final URL after redirects).

    Raises:
        requests.RequestException: On network or HTTP errors.
        ValueError: If the response is not HTML.
    """
    limiter.wait(domain_of(url))
    response = session.get(url, allow_redirects=True)
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").lower()
    if "html" not in content_type and response.content.lstrip()[:1] != b"<":
        raise ValueError(f"Response is not HTML (Content-Type: {content_type!r})")
    # requests falls back to ISO-8859-1 when no charset is sent; these sites use UTF-8.
    encoding = response.encoding
    if not encoding or encoding.lower() == "iso-8859-1":
        encoding = "utf-8"
    return response.content.decode(encoding, errors="replace"), response.url


def select_main_container(soup: BeautifulSoup, domain_cfg: dict[str, Any]) -> Tag | None:
    """Find the main content element using the domain's registered selectors.

    Args:
        soup: Parsed page.
        domain_cfg: Per-domain config (``main_selectors`` list).

    Returns:
        The first matching element with non-empty text, or None.
    """
    for selector in domain_cfg.get("main_selectors") or []:
        element = soup.select_one(selector)
        if element is not None and element.get_text(strip=True):
            return element
    return None


def _clean_text(text: str) -> str:
    """Collapse whitespace runs in a short text value."""
    return " ".join(text.replace("\xa0", " ").split())


def _strip_site_suffix(title: str, separators: list[str]) -> str:
    """Remove a trailing site name such as `` | Site`` from a <title> value."""
    for separator in separators:
        if separator in title:
            return title.rsplit(separator, 1)[0]
    return title


def extract_title(soup: BeautifulSoup, domain_cfg: dict[str, Any], separators: list[str]) -> str:
    """Pick the page title: configured selector, first h1, og:title, then <title>.

    Args:
        soup: Parsed page.
        domain_cfg: Per-domain config (optional ``title_selector``).
        separators: Separators used to strip the site name from <title>.

    Returns:
        Title text, or an empty string if none was found.
    """
    selector = domain_cfg.get("title_selector")
    candidates: list[str] = []
    for element in ([soup.select_one(selector)] if selector else []) + [soup.find("h1")]:
        if element is not None:
            candidates.append(element.get_text(" ", strip=True))
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        candidates.append(_strip_site_suffix(og_title["content"], separators))
    if soup.title and soup.title.string:
        candidates.append(_strip_site_suffix(soup.title.string, separators))
    for candidate in candidates:
        cleaned = _clean_text(candidate)
        if cleaned:
            return cleaned
    return ""


def extract_canonical_url(soup: BeautifulSoup, fallback_url: str) -> str:
    """Return the ``rel=canonical`` URL, or ``fallback_url`` if absent."""
    link = soup.find("link", rel="canonical")
    href = (link.get("href") or "").strip() if link else ""
    return href or fallback_url


def extract_published_at(soup: BeautifulSoup, container: Tag | None) -> str | None:
    """Best-effort publication date (ISO string as written), else None.

    Looks at ``article:published_time`` and ``datePublished`` metadata, then at
    ``datePublished`` inside JSON-LD scripts, then at a ``<time datetime>``
    element inside the main container. The modified time is deliberately ignored.

    Args:
        soup: Parsed page.
        container: Main content element, if known.

    Returns:
        Date string or None.
    """
    for attrs in ({"property": "article:published_time"}, {"itemprop": "datePublished"}):
        meta = soup.find("meta", attrs=attrs)
        if meta and meta.get("content"):
            return meta["content"].strip()
    for script in soup.find_all("script", type="application/ld+json"):
        match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script.string or "")
        if match:
            return match.group(1).strip()
    if container is not None:
        time_tag = container.find("time", attrs={"datetime": True})
        if time_tag:
            return time_tag["datetime"].strip()
    return None


def clean_container(container: Tag, exclude_selectors: list[str]) -> Tag:
    """Remove unwanted elements (scripts, share boxes, related news, ads) in place.

    Args:
        container: Main content element.
        exclude_selectors: CSS selectors of elements to drop.

    Returns:
        The same container, cleaned.
    """
    for selector in exclude_selectors:
        for element in container.select(selector):
            element.decompose()
    return container


def html_to_markdown(container: Tag) -> str:
    """Convert an element to Markdown, keeping headings, lists and tables.

    Links keep their text only and images are dropped; non-breaking spaces
    become normal spaces and blank-line runs are collapsed. Letters and digits
    are not normalised (that belongs to the ingestion step).

    Args:
        container: Cleaned content element.

    Returns:
        Markdown text.
    """
    markdown = markdownify(
        str(container), heading_style="ATX", strip=["a", "img"],
        escape_asterisks=False, escape_underscores=False,  # keep formulas such as a*b/c as written
    )
    markdown = markdown.replace("\xa0", " ")
    # <br>-separated text leaves one stray leading space per line; drop exactly one.
    lines = [re.sub(r"^ (?=\S)", "", line.rstrip()) for line in markdown.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def drop_leading_title(body: str, title: str) -> str:
    """Remove a first heading line that merely repeats the title."""
    first_line, _, rest = body.partition("\n")
    if _clean_text(first_line.lstrip("# ")) == title:
        return rest.strip()
    return body


def _extract_with_trafilatura(html: str) -> str:
    """Layer 2: generic main-text extraction as Markdown ('' on failure)."""
    return trafilatura.extract(
        html, output_format="markdown", include_tables=True, include_links=False, favor_recall=True
    ) or ""


def crawl_html(
    row: SourceRow, cfg: dict[str, Any], session: requests.Session, limiter: DomainRateLimiter
) -> CrawlResult:
    """Crawl one HTML source and write its Markdown file.

    Args:
        row: Source row (``content_type`` should be ``html``).
        cfg: Crawl config.
        session: HTTP session.
        limiter: Per-domain rate limiter.

    Returns:
        ``ok`` or ``needs_review`` result (the file is written in both cases
        when there is any text), or a ``failed_*`` result.
    """
    html_cfg = cfg["html"]
    domain_cfg = html_cfg["domains"].get(row.domain, {})
    try:
        meta = base_meta(cfg)
        html, final_url = fetch_html(session, row.url, limiter)
    except requests.RequestException as error:
        return CrawlResult.from_row(row, failed_status("http"), f"{type(error).__name__}: {error}")
    except ValueError as error:
        return CrawlResult.from_row(row, failed_status("unsupported_type"), str(error))

    try:
        soup = BeautifulSoup(html, "lxml")
        title = extract_title(soup, domain_cfg, html_cfg["title_separators"])
        canonical = extract_canonical_url(soup, final_url)
        container = select_main_container(soup, domain_cfg)
        published_at = extract_published_at(soup, container)
        if container is not None:
            exclude = list(html_cfg["default_exclude_selectors"]) + list(domain_cfg.get("exclude_selectors") or [])
            body = html_to_markdown(clean_container(container, exclude))
            method = METHOD_CSS
        else:
            LOGGER.warning("%s: no configured selector matched, using trafilatura", row.source_id)
            body = _extract_with_trafilatura(html)
            method = METHOD_TRAFILATURA
    except Exception as error:  # parser errors must not stop the batch
        LOGGER.exception("%s: parsing failed", row.source_id)
        return CrawlResult.from_row(row, failed_status("parse"), f"{type(error).__name__}: {error}")

    body = drop_leading_title(body, title)
    if not body.strip():
        return CrawlResult.from_row(row, STATUS_NEEDS_REVIEW, "no main text found by any layer")

    meta.update(
        extraction_method=method, source_title=title, canonical_url=canonical,
        published_at=published_at, raw_sha256=None,
    )
    full_body = f"# {title}\n\n{body}" if title else body
    md_path, content_hash = write_markdown(row, full_body, meta, Path(cfg["paths"]["markdown_dir"]))
    status, message = STATUS_OK, ""
    if len(body) < html_cfg["min_chars"]:
        status, message = STATUS_NEEDS_REVIEW, f"body too short ({len(body)} < {html_cfg['min_chars']} chars)"
    elif method != METHOD_CSS:
        status, message = STATUS_NEEDS_REVIEW, "no configured selector matched; used generic extraction"
    return result_from_markdown(row, md_path, content_hash, meta, status=status, message=message)


def main() -> None:
    """CLI: crawl one html source by id (for single-source testing)."""
    parser = argparse.ArgumentParser(description="Crawl one HTML source from the register.")
    parser.add_argument("--id", required=True, dest="source_id")
    parser.add_argument("--config", type=Path, default=Path("config/crawl_config.yaml"))
    args = parser.parse_args()

    cfg = load_config(args.config)
    configure_logging(Path(cfg["paths"]["log_file"]))
    rows, _ = load_register(Path(cfg["paths"]["register_csv"]), cfg)
    row = next((r for r in rows if r.source_id == args.source_id), None)
    if row is None or row.content_type != "html":
        raise SystemExit(f"No html row with source_id {args.source_id!r}")
    limiter = DomainRateLimiter(cfg["http"]["min_delay_per_domain_s"])
    result = crawl_html(row, cfg, build_session(cfg), limiter)
    LOGGER.info("%s -> %s %s", result.source_id, result.status, result.message)
    print(result.to_manifest_row())


if __name__ == "__main__":
    main()
