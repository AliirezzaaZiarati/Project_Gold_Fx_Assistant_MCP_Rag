"""Offline tests for image_crawler (pure helpers + crawl with a fake network)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from bs4 import BeautifulSoup
from PIL import Image

from src.ingestion.crawlers import image_crawler
from src.ingestion.crawlers.common import SourceRow, load_config
from src.ingestion.crawlers.image_crawler import (
    ImageCandidate,
    best_image_url,
    collect_image_urls,
    crawl_image,
    find_image_container,
    is_candidate_image,
    save_images,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "crawl_config.yaml"

PAGE = """<html><head><title>اطلاعیه | سایت</title>
<meta property="og:title" content="اطلاعیه ۱">
<link rel="canonical" href="https://example.ir/n/1/"></head>
<body><main>
  <div class="thumb"><img src="/uploads/cover-100x100.jpg" width="100" height="100"></div>
  <div class="content"><div class="text">
    <img src="/uploads/small.jpg" width="728" height="1024"
         srcset="/uploads/a-213x300.jpg 213w, /uploads/a-scaled.jpg 1820w, /uploads/a-768x1080.jpg 768w">
    <img data-src="/uploads/lazy.png" width="800" height="1200">
    <img src="/uploads/logo.png" width="900" height="900">
    <img src="data:image/png;base64,AAAA">
    <img src="/uploads/a-scaled.jpg" width="1820" height="2560">
  </div></div>
