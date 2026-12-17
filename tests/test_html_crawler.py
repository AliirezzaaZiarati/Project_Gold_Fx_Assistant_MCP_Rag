"""Offline tests for html_crawler (pure functions + a fake-network crawl)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from bs4 import BeautifulSoup

from src.ingestion.crawlers import html_crawler
from src.ingestion.crawlers.common import SourceRow, load_config
from src.ingestion.crawlers.html_crawler import (
    clean_container,
    crawl_html,
    drop_leading_title,
    extract_canonical_url,
    extract_published_at,
    extract_title,
    html_to_markdown,
    select_main_container,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "crawl_config.yaml"

SAMPLE = """<html><head>
<title>عنوان صفحه | اتحادیه نمونه</title>
<meta property="og:title" content="عنوان og | اتحادیه نمونه">
<link rel="canonical" href="https://example.ir/canonical/">
<meta property="article:published_time" content="2022-11-05T10:00:57+00:00">
</head><body>
<nav>menu menu</nav>
<main><h1>عنوان مقاله</h1>
<div class="news-article-single-content">
  <h2>بخش اول</h2>
  <p>متن بند اول با a*b/c و snake_case.</p>
  <ul><li>مورد یک</li><li>مورد دو</li></ul>
  <table><tr><th>ستون</th><th>مقدار</th></tr><tr><td>طلا</td><td>۱۰</td></tr></table>
  <div class="social-share">share me</div>
  <script>alert(1)</script>
</div>
<div class="related">اخبار مرتبط</div>
</main></body></html>"""

DOMAIN_CFG = {
    "main_selectors": ["#missing", ".news-article-single-content"],
    "title_selector": "main h1",
    "exclude_selectors": [".social-share"],
}


@pytest.fixture
def soup() -> BeautifulSoup:
    return BeautifulSoup(SAMPLE, "lxml")


def test_select_main_container_tries_selectors_in_order(soup: BeautifulSoup) -> None:
    container = select_main_container(soup, DOMAIN_CFG)
    assert container is not None and "news-article-single-content" in container["class"]
    assert select_main_container(soup, {"main_selectors": ["#nope"]}) is None
    assert select_main_container(soup, {}) is None


def test_extract_title_priority_and_fallbacks(soup: BeautifulSoup) -> None:
    seps = [" | "]
    assert extract_title(soup, DOMAIN_CFG, seps) == "عنوان مقاله"
    no_h1 = BeautifulSoup(SAMPLE.replace("<h1>عنوان مقاله</h1>", ""), "lxml")
    assert extract_title(no_h1, {}, seps) == "عنوان og"
    only_title = BeautifulSoup("<html><head><title>فقط عنوان | سایت</title></head></html>", "lxml")
    assert extract_title(only_title, {}, seps) == "فقط عنوان"
    assert extract_title(BeautifulSoup("<html></html>", "lxml"), {}, seps) == ""


def test_canonical_and_published_at(soup: BeautifulSoup) -> None:
    assert extract_canonical_url(soup, "https://fallback") == "https://example.ir/canonical/"
    assert extract_canonical_url(BeautifulSoup("<html></html>", "lxml"), "https://fallback") == "https://fallback"
    assert extract_published_at(soup, None) == "2022-11-05T10:00:57+00:00"
    ld = BeautifulSoup('<script type="application/ld+json">{"datePublished": "2014-10-17 01:28:57"}</script>', "lxml")
    assert extract_published_at(ld, None) == "2014-10-17 01:28:57"
    modified_only = BeautifulSoup('<meta property="article:modified_time" content="2025-01-01">', "lxml")
    assert extract_published_at(modified_only, None) is None


def test_clean_and_convert_keeps_structure(soup: BeautifulSoup) -> None:
    container = select_main_container(soup, DOMAIN_CFG)
    cleaned = clean_container(container, ["script", ".social-share"])
    markdown = html_to_markdown(cleaned)
    assert "## بخش اول" in markdown
    assert "* مورد یک" in markdown or "- مورد یک" in markdown
    assert "| ستون | مقدار |" in markdown or "ستون" in markdown and "|" in markdown
    assert "a*b/c" in markdown and "snake_case" in markdown  # not escaped
    assert "share me" not in markdown and "alert" not in markdown
    assert "\n\n\n" not in markdown


def test_drop_leading_title() -> None:
    assert drop_leading_title("# عنوان\n\nمتن", "عنوان") == "متن"
    assert drop_leading_title("متن بدون عنوان", "عنوان") == "متن بدون عنوان"


def _fake_session(html: str, final_url: str = "https://example.ir/a") -> SimpleNamespace:
    response = SimpleNamespace(
        content=html.encode("utf-8"), encoding=None, url=final_url,
        headers={"Content-Type": "text/html"}, raise_for_status=lambda: None,
    )
    return SimpleNamespace(get=lambda url, **kwargs: response)


class _NoWait:
    def wait(self, domain: str) -> None:
        pass


@pytest.fixture
def cfg(tmp_path: Path) -> dict:
    config = load_config(CONFIG_PATH)
    config["paths"]["markdown_dir"] = str(tmp_path / "md")
    config["html"]["domains"] = {"example.ir": DOMAIN_CFG}
    config["html"]["min_chars"] = 20
    return config


@pytest.fixture
def row() -> SourceRow:
    return SourceRow("x-rag-001", "https://example.ir/a", "X", "rag", "html", "", "crawl", "approved", "e", "d")


def test_crawl_html_success(cfg: dict, row: SourceRow, tmp_path: Path) -> None:
    result = crawl_html(row, cfg, _fake_session(SAMPLE), _NoWait())
    assert result.status == "ok" and result.extraction_method == "css_selector"
    assert result.source_title == "عنوان مقاله" and result.canonical_url == "https://example.ir/canonical/"
    text = (tmp_path / "md" / "x-rag-001.md").read_text(encoding="utf-8")
    assert text.count("# عنوان مقاله") == 1
    front = yaml.safe_load(text.split("---\n")[1])
    assert front["published_at"] == "2022-11-05T10:00:57+00:00" and front["raw_sha256"] is None


def test_crawl_html_falls_back_to_trafilatura_and_flags_review(cfg: dict, row: SourceRow) -> None:
    cfg["html"]["domains"] = {}
    html = "<html><body><article><p>" + ("جمله آزمایشی برای استخراج عمومی. " * 30) + "</p></article></body></html>"
    result = crawl_html(row, cfg, _fake_session(html), _NoWait())
    assert result.extraction_method == "trafilatura" and result.status == "needs_review"


def test_crawl_html_empty_page_and_http_failure(cfg: dict, row: SourceRow) -> None:
    empty = crawl_html(row, cfg, _fake_session("<html><body></body></html>"), _NoWait())
    assert empty.status == "needs_review" and not empty.md_path

    import requests

    def boom(url, **kwargs):
        raise requests.ConnectionError("down")

    failed = crawl_html(row, cfg, SimpleNamespace(get=boom), _NoWait())
    assert failed.status == "failed_http" and "down" in failed.message


def test_crawl_html_rejects_non_html(cfg: dict, row: SourceRow) -> None:
    response = SimpleNamespace(
        content=b"%PDF-1.4", encoding=None, url=row.url,
        headers={"Content-Type": "application/pdf"}, raise_for_status=lambda: None,
    )
    result = crawl_html(row, cfg, SimpleNamespace(get=lambda url, **kw: response), _NoWait())
    assert result.status == "failed_unsupported_type"
    assert html_crawler.METHOD_CSS == "css_selector"
