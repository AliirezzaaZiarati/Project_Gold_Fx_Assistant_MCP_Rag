"""PDF crawler: converts PDFs to Markdown (text layer) or renders pages for OCR (scanned).

Flow for one source:
1. Download the registered URL and sniff the real type (must be PDF).
2. Choose the path from the ``pdf_type`` column (values mapped in the config):
   - text PDF: ``pymupdf4llm`` Markdown with a page marker per page, then a
     text-layer quality check; warnings mark the row ``needs_review``.
   - scanned PDF (``pdf_type: image``): render every page to PNG at the
     configured DPI and write the OCR-pending Markdown stub.
3. If ``pdf_type`` is empty but the text layer looks bad, the row is marked
   ``needs_review`` and the message suggests re-registering it as scanned.

CLI for single-source testing:
    python -m src.ingestion.crawlers.pdf_crawler --id estjt-rag-005
"""
from __future__ import annotations

import argparse
import logging
import re
import shutil
from pathlib import Path
from typing import Any

import pymupdf
import pymupdf4llm
import requests

from .common import (
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    CrawlResult,
    SourceRow,
    base_meta,
    configure_logging,
    failed_status,
    load_config,
    load_register,
    result_from_markdown,
    write_markdown,
    write_ocr_pending_stub,
)
from .net import DomainRateLimiter, build_session, download_file, rename_to_original, sniff_file_type

LOGGER = logging.getLogger(__name__)

METHOD_PYMUPDF4LLM = "pymupdf4llm"
METHOD_PDF_RENDER = "pdf_page_render"


def pdf_text_to_markdown(path: Path, page_marker: str) -> tuple[str, int]:
    """Convert a text PDF to Markdown with a page marker before each page.

    Args:
        path: PDF file path.
        page_marker: Format string with ``{n}`` (1-based page number).

    Returns:
        Tuple of (Markdown text, number of pages).
    """
    chunks = pymupdf4llm.to_markdown(str(path), page_chunks=True)
    parts = []
    for number, chunk in enumerate(chunks, start=1):
        text = chunk["text"].strip() if isinstance(chunk, dict) else str(chunk).strip()
        parts.append(f"{page_marker.format(n=number)}\n\n{text}")
    return "\n\n".join(parts).strip(), len(chunks)


def _char_ratio(text: str, predicate: Any) -> float:
    """Share of non-whitespace characters matching ``predicate`` (0.0 for empty text)."""
    chars = [ch for ch in text if not ch.isspace()]
    if not chars:
        return 0.0
    return sum(1 for ch in chars if predicate(ch)) / len(chars)


def check_text_layer_quality(markdown: str, n_pages: int, cfg: dict[str, Any]) -> list[str]:
    """Detect signs that a "text" PDF is scanned or has a broken text layer.

    Checks: too few characters per page, a high share of Arabic presentation
    forms (U+FE70-U+FEFF, a typical sign of a garbled extraction) and a high
    share of replacement characters (U+FFFD).

    Args:
        markdown: Extracted Markdown.
        n_pages: Page count.
        cfg: Crawl config (``pdf`` section).

    Returns:
        List of warning strings; empty when the text layer looks healthy.
    """
    pdf_cfg = cfg["pdf"]
    warnings: list[str] = []
    visible = re.sub(r"<!--.*?-->", "", markdown, flags=re.DOTALL)
    n_chars = sum(1 for ch in visible if not ch.isspace())
    per_page = n_chars / max(n_pages, 1)
    if per_page < pdf_cfg["min_chars_per_page"]:
        warnings.append(
            f"low text density: {per_page:.0f} chars/page (< {pdf_cfg['min_chars_per_page']}); possibly scanned"
        )
    presentation = _char_ratio(visible, lambda ch: 0xFE70 <= ord(ch) <= 0xFEFF)
    if presentation > pdf_cfg["max_presentation_form_ratio"]:
        warnings.append(f"high Arabic presentation-form ratio: {presentation:.2f}")
    replacement = _char_ratio(visible, lambda ch: ch == "�")
    if replacement > pdf_cfg["max_replacement_char_ratio"]:
        warnings.append(f"high replacement-character ratio: {replacement:.3f}")
    return warnings


def render_pdf_pages(path: Path, out_dir: Path, dpi: int) -> list[Path]:
    """Render every PDF page to ``page-NNN.png``.

    Args:
        path: PDF file path.
        out_dir: Output folder (emptied first).
        dpi: Render resolution.

    Returns:
        Paths of the rendered page images in page order.
    """
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    rendered: list[Path] = []
    with pymupdf.open(str(path)) as document:
        for number, page in enumerate(document, start=1):
            target = out_dir / f"page-{number:03d}.png"
            page.get_pixmap(dpi=dpi).save(str(target))
            rendered.append(target)
    return rendered


def _is_scanned(row: SourceRow, cfg: dict[str, Any]) -> bool:
    """True when the register's ``pdf_type`` marks the row as scanned."""
    return row.pdf_type == cfg["values"]["pdf_type_scanned"]


