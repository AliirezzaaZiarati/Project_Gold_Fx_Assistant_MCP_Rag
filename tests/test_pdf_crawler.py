"""Offline tests for pdf_crawler (text PDF, scanned PDF, quality checks)."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
import yaml

from src.ingestion.crawlers import pdf_crawler
from src.ingestion.crawlers.common import SourceRow, load_config
from src.ingestion.crawlers.pdf_crawler import (
    check_text_layer_quality,
    crawl_pdf,
    pdf_text_to_markdown,
    render_pdf_pages,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "crawl_config.yaml"


def make_text_pdf(path: Path, pages: int = 2) -> Path:
    """Create a small PDF with a real text layer (ASCII, no Persian font needed)."""
    document = pymupdf.open()
    for number in range(1, pages + 1):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {number} heading", fontsize=14)
        for line in range(6):
            page.insert_text((72, 110 + line * 20), "Gold and coin price formula sample line.", fontsize=11)
    document.set_metadata({"title": "Sample PDF Title"})
    document.save(str(path))
    return path


def make_scanned_pdf(path: Path, pages: int = 2) -> Path:
    """Create a PDF with images only (no text layer)."""
    document = pymupdf.open()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    pixmap.clear_with(200)
    for _ in range(pages):
        page = document.new_page()
        page.insert_image(page.rect, pixmap=pixmap)
    document.save(str(path))
    return path


@pytest.fixture
def cfg(tmp_path: Path) -> dict:
    config = load_config(CONFIG_PATH)
    config["paths"]["raw_dir"] = str(tmp_path / "raw")
    config["paths"]["markdown_dir"] = str(tmp_path / "md")
    config["http"]["min_delay_per_domain_s"] = 0
    return config


@pytest.fixture
def text_row() -> SourceRow:
    return SourceRow("x-rag-001", "https://example.ir/a.pdf", "X", "rag", "pdf", "", "crawl", "approved", "e", "d")


@pytest.fixture
def scanned_row() -> SourceRow:
    return SourceRow("x-rag-002", "https://example.ir/b.pdf", "X", "rag", "pdf", "image", "crawl", "approved", "e", "d")


class _NoWait:
    def wait(self, domain: str) -> None:
        pass


def _patch_download(monkeypatch: pytest.MonkeyPatch, content: bytes) -> None:
    def fake_download(session, url, dest_dir, limiter, filename=None, chunk_size=0):
        path = Path(dest_dir) / "download.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return SimpleNamespace(path=path, final_url=url, sha256=hashlib.sha256(content).hexdigest())

    monkeypatch.setattr(pdf_crawler, "download_file", fake_download)


def test_pdf_text_to_markdown_has_page_markers(tmp_path: Path, cfg: dict) -> None:
    pdf = make_text_pdf(tmp_path / "text.pdf", pages=2)
    body, n_pages = pdf_text_to_markdown(pdf, cfg["pdf"]["page_marker"])
    assert n_pages == 2
    assert "<!-- page: 1 -->" in body and "<!-- page: 2 -->" in body
    assert "Gold and coin price formula" in body
    assert body.index("<!-- page: 1 -->") < body.index("<!-- page: 2 -->")


def test_check_text_layer_quality(cfg: dict) -> None:
    healthy = "<!-- page: 1 -->\n\n" + ("متن سالم و کافی برای این صفحه. " * 20)
    assert check_text_layer_quality(healthy, 1, cfg) == []

    sparse = "<!-- page: 1 -->\n\nshort"
    assert any("low text density" in w for w in check_text_layer_quality(sparse, 1, cfg))

    garbled = "<!-- page: 1 -->\n\n" + ("ﺍ" * 200)
    assert any("presentation-form" in w for w in check_text_layer_quality(garbled, 1, cfg))

    broken = "<!-- page: 1 -->\n\n" + ("�" * 50) + ("x" * 10)
    assert any("replacement-character" in w for w in check_text_layer_quality(broken, 1, cfg))


def test_render_pdf_pages(tmp_path: Path, cfg: dict) -> None:
    pdf = make_scanned_pdf(tmp_path / "scan.pdf", pages=3)
    out = tmp_path / "pages"
    out.mkdir()
    (out / "stale.png").write_bytes(b"old")
    rendered = render_pdf_pages(pdf, out, dpi=100)
    assert [p.name for p in rendered] == ["page-001.png", "page-002.png", "page-003.png"]
    assert sorted(p.name for p in out.iterdir()) == ["page-001.png", "page-002.png", "page-003.png"]
    assert rendered[0].read_bytes()[:4] == b"\x89PNG"


def test_crawl_text_pdf_ok(cfg: dict, text_row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = make_text_pdf(tmp_path / "text.pdf", pages=2)
    _patch_download(monkeypatch, pdf.read_bytes())
    result = crawl_pdf(text_row, cfg, object(), _NoWait())

    assert result.status == "ok" and result.extraction_method == "pymupdf4llm"
    assert result.source_title == "Sample PDF Title"
    assert (tmp_path / "raw" / "x-rag-001" / "original.pdf").exists()
    text = (tmp_path / "md" / "x-rag-001.md").read_text(encoding="utf-8")
    front = yaml.safe_load(text.split("---\n")[1])
    assert front["ocr_status"] == "not_needed" and front["raw_sha256"]
    assert "<!-- page: 2 -->" in text and text.count("# Sample PDF Title") == 1


def test_crawl_text_pdf_garbled_is_needs_review(
    cfg: dict, text_row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = make_scanned_pdf(tmp_path / "scan.pdf", pages=2)
    _patch_download(monkeypatch, pdf.read_bytes())
    result = crawl_pdf(text_row, cfg, object(), _NoWait())
    assert result.status == "needs_review"
    assert "pdf_type: image" in result.message or "no text layer" in result.message


def test_crawl_scanned_pdf_writes_stub(cfg: dict, scanned_row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = make_scanned_pdf(tmp_path / "scan.pdf", pages=2)
    _patch_download(monkeypatch, pdf.read_bytes())
    result = crawl_pdf(scanned_row, cfg, object(), _NoWait())

    assert result.status == "ok_ocr_pending" and result.n_assets == 2
    assert result.extraction_method == "pdf_page_render" and result.raw_sha256
    pages = sorted(p.name for p in (tmp_path / "raw" / "x-rag-002" / "pages").iterdir())
    assert pages == ["page-001.png", "page-002.png"]
    front = yaml.safe_load((tmp_path / "md" / "x-rag-002.md").read_text(encoding="utf-8").split("---\n")[1])
    assert front["ocr_status"] == "pending"


def test_crawl_pdf_wrong_real_type(cfg: dict, text_row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_download(monkeypatch, b"<html>not a pdf</html>")
    result = crawl_pdf(text_row, cfg, object(), _NoWait())
    assert result.status == "failed_unsupported_type" and "html" in result.message
