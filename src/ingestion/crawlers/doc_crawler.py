"""Word (doc/docx) crawler: downloads a document link and converts it to Markdown.

Flow for one source:
1. Download the registered URL (these are download links) and sniff the real type.
2. ``docx``: convert with ``mammoth`` (docx -> HTML) and ``markdownify``.
3. ``doc`` (legacy binary): convert to docx first, via Microsoft Word COM
   (Windows, ``pywin32``) or LibreOffice headless; then step 2. If neither
   converter is available the row is marked ``needs_review``.
4. Any other real type (e.g. PDF or HTML behind a .doc link) fails with
   ``failed_unsupported_type``.

CLI for single-source testing:
    python -m src.ingestion.crawlers.doc_crawler --id estjt-rag-002
"""
from __future__ import annotations

import argparse
import logging
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import mammoth
import requests
from markdownify import markdownify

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
)
from .net import DomainRateLimiter, build_session, download_file, rename_to_original, sniff_file_type

LOGGER = logging.getLogger(__name__)

METHOD_DOCX = "mammoth"
METHOD_DOC_VIA_WORD = "mammoth_via_word_com"
METHOD_DOC_VIA_LO = "mammoth_via_libreoffice"
DOCX_FILE_FORMAT = 16  # wdFormatXMLDocument, used by Word's SaveAs2
_CORE_TITLE = re.compile(r"<dc:title>([^<]*)</dc:title>")