</main></body></html>"""


def make_image(path: Path, size: tuple[int, int] = (600, 800), fmt: str = "JPEG") -> bytes:
    Image.new("RGB", size, "white").save(path, format=fmt)
    return path.read_bytes()


@pytest.fixture
def cfg(tmp_path: Path) -> dict:
    config = load_config(CONFIG_PATH)
    config["paths"]["raw_dir"] = str(tmp_path / "raw")
    config["paths"]["markdown_dir"] = str(tmp_path / "md")
    config["image"]["domains"] = {"example.ir": {"container_selector": "main .content .text"}}
    config["http"]["min_delay_per_domain_s"] = 0
    return config


@pytest.fixture
def row() -> SourceRow:
    return SourceRow("x-rag-001", "https://example.ir/n/1/", "X", "rag", "image", "", "crawl", "approved", "e", "d")


def test_best_image_url_prefers_largest_srcset_then_lazy_attrs() -> None:
    soup = BeautifulSoup(PAGE, "lxml")
    imgs = soup.select("main .text img")
    assert best_image_url(imgs[0]) == "/uploads/a-scaled.jpg"
    assert best_image_url(imgs[1]) == "/uploads/lazy.png"
    assert best_image_url(BeautifulSoup('<img srcset="a.jpg 300w, b.jpg 900w">', "lxml").img) == "b.jpg"


def test_is_candidate_image_filters_junk_and_small_declared_sizes(cfg: dict) -> None:
    assert is_candidate_image("https://x.ir/uploads/a-scaled.jpg", 1820, 2560, cfg)
    assert not is_candidate_image("https://x.ir/uploads/logo.png", 900, 900, cfg)
    assert not is_candidate_image("https://x.ir/uploads/icon.svg", 0, 0, cfg)
    assert not is_candidate_image("https://x.ir/uploads/a-100x100.jpg", 100, 100, cfg)
    assert is_candidate_image("https://x.ir/uploads/a.jpg", 0, 0, cfg)  # unknown size passes here


def test_collect_image_urls_resolves_dedupes_and_respects_container(cfg: dict) -> None:
    soup = BeautifulSoup(PAGE, "lxml")
    container, matched = find_image_container(soup, cfg["image"]["domains"]["example.ir"])
    assert matched and "text" in container["class"]
    urls = [c.url for c in collect_image_urls(container, "https://example.ir/n/1/", cfg)]
    assert urls == ["https://example.ir/uploads/a-scaled.jpg", "https://example.ir/uploads/lazy.png"]
    fallback, matched_fallback = find_image_container(soup, {"container_selector": "#nope"})
    assert not matched_fallback and fallback.name == "main"


def test_save_images_keeps_valid_unique_large_enough(cfg: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    jpeg = make_image(src_dir / "a.jpg", (600, 800), "JPEG")
    png = make_image(src_dir / "b.png", (600, 800), "PNG")
    small = make_image(src_dir / "s.jpg", (100, 100), "JPEG")
    junk = b"<html>not an image</html>"
    blobs = {
        "https://example.ir/1.jpg": (jpeg, "jpg"),
        "https://example.ir/1-again.jpg": (jpeg, "jpg"),  # duplicate by hash
        "https://example.ir/2.png": (png, "png"),
        "https://example.ir/small.jpg": (small, "jpg"),
        "https://example.ir/junk.jpg": (junk, "html"),
    }

    def fake_download(session, url, dest_dir, limiter, filename=None, chunk_size=0):
        content, _kind = blobs[url]
        path = Path(dest_dir) / "candidate.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        import hashlib

        return SimpleNamespace(path=path, final_url=url, sha256=hashlib.sha256(content).hexdigest())

    monkeypatch.setattr(image_crawler, "download_file", fake_download)
    dest = tmp_path / "images"
    dest.mkdir()
    (dest / "old.jpg").write_bytes(b"old")
    candidates = [ImageCandidate(url, 0, 0) for url in blobs]
    saved = save_images(candidates, dest, object(), object(), cfg)

    assert [p.name for p in saved] == ["img-001.jpg", "img-002.png"]
    assert sorted(p.name for p in dest.iterdir()) == ["img-001.jpg", "img-002.png"]  # old file removed
    assert not (dest / "_download").exists()


def _fake_session_for(html: str) -> SimpleNamespace:
    response = SimpleNamespace(
        content=html.encode("utf-8"), encoding=None, url="https://example.ir/n/1/",
        headers={"Content-Type": "text/html"}, raise_for_status=lambda: None,
    )
    return SimpleNamespace(get=lambda url, **kwargs: response)


class _NoWait:
    def wait(self, domain: str) -> None:
        pass


def test_crawl_image_html_page_ok(cfg: dict, row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_download(session, url, dest_dir, limiter, filename=None, chunk_size=0):
        path = Path(dest_dir) / (filename or "x.bin")
        path.parent.mkdir(parents=True, exist_ok=True)
        if url.endswith("/n/1/"):
            path.write_bytes(PAGE.encode("utf-8"))
            return SimpleNamespace(path=path, final_url=url, sha256="h-page", content_type="text/html")
        make_image(path, (600, 800))
        return SimpleNamespace(path=path, final_url=url, sha256=f"h-{Path(url).name}")

    monkeypatch.setattr(image_crawler, "download_file", fake_download)
    result = crawl_image(row, cfg, _fake_session_for(PAGE), _NoWait())

    assert result.status == "ok_ocr_pending" and result.n_assets == 2
    assert result.extraction_method == "image_only" and result.source_title == "اطلاعیه ۱"
    images = sorted(p.name for p in (tmp_path / "raw" / "x-rag-001" / "images").iterdir())
    assert images == ["img-001.jpg", "img-002.jpg"]
    md = (tmp_path / "md" / "x-rag-001.md").read_text(encoding="utf-8")
    front = yaml.safe_load(md.split("---\n")[1])
    assert front["ocr_status"] == "pending" and front["published_at"] is None
    assert "OCR pending" in md
    assert not (tmp_path / "raw" / "x-rag-001" / "_probe").exists()


def test_crawl_image_direct_file(cfg: dict, row: SourceRow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_download(session, url, dest_dir, limiter, filename=None, chunk_size=0):
        path = Path(dest_dir) / "probe.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        make_image(path, (600, 800), "PNG")
        return SimpleNamespace(path=path, final_url=url, sha256="h-png")

    monkeypatch.setattr(image_crawler, "download_file", fake_download)
    direct = crawl_image(row, cfg, object(), _NoWait())
    assert direct.status == "ok_ocr_pending" and direct.n_assets == 1
    assert (tmp_path / "raw" / "x-rag-001" / "images" / "img-001.png").exists()


def test_crawl_image_page_without_images_is_needs_review(cfg: dict, row: SourceRow, monkeypatch: pytest.MonkeyPatch) -> None:
    html = "<html><body><main><div class='content'><div class='text'></div></div></main></body></html>"

    def fake_download(session, url, dest_dir, limiter, filename=None, chunk_size=0):
        path = Path(dest_dir) / "probe.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(html.encode("utf-8"))
        return SimpleNamespace(path=path, final_url=url, sha256="h-html")

    monkeypatch.setattr(image_crawler, "download_file", fake_download)
    empty = crawl_image(row, cfg, object(), _NoWait())
    assert empty.status == "needs_review" and "no suitable images" in empty.message
