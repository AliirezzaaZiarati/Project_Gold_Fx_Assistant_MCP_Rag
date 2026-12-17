"""Shared helpers for the phase-0 crawlers.

Data classes, register loading, config/logging, hashing, file-name safety and
atomic Markdown writing (including the OCR-pending stub). Network and file-type
helpers live in ``net.py``.
"""
from __future__ import annotations

import csv
import hashlib
import logging
import os
import re
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

# Crawl statuses (see the manifest contract in the plan).
STATUS_OK = "ok"
STATUS_OK_OCR_PENDING = "ok_ocr_pending"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_SKIPPED_RATE = "skipped_rate_source"
STATUS_SKIPPED_NOT_APPROVED = "skipped_not_approved"
STATUS_SKIPPED_ROUTE = "skipped_non_crawl_route"
STATUS_SKIPPED_DONE = "skipped_already_done"
SUCCESS_STATUSES = (STATUS_OK, STATUS_OK_OCR_PENDING)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
REQUIRED_META_KEYS = ("extraction_method", "crawler_version", "retrieved_at")
OCR_PENDING_PLACEHOLDER = "<!-- OCR pending: text will be added by the OCR step -->"

# Windows rules: forbidden characters and reserved device names.
_FORBIDDEN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"con", "prn", "aux", "nul"}
_RESERVED_NAMES |= {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
_MAX_FILENAME_LENGTH = 120


def failed_status(reason: str) -> str:
    """Build a failure status string.

    Args:
        reason: Short reason slug, e.g. ``http`` or ``parse``.

    Returns:
        Status such as ``failed_http``.
    """
    return f"failed_{reason}"


# --------------------------------------------------------------------------
# Data classes
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class SourceRow:
    """One validated row of the source register."""

    source_id: str
    url: str
    publisher: str
    purpose: str
    content_type: str
    pdf_type: str
    access_route: str
    permission_status: str
    permission_evidence: str
    check_date: str

    @property
    def domain(self) -> str:
        """Lower-case host name of the registered URL."""
        return domain_of(self.url)


@dataclass(frozen=True)
class RegisterIssue:
    """A problem found while validating one register row."""

    line_no: int
    source_id: str
    message: str


@dataclass
class CrawlResult:
    """Outcome of crawling one source row; one manifest row per instance."""

    source_id: str
    content_type: str
    status: str
    message: str = ""
    source_uri: str = ""
    canonical_url: str = ""
    source_title: str = ""
    retrieved_at: str = ""
    content_hash: str = ""
    raw_sha256: str = ""
    md_path: str = ""
    raw_dir: str = ""
    n_assets: int = 0
    extraction_method: str = ""
    needs_review: bool = False
    duration_s: float = 0.0

    @classmethod
    def from_row(cls, row: SourceRow, status: str, message: str = "") -> CrawlResult:
        """Create a minimal result (skips and failures) for a source row.

        Args:
            row: The source row.
            status: Status string.
            message: Optional human-readable detail.

        Returns:
            A CrawlResult with identity fields filled.
        """
        return cls(
            source_id=row.source_id,
            content_type=row.content_type,
            status=status,
            message=message,
            source_uri=row.url,
            needs_review=status == STATUS_NEEDS_REVIEW,
        )

    def to_manifest_row(self) -> dict[str, Any]:
        """Return the result as a dict ordered like the manifest columns."""
        return asdict(self)


MANIFEST_COLUMNS: tuple[str, ...] = tuple(f.name for f in fields(CrawlResult))


# --------------------------------------------------------------------------
# Config, logging, small utilities
# --------------------------------------------------------------------------
def load_config(path: Path) -> dict[str, Any]:
    """Load the YAML crawl config.

    Args:
        path: Path to ``crawl_config.yaml``.

    Returns:
        Parsed configuration dictionary.
    """
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def configure_logging(log_file: Path, level: int = logging.INFO) -> None:
    """Log to the console and to a UTF-8 file.

    Args:
        log_file: Destination log file (parent folders are created).
        level: Logging level.
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(log_file, encoding="utf-8")],
        force=True,
    )


def domain_of(url: str) -> str:
    """Return the lower-case host of a URL."""
    return urlparse(url).netloc.lower()


def now_iso() -> str:
    """Current local time as ISO 8601 with timezone offset."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    """SHA-256 hex digest of a text encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """SHA-256 hex digest of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def display_path(path: Path) -> str:
    """Path as a POSIX string, relative to the working directory if possible."""
    resolved = path.resolve()
    try:
        return resolved.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def sanitize_filename(name: str) -> str:
    """Make a file name safe on Windows.

    Replaces forbidden characters, strips trailing dots/spaces, prefixes reserved
    device names and truncates long names while keeping the suffix.

    Args:
        name: Raw file name (no directory part).

    Returns:
        A safe, non-empty file name.
    """
    cleaned = _FORBIDDEN_CHARS.sub("_", name).strip(" .")
    if not cleaned:
        return "file"
    stem, suffix = Path(cleaned).stem, Path(cleaned).suffix
    if stem.lower() in _RESERVED_NAMES:
        stem = f"_{stem}"
    stem = stem[: max(1, _MAX_FILENAME_LENGTH - len(suffix))].rstrip(" .")
    return (stem or "file") + suffix


def write_text_atomic(path: Path, text: str) -> None:
    """Write UTF-8 text through a temp file and ``os.replace``.

    Args:
        path: Final file path (parent folders are created).
        text: Content to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------
# Register loading
# --------------------------------------------------------------------------
def load_register(path: Path, cfg: dict[str, Any]) -> tuple[list[SourceRow], list[RegisterIssue]]:
    """Read and validate the source register CSV.

    Invalid rows are excluded and reported as issues; the first of two rows
    sharing a ``source_id`` is kept.

    Args:
        path: Register CSV path (read as ``utf-8-sig``).
        cfg: Crawl config (column mapping and allowed values).

    Returns:
        Tuple of (valid rows, issues).

    Raises:
        ValueError: If a mapped column is missing from the CSV header.
    """
    cols = cfg["register_columns"]
    values = cfg["values"]
    allowed_types = set(values["content_types"])
    allowed_pdf_types = {values["pdf_type_text"], values["pdf_type_scanned"]}
    rows: list[SourceRow] = []
    issues: list[RegisterIssue] = []
    first_seen: dict[str, int] = {}

    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [name for name in cols.values() if name not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"Register is missing columns: {missing}")
        for line_no, raw in enumerate(reader, start=2):
            data = {key: (raw.get(col) or "").strip() for key, col in cols.items()}
            problem = _validate_row(data, allowed_types, allowed_pdf_types)
            if not problem and data["source_id"] in first_seen:
                problem = f"duplicate source_id (first seen at line {first_seen[data['source_id']]})"
            if problem:
                issues.append(RegisterIssue(line_no, data["source_id"], problem))
                continue
            first_seen[data["source_id"]] = line_no
            rows.append(SourceRow(**data))
    return rows, issues


def _validate_row(data: dict[str, str], allowed_types: set[str], allowed_pdf_types: set[str]) -> str:
    """Return a problem description for a register row, or an empty string."""
    if not data["source_id"]:
        return "empty source_id"
    if urlparse(data["url"]).scheme not in ("http", "https"):
        return f"empty or non-http url: {data['url']!r}"
    if data["content_type"] not in allowed_types:
        return f"unknown content_type: {data['content_type']!r}"
    if data["content_type"] == "pdf" and data["pdf_type"] not in allowed_pdf_types:
        return f"unknown pdf_type: {data['pdf_type']!r}"
    return ""


# --------------------------------------------------------------------------
# Markdown output
# --------------------------------------------------------------------------
def base_meta(cfg: dict[str, Any]) -> dict[str, Any]:
    """Start a metadata dict with the fields every crawler must set.

    Args:
        cfg: Crawl config.

    Returns:
        Dict with ``crawler_version`` and ``retrieved_at`` (call at fetch time).
    """
    return {"crawler_version": cfg["crawler_version"], "retrieved_at": now_iso()}


def markdown_path(source_id: str, md_dir: Path) -> Path:
    """Path of the Markdown file for a source id."""
    return md_dir / f"{sanitize_filename(source_id)}.md"


def build_front_matter(row: SourceRow, extra_meta: dict[str, Any], content_hash: str) -> dict[str, Any]:
    """Assemble the YAML front matter for a source.

    Args:
        row: Source row (identity, publisher, permission).
        extra_meta: Crawler-supplied values; must include ``extraction_method``,
            ``crawler_version`` and ``retrieved_at``. Extra keys are kept.
        content_hash: SHA-256 of the Markdown body.

    Returns:
        Ordered metadata dict.

    Raises:
        ValueError: If a required key is missing from ``extra_meta``.
    """
    missing = [key for key in REQUIRED_META_KEYS if key not in extra_meta]
    if missing:
        raise ValueError(f"extra_meta is missing required keys: {missing}")
    meta: dict[str, Any] = {
        "source_id": row.source_id,
        "source_uri": row.url,
        "canonical_url": row.url,
        "source_title": "",
        "source_type": row.content_type,
        "publisher": row.publisher,
        "permission_status": row.permission_status,
        "language": "fa",
        "retrieved_at": None,
        "published_at": None,
        "content_hash": content_hash,
        "raw_sha256": None,
        "extraction_method": None,
        "ocr_status": "not_needed",
        "crawler_version": None,
    }
    meta.update(extra_meta)
    meta["source_id"], meta["content_hash"] = row.source_id, content_hash
    return meta


def write_markdown(
    row: SourceRow, body: str, extra_meta: dict[str, Any], md_dir: Path
) -> tuple[Path, str]:
    """Atomically write ``<source_id>.md`` with YAML front matter and body.

    Args:
        row: Source row.
        body: Markdown body (outer whitespace is trimmed, one final newline).
        extra_meta: See :func:`build_front_matter`.
        md_dir: Output folder.

    Returns:
        Tuple of (written path, SHA-256 of the stored body).
    """
    body_text = body.strip() + "\n"
    content_hash = sha256_text(body_text)
    meta = build_front_matter(row, extra_meta, content_hash)
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1_000_000)
    path = markdown_path(row.source_id, md_dir)
    write_text_atomic(path, f"---\n{front}---\n\n{body_text}")
    return path, content_hash