def docx_to_markdown(path: Path) -> str:
    """Convert a .docx file to Markdown, keeping headings, lists and tables.

    Args:
        path: Path to the .docx file.

    Returns:
        Markdown text.

    Raises:
        Exception: Whatever ``mammoth`` raises for a broken file.
    """
    with path.open("rb") as handle:
        result = mammoth.convert_to_html(handle)
    for message in result.messages:
        LOGGER.info("mammoth: %s", message)
    markdown = markdownify(
        result.value, heading_style="ATX", strip=["img"],
        escape_asterisks=False, escape_underscores=False,
    )
    lines = [line.rstrip() for line in markdown.replace("\xa0", " ").splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def extract_docx_title(path: Path) -> str:
    """Read ``dc:title`` from the docx core properties, or return an empty string."""
    try:
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("docProps/core.xml").decode("utf-8", errors="replace")
    except (KeyError, zipfile.BadZipFile, OSError):
        return ""
    match = _CORE_TITLE.search(xml)
    return match.group(1).strip() if match else ""


def convert_doc_to_docx(path: Path, cfg: dict[str, Any]) -> tuple[Path | None, str]:
    """Convert a legacy ``.doc`` file to ``.docx`` in the same folder.

    Tries Microsoft Word via COM first (Windows only), then LibreOffice headless.

    Args:
        path: The downloaded ``.doc`` file.
        cfg: Crawl config (``doc`` section).

    Returns:
        Tuple of (converted path or None, method name or empty string).
    """
    doc_cfg = cfg["doc"]
    target = path.with_suffix(".docx")
    if doc_cfg.get("use_word_com") and sys.platform == "win32":
        try:
            _convert_with_word(path, target)
            return target, METHOD_DOC_VIA_WORD
        except Exception as error:  # Word may be missing, not licensed, or busy
            LOGGER.warning("Word COM conversion failed for %s: %s", path.name, error)
    try:
        _convert_with_libreoffice(path, target.parent, doc_cfg)
        if target.exists():
            return target, METHOD_DOC_VIA_LO
        LOGGER.warning("LibreOffice produced no output for %s", path.name)
    except (OSError, subprocess.SubprocessError) as error:
        LOGGER.warning("LibreOffice conversion failed for %s: %s", path.name, error)
    return None, ""


def _convert_with_word(source: Path, target: Path) -> None:
    """Convert with Microsoft Word through ``pywin32`` COM automation."""
    import pythoncom  # type: ignore[import-not-found]
    import win32com.client  # type: ignore[import-not-found]

    pythoncom.CoInitialize()
    word = win32com.client.DispatchEx("Word.Application")
    try:
        word.Visible = False
        word.DisplayAlerts = 0
        document = word.Documents.Open(str(source.resolve()), ReadOnly=True, AddToRecentFiles=False)
        try:
            document.SaveAs2(str(target.resolve()), FileFormat=DOCX_FILE_FORMAT)
        finally:
            document.Close(False)
    finally:
        word.Quit()
        pythoncom.CoUninitialize()


def _convert_with_libreoffice(source: Path, out_dir: Path, doc_cfg: dict[str, Any]) -> None:
    """Convert with ``soffice --headless --convert-to docx``."""
    subprocess.run(
        [
            doc_cfg["libreoffice_executable"], "--headless", "--norestore",
            "--convert-to", "docx", "--outdir", str(out_dir), str(source),
        ],
        check=True, capture_output=True, timeout=doc_cfg["conversion_timeout_s"],
    )


def _first_heading(markdown: str) -> str:
    """Return the text of the first Markdown heading, or an empty string."""
    match = re.search(r"^#{1,6}\s+(.+)$", markdown, flags=re.MULTILINE)
    return match.group(1).strip() if match else ""


def crawl_doc(
    row: SourceRow, cfg: dict[str, Any], session: requests.Session, limiter: DomainRateLimiter
) -> CrawlResult:
    """Crawl one Word-document source and write its Markdown file.

    Args:
        row: Source row (``content_type`` should be ``doc``).
        cfg: Crawl config.
        session: HTTP session.
        limiter: Per-domain rate limiter.

    Returns:
        ``ok`` or ``needs_review`` result, or a ``failed_*`` result.
    """
    raw_dir = Path(cfg["paths"]["raw_dir"]) / row.source_id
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

    if file_type not in ("doc", "docx"):
        return CrawlResult.from_row(
            row, failed_status("unsupported_type"), f"link returned {file_type}, expected a Word document"
        )
    original = rename_to_original(downloaded.path, file_type)
    docx_path, method = original, METHOD_DOCX
    if file_type == "doc":
        docx_path, method = convert_doc_to_docx(original, cfg)
        if docx_path is None:
            return CrawlResult.from_row(
                row, STATUS_NEEDS_REVIEW,
                "legacy .doc needs conversion; neither Word COM nor LibreOffice worked",
            )
    try:
        body = docx_to_markdown(docx_path)
    except Exception as error:  # broken file must not stop the batch
        LOGGER.exception("%s: docx conversion failed", row.source_id)
        return CrawlResult.from_row(row, failed_status("parse"), f"{type(error).__name__}: {error}")

    if not body.strip():
        return CrawlResult.from_row(row, STATUS_NEEDS_REVIEW, "document produced no text")
    title = extract_docx_title(docx_path) or _first_heading(body)
    meta.update(extraction_method=method, source_title=title, published_at=None)
    full_body = f"# {title}\n\n{body}" if title else body
    md_path, content_hash = write_markdown(row, full_body, meta, Path(cfg["paths"]["markdown_dir"]))
    status, message = STATUS_OK, ""
    if len(body) < cfg["doc"]["min_chars"]:
        status, message = STATUS_NEEDS_REVIEW, f"body too short ({len(body)} < {cfg['doc']['min_chars']} chars)"
    return result_from_markdown(row, md_path, content_hash, meta, status=status, message=message, raw_dir=raw_dir)


def main() -> None:
    """CLI: crawl one doc source by id (for single-source testing)."""
    parser = argparse.ArgumentParser(description="Crawl one Word-document source from the register.")
    parser.add_argument("--id", required=True, dest="source_id")
    parser.add_argument("--config", type=Path, default=Path("config/crawl_config.yaml"))
    args = parser.parse_args()

    cfg = load_config(args.config)
    configure_logging(Path(cfg["paths"]["log_file"]))
    rows, _ = load_register(Path(cfg["paths"]["register_csv"]), cfg)
    row = next((r for r in rows if r.source_id == args.source_id), None)
    if row is None or row.content_type != "doc":
        raise SystemExit(f"No doc row with source_id {args.source_id!r}")
    limiter = DomainRateLimiter(cfg["http"]["min_delay_per_domain_s"])
    result = crawl_doc(row, cfg, build_session(cfg), limiter)
    LOGGER.info("%s -> %s %s", result.source_id, result.status, result.message)
    print(result.to_manifest_row())


if __name__ == "__main__":
    main()
