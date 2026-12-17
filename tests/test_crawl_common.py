"""Tests for the shared crawler helpers (common.py and net.py). Offline only."""
from __future__ import annotations

import threading
import time
import zipfile
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests
import yaml

from src.ingestion.crawlers.common import (
    MANIFEST_COLUMNS,
    STATUS_NEEDS_REVIEW,
    STATUS_OK_OCR_PENDING,
    CrawlResult,
    SourceRow,
    base_meta,
    load_config,
    load_register,
    sanitize_filename,
    sha256_text,
    write_markdown,
    write_ocr_pending_stub,
)
from src.ingestion.crawlers.net import (
    DomainRateLimiter,
    build_session,
    download_file,
    filename_from_content_disposition,
    rename_to_original,
    sniff_file_type,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "crawl_config.yaml"


@pytest.fixture(scope="module")
def cfg() -> dict:
    return load_config(CONFIG_PATH)


@pytest.fixture
def row() -> SourceRow:
    return SourceRow(
        source_id="estjt-rag-999", url="https://www.estjt.ir/news/1", publisher="Estjt",
        purpose="rag", content_type="html", pdf_type="", access_route="crawl",
        permission_status="approved", permission_evidence="x", check_date="2026-12-16",
    )


def split_front_matter(text: str) -> tuple[dict, str]:
    _, front, body = text.split("---\n", 2)
    return yaml.safe_load(front), body.lstrip("\n")


# ---------------------------------------------------------------- sniffing
def test_sniff_file_type(tmp_path: Path) -> None:
    samples = {
        "pdf": b"%PDF-1.7\n...",
        "png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 20,
        "jpg": b"\xff\xd8\xff\xe0" + b"\x00" * 20,
        "gif": b"GIF89a" + b"\x00" * 20,
        "webp": b"RIFF\x00\x00\x00\x00WEBPVP8 ",
        "doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 20,
        "html": b"\xef\xbb\xbf  \n<!DOCTYPE html><html></html>",
        "unknown": b"just some text",
    }
    for expected, content in samples.items():
        path = tmp_path / f"sample_{expected}.bin"  # extension is deliberately wrong
        path.write_bytes(content)
        assert sniff_file_type(path) == expected

    docx = tmp_path / "a.docx"
    with zipfile.ZipFile(docx, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    other_zip = tmp_path / "b.zip"
    with zipfile.ZipFile(other_zip, "w") as archive:
        archive.writestr("readme.txt", "hi")
    assert sniff_file_type(docx) == "docx"
    assert sniff_file_type(other_zip) == "unknown"


def test_rename_to_original(tmp_path: Path) -> None:
    source = tmp_path / "weird name.doc"
    source.write_bytes(b"x")
    assert rename_to_original(source, "docx").name == "original.docx"
    assert not source.exists()


# ---------------------------------------------------------------- filenames
def test_sanitize_filename() -> None:
    assert sanitize_filename('a:b?c*.pdf') == "a_b_c_.pdf"
    assert sanitize_filename("CON.txt") == "_CON.txt"
    assert sanitize_filename("  ..  ") == "file"
    long_name = sanitize_filename("x" * 300 + ".docx")
    assert long_name.endswith(".docx") and len(long_name) <= 120
    assert sanitize_filename("فایل نمونه.docx") == "فایل نمونه.docx"


def test_content_disposition_parsing() -> None:
    assert filename_from_content_disposition('attachment; filename="report 1.docx"') == "report 1.docx"
    assert filename_from_content_disposition("attachment; filename*=UTF-8''%D9%81.doc") == "ف.doc"
    assert filename_from_content_disposition("inline") is None


# ---------------------------------------------------------------- markdown
def test_write_markdown_front_matter_and_stable_hash(tmp_path: Path, cfg: dict, row: SourceRow) -> None:
    meta = base_meta(cfg) | {"extraction_method": "css_selector", "source_title": "عنوان نمونه"}
    body = "# عنوان نمونه\n\nمتن فارسی با «گیومه».\n\n"
    path, content_hash = write_markdown(row, body, meta, tmp_path / "md")
    path_again, hash_again = write_markdown(row, body, meta, tmp_path / "md")

    assert path == path_again and path.name == "estjt-rag-999.md"
    assert content_hash == hash_again
    assert not list((tmp_path / "md").glob("*.tmp"))

    front, stored_body = split_front_matter(path.read_text(encoding="utf-8"))
    for key in (
        "source_id", "source_uri", "canonical_url", "source_title", "source_type", "publisher",
        "permission_status", "language", "retrieved_at", "published_at", "content_hash",
        "raw_sha256", "extraction_method", "ocr_status", "crawler_version",
    ):
        assert key in front
    assert front["source_title"] == "عنوان نمونه"
    assert front["language"] == "fa" and front["ocr_status"] == "not_needed"
    assert front["published_at"] is None and front["raw_sha256"] is None
    assert front["content_hash"] == sha256_text(stored_body) == content_hash


def test_write_markdown_requires_core_meta(tmp_path: Path, row: SourceRow) -> None:
    with pytest.raises(ValueError, match="required keys"):
        write_markdown(row, "body", {"extraction_method": "x"}, tmp_path)


def test_write_ocr_pending_stub(tmp_path: Path, cfg: dict, row: SourceRow) -> None:
    images = tmp_path / "raw" / row.source_id / "images"
    images.mkdir(parents=True)
    empty_result = write_ocr_pending_stub(row, images, base_meta(cfg), tmp_path / "md")
    assert empty_result.status == STATUS_NEEDS_REVIEW and empty_result.needs_review
    assert not (tmp_path / "md").exists()

    (images / "img-001.jpg").write_bytes(b"x")
    (images / "img-002.png").write_bytes(b"x")
    result = write_ocr_pending_stub(row, images, base_meta(cfg), tmp_path / "md")
    assert result.status == STATUS_OK_OCR_PENDING and result.n_assets == 2
    assert result.extraction_method == "image_only"
    front, _ = split_front_matter((tmp_path / "md" / "estjt-rag-999.md").read_text(encoding="utf-8"))
    assert front["ocr_status"] == "pending"


def test_manifest_columns_match_plan() -> None:
    assert MANIFEST_COLUMNS == (
        "source_id", "content_type", "status", "message", "source_uri", "canonical_url",
        "source_title", "retrieved_at", "content_hash", "raw_sha256", "md_path", "raw_dir",
        "n_assets", "extraction_method", "needs_review", "duration_s",
    )
    assert list(CrawlResult("a", "html", "ok").to_manifest_row()) == list(MANIFEST_COLUMNS)


# ---------------------------------------------------------------- register
def write_register(path: Path, cfg: dict, rows: list[dict[str, str]]) -> None:
    import csv

    columns = list(cfg["register_columns"].values())
    with path.open("w", encoding="utf-8-sig", newline="") as handle:  # BOM like Excel
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for item in rows:
            writer.writerow({column: item.get(column, "") for column in columns})


def test_load_register_reports_duplicates_and_invalid_rows(tmp_path: Path, cfg: dict) -> None:
    good = {"source_id": "a-1", "url": "https://x.ir/1", "content_type": "html", "owner": "X"}
    rows = [
        good,
        dict(good),  # duplicate source_id
        {**good, "source_id": "a-2", "content_type": "video"},
        {**good, "source_id": "a-3", "url": ""},
        {**good, "source_id": "a-4", "content_type": "pdf", "pdf_type": "weird"},
        {**good, "source_id": "a-5", "content_type": "pdf", "pdf_type": "image"},
        {**good, "source_id": "", "url": "https://x.ir/9"},
    ]
    register = tmp_path / "register.csv"
    write_register(register, cfg, rows)
    valid, issues = load_register(register, cfg)

    assert [r.source_id for r in valid] == ["a-1", "a-5"]
    messages = {issue.source_id: issue.message for issue in issues}
    assert "duplicate source_id" in messages["a-1"]
    assert "unknown content_type" in messages["a-2"]
    assert "url" in messages["a-3"]
    assert "unknown pdf_type" in messages["a-4"]
    assert "empty source_id" in messages[""]
    assert len(issues) == 5


def test_load_register_missing_column(tmp_path: Path, cfg: dict) -> None:
    register = tmp_path / "bad.csv"
    register.write_text("source_id,url\na,https://x.ir\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing columns"):
        load_register(register, cfg)


def test_real_register_is_valid(cfg: dict) -> None:
    register = CONFIG_PATH.parents[1] / cfg["paths"]["register_csv"]
    rows, issues = load_register(register, cfg)
    assert issues == [] and len(rows) == 83


# ---------------------------------------------------------------- rate limiter
def test_rate_limiter_spaces_requests_per_domain() -> None:
    limiter = DomainRateLimiter(0.15)
    start = time.monotonic()
    limiter.wait("a.ir")
    limiter.wait("b.ir")  # other domain: no wait
    assert time.monotonic() - start < 0.1
    limiter.wait("a.ir")
    assert time.monotonic() - start >= 0.14


def test_rate_limiter_is_thread_safe() -> None:
    limiter = DomainRateLimiter(0.1)
    start = time.monotonic()
    threads = [threading.Thread(target=limiter.wait, args=("a.ir",)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert time.monotonic() - start >= 0.18  # 3 calls -> 2 enforced gaps


# ---------------------------------------------------------------- download
class _Handler(BaseHTTPRequestHandler):
    payload = b"%PDF-1.4 hello"

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/plain/file.pdf")
            self.end_headers()
        elif self.path == "/disposition":
            self._send(200, {"Content-Disposition": 'attachment; filename="my report.pdf"'})
        elif self.path == "/plain/file.pdf":
            self._send(200, {})
        else:
            self._send(404, {}, b"nope")

    def _send(self, status: int, headers: dict[str, str], body: bytes | None = None) -> None:
        body = self.payload if body is None else body
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # silence test output
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_download_file(server: str, tmp_path: Path, cfg: dict) -> None:
    session = build_session(cfg)
    session.trust_env = False  # ignore proxy variables for localhost
    limiter = DomainRateLimiter(0)

    by_header = download_file(session, f"{server}/disposition", tmp_path, limiter)
    assert by_header.path.name == "my report.pdf"
    assert by_header.size_bytes == len(_Handler.payload)
    assert by_header.sha256 == sha256_text(_Handler.payload.decode("ascii"))

    redirected = download_file(session, f"{server}/redirect", tmp_path, limiter)
    assert redirected.path.name == "file.pdf" and redirected.final_url.endswith("/plain/file.pdf")

    named = download_file(session, f"{server}/disposition", tmp_path, limiter, filename="original.pdf")
    assert named.path.name == "original.pdf"
    assert not list(tmp_path.glob("*.part"))

    with pytest.raises(requests.HTTPError):
        download_file(session, f"{server}/missing", tmp_path, limiter)