def crawl_pdf(
    row: SourceRow, cfg: dict[str, Any], session: requests.Session, limiter: DomainRateLimiter
) -> CrawlResult:
    """Crawl one PDF source and write its Markdown (or OCR-pending stub).

    Args:
        row: Source row (``content_type`` should be ``pdf``).
        cfg: Crawl config.
        session: HTTP session.
        limiter: Per-domain rate limiter.

    Returns:
        ``ok``, ``ok_ocr_pending`` or ``needs_review`` result, or ``failed_*``.
    """
    raw_dir = Path(cfg["paths"]["raw_dir"]) / row.source_id
    md_dir = Path(cfg["paths"]["markdown_dir"])
    meta = base_meta(cfg)
    try:
        shutil.rmtree(raw_dir, ignore_errors=True)
        downloaded = download_file(session, row.url, raw_dir, limiter, filename="download.bin")
        file_type = sniff_file_type(downloaded.path)
        meta.update(raw_sha256=downloaded.sha256, canonical_url=downloaded.final_url)
    except requests.RequestException as error:
        return CrawlResult.from_row(row, failed_status("http"), f"{type(error).__name__}: {error}")
    except ValueError as error:
        return CrawlResult.from_row(row, failed_status("http"), str(error))

    if file_type != "pdf":
        return CrawlResult.from_row(
            row, failed_status("unsupported_type"), f"link returned {file_type}, expected pdf"
        )
    pdf_path = rename_to_original(downloaded.path, "pdf")
    with pymupdf.open(str(pdf_path)) as document:
        meta["source_title"] = (document.metadata or {}).get("title", "") or ""
    meta["published_at"] = None

    if _is_scanned(row, cfg):
        return _crawl_scanned(row, pdf_path, raw_dir, meta, cfg)

    try:
        body, n_pages = pdf_text_to_markdown(pdf_path, cfg["pdf"]["page_marker"])
    except Exception as error:  # broken PDF must not stop the batch
        LOGGER.exception("%s: PDF text extraction failed", row.source_id)
        return CrawlResult.from_row(row, failed_status("parse"), f"{type(error).__name__}: {error}")
    warnings = check_text_layer_quality(body, n_pages, cfg)
    if not body.strip() or not re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip():
        return CrawlResult.from_row(row, STATUS_NEEDS_REVIEW, "no text layer found; register as scanned (pdf_type: image)")
    title = meta["source_title"] or _first_heading(body)
    meta.update(extraction_method=METHOD_PYMUPDF4LLM, source_title=title)
    full_body = f"# {title}\n\n{body}" if title else body
    md_path, content_hash = write_markdown(row, full_body, meta, md_dir)
    if warnings:
        return result_from_markdown(
            row, md_path, content_hash, meta, status=STATUS_NEEDS_REVIEW,
            message="; ".join(warnings) + " — consider registering as scanned (pdf_type: image)",
            raw_dir=raw_dir,
        )
    return result_from_markdown(row, md_path, content_hash, meta, status=STATUS_OK, raw_dir=raw_dir)


def _crawl_scanned(
    row: SourceRow, pdf_path: Path, raw_dir: Path, meta: dict[str, Any], cfg: dict[str, Any]
) -> CrawlResult:
    """Render a scanned PDF to PNG pages and write the OCR-pending stub."""
    pages_dir = raw_dir / "pages"
    try:
        pages = render_pdf_pages(pdf_path, pages_dir, cfg["pdf"]["render_dpi"])
    except Exception as error:
        LOGGER.exception("%s: PDF page rendering failed", row.source_id)
        return CrawlResult.from_row(row, failed_status("parse"), f"{type(error).__name__}: {error}")
    meta["extraction_method"] = METHOD_PDF_RENDER
    meta["source_title"] = meta["source_title"] or _first_heading(pages[0].name)
    result = write_ocr_pending_stub(row, pages_dir, meta, Path(cfg["paths"]["markdown_dir"]))
    result.raw_sha256 = meta.get("raw_sha256") or ""
    return result


def _first_heading(markdown: str) -> str:
    """Return the first Markdown heading text, or an empty string."""
    match = re.search(r"^#{1,6}\s+(.+)$", markdown, flags=re.MULTILINE)
    return match.group(1).strip() if match else ""


def main() -> None:
    """CLI: crawl one pdf source by id (for single-source testing)."""
    parser = argparse.ArgumentParser(description="Crawl one PDF source from the register.")
    parser.add_argument("--id", required=True, dest="source_id")
    parser.add_argument("--config", type=Path, default=Path("config/crawl_config.yaml"))
    args = parser.parse_args()

    cfg = load_config(args.config)
    configure_logging(Path(cfg["paths"]["log_file"]))
    rows, _ = load_register(Path(cfg["paths"]["register_csv"]), cfg)
    row = next((r for r in rows if r.source_id == args.source_id), None)
    if row is None or row.content_type != "pdf":
        raise SystemExit(f"No pdf row with source_id {args.source_id!r}")
    limiter = DomainRateLimiter(cfg["http"]["min_delay_per_domain_s"])
    result = crawl_pdf(row, cfg, build_session(cfg), limiter)
    LOGGER.info("%s -> %s %s", result.source_id, result.status, result.message)
    print(result.to_manifest_row())


if __name__ == "__main__":
    main()