def result_from_markdown(
    row: SourceRow,
    md_path: Path,
    content_hash: str,
    meta: dict[str, Any],
    status: str = STATUS_OK,
    message: str = "",
    raw_dir: Path | None = None,
    n_assets: int = 0,
) -> CrawlResult:
    """Build the CrawlResult for a Markdown file that was just written.

    Args:
        row: Source row.
        md_path: Path returned by :func:`write_markdown`.
        content_hash: Hash returned by :func:`write_markdown`.
        meta: The same ``extra_meta`` that was written.
        status: Final status (``needs_review`` sets the review flag).
        message: Optional detail, e.g. quality warnings.
        raw_dir: Folder with raw assets, if any.
        n_assets: Number of saved raw assets.

    Returns:
        Populated CrawlResult.
    """
    return CrawlResult(
        source_id=row.source_id,
        content_type=row.content_type,
        status=status,
        message=message,
        source_uri=row.url,
        canonical_url=meta.get("canonical_url") or row.url,
        source_title=meta.get("source_title") or "",
        retrieved_at=meta["retrieved_at"],
        content_hash=content_hash,
        raw_sha256=meta.get("raw_sha256") or "",
        md_path=display_path(md_path),
        raw_dir=display_path(raw_dir) if raw_dir else "",
        n_assets=n_assets,
        extraction_method=meta["extraction_method"],
        needs_review=status == STATUS_NEEDS_REVIEW,
    )


