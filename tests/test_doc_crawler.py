"""Offline tests for doc_crawler (docx conversion + fake-network crawl)."""
from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from src.ingestion.crawlers import doc_crawler
from src.ingestion.crawlers.common import SourceRow, load_config
from src.ingestion.crawlers.doc_crawler import (
    convert_doc_to_docx,
    crawl_doc,
    docx_to_markdown,
    extract_docx_title,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "crawl_config.yaml"

CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/docProps/core.xml" '
    'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
    "</Types>"
)
ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    '<Relationship Id="rId2" '
    'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
    'Target="docProps/core.xml"/>'
    "</Relationships>"
)
DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>'
)
BODY = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>دستورالعمل نمونه</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>بند اول: متن آزمایشی با a*b/c و snake_case.</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>بند دوم برای طول کافی متن در تست نوشته شده است.</w:t></w:r></w:p>'
    '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>ستون</w:t></w:r></w:p></w:tc>'
    '<w:tc><w:p><w:r><w:t>مقدار</w:t></w:r></w:p></w:tc></w:tr>'
    '<w:tr><w:tc><w:p><w:r><w:t>طلا</w:t></w:r></w:p></w:tc>'
    '<w:tc><w:p><w:r><w:t>۱۰</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    '<w:sectPr/></w:body></w:document>'
)
CORE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>عنوان سند</dc:title></cp:coreProperties>'
)


def make_docx(path: Path, title: str = "عنوان سند") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        archive.writestr("_rels/.rels", ROOT_RELS)
        archive.writestr("word/document.xml", BODY)
        archive.writestr("word/_rels/document.xml.rels", DOC_RELS)
        archive.writestr("docProps/core.xml", CORE.replace("عنوان سند", title))
    return path


@pytest.fixture
def cfg(tmp_path: Path) -> dict:
    config = load_config(CONFIG_PATH)
    config["paths"]["raw_dir"] = str(tmp_path / "raw")
    config["paths"]["markdown_dir"] = str(tmp_path / "md")
    config["doc"]["use_word_com"] = False
    config["http"]["min_delay_per_domain_s"] = 0
    return config


@pytest.fixture
def row() -> SourceRow:
    return SourceRow("x-rag-001", "https://example.ir/doc.doc", "X", "rag", "doc", "", "crawl", "approved", "e", "d")


class _NoWait:
    def wait(self, domain: str) -> None:
        pass


def test_docx_to_markdown_keeps_structure(tmp_path: Path) -> None:
    path = make_docx(tmp_path / "a.docx")
    markdown = docx_to_markdown(path)
    assert "دستورالعمل نمونه" in markdown and "بند اول" in markdown
    assert "a*b/c" in markdown and "snake_case" in markdown
    assert "ستون" in markdown and "|" in markdown
    assert "\n\n\n" not in markdown
    assert extract_docx_title(path) == "عنوان سند"
    assert extract_docx_title(tmp_path / "missing.docx") == ""


def _patch_download(monkeypatch: pytest.MonkeyPatch, content: bytes) -> None:
    def fake_download(session, url, dest_dir, limiter, filename=None, chunk_size=0):
        path = Path(dest_dir) / "download.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        import hashlib

        return SimpleNamespace(path=path, final_url=url, sha256=hashlib.sha256(content).hexdigest())

    monkeypatch.setattr(doc_crawler, "download_file", fake_download)


def test_crawl_docx_ok(cfg: dict, row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docx_path = make_docx(tmp_path / "sample.docx")
    _patch_download(monkeypatch, docx_path.read_bytes())
    result = crawl_doc(row, cfg, object(), _NoWait())

    assert result.status == "ok" and result.extraction_method == "mammoth"
    assert result.source_title == "عنوان سند"
    assert (tmp_path / "raw" / "x-rag-001" / "original.docx").exists()
    text = (tmp_path / "md" / "x-rag-001.md").read_text(encoding="utf-8")
    front = yaml.safe_load(text.split("---\n")[1])
    assert front["raw_sha256"] and front["ocr_status"] == "not_needed"
    assert text.count("# عنوان سند") == 1


def test_crawl_legacy_doc_without_converter_needs_review(
    cfg: dict, row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_download(monkeypatch, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("soffice")))
    result = crawl_doc(row, cfg, object(), _NoWait())
    assert result.status == "needs_review" and "legacy .doc" in result.message


def test_convert_doc_uses_libreoffice_when_available(
    cfg: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "original.doc"
    source.write_bytes(b"doc")

    def fake_run(command, **kwargs):
        assert "--headless" in command and command[0] == cfg["doc"]["libreoffice_executable"]
        make_docx(Path(command[-1]).with_suffix(".docx"))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    converted, method = convert_doc_to_docx(source, cfg)
    assert converted == source.with_suffix(".docx") and method == "mammoth_via_libreoffice"


def test_crawl_doc_wrong_real_type(cfg: dict, row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_download(monkeypatch, b"%PDF-1.4 not a word file")
    result = crawl_doc(row, cfg, object(), _NoWait())
    assert result.status == "failed_unsupported_type" and "pdf" in result.message