def write_ocr_pending_stub(
    row: SourceRow, assets_dir: Path, extra_meta: dict[str, Any], md_dir: Path
) -> CrawlResult:
    """Write a placeholder Markdown for image-based sources awaiting OCR.

    If ``assets_dir`` holds no image files, nothing is written and a
    ``needs_review`` result is returned.

    Args:
        row: Source row.
        assets_dir: Folder with saved images, e.g. ``<raw_dir>/images``.
        extra_meta: See :func:`build_front_matter` (``extraction_method``
            defaults to ``image_only``).
        md_dir: Markdown output folder.

    Returns:
        ``ok_ocr_pending`` result, or ``needs_review`` if there are no images.
    """
    n_assets = sum(
        1 for item in assets_dir.glob("*") if item.suffix.lower() in IMAGE_EXTENSIONS
    ) if assets_dir.is_dir() else 0
    if n_assets == 0:
        return CrawlResult.from_row(row, STATUS_NEEDS_REVIEW, f"no image assets found in {assets_dir}")
    meta = dict(extra_meta)
    meta.setdefault("extraction_method", "image_only")
    meta["ocr_status"] = "pending"
    md_path, content_hash = write_markdown(row, OCR_PENDING_PLACEHOLDER, meta, md_dir)
    return result_from_markdown(
        row, md_path, content_hash, meta,
        status=STATUS_OK_OCR_PENDING, raw_dir=assets_dir.parent, n_assets=n_assets,
    )
