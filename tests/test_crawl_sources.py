"""Offline tests for crawl_sources (selection, dispatch, manifest merge)."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.ingestion import crawl_sources
from src.ingestion.crawlers.common import (
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    STATUS_OK_OCR_PENDING,
    STATUS_SKIPPED_DONE,
    STATUS_SKIPPED_NOT_APPROVED,
    STATUS_SKIPPED_RATE,
    STATUS_SKIPPED_ROUTE,
    CrawlResult,
    SourceRow,
    load_config,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "crawl_config.yaml"


def make_row(source_id: str, content_type: str = "html", purpose: str = "rag", **overrides) -> SourceRow:
    data = dict(
        source_id=source_id, url="https://x.ir/1", publisher="X", purpose=purpose,
        content_type=content_type, pdf_type="", access_route="crawl",
        permission_status="approved", permission_evidence="e", check_date="d",
    )
    data.update(overrides)
    return SourceRow(**data)


@pytest.fixture
def cfg() -> dict:
    return load_config(CONFIG_PATH)


def args_for(*extra: str):
    return crawl_sources.parse_args(list(extra))


def test_select_rows_filters_and_limit(cfg: dict) -> None:
    rows = [
        make_row("a-rag-1"),
        make_row("a-rate-1", purpose="rate"),
        make_row("a-rag-2", permission_status="pending"),
        make_row("a-rag-3", access_route="snapshot"),
        make_row("a-rag-4", content_type="image"),
        make_row("a-rag-5"),
    ]
    planned = crawl_sources.select_rows(rows, args_for(), cfg, {})
    assert [(r.source_id, p) for r, p in planned] == [
        ("a-rag-1", "crawl"),
        ("a-rate-1", STATUS_SKIPPED_RATE),
        ("a-rag-2", STATUS_SKIPPED_NOT_APPROVED),
        ("a-rag-3", STATUS_SKIPPED_ROUTE),
        ("a-rag-4", "crawl"),
        ("a-rag-5", "crawl"),
    ]

    limited = crawl_sources.select_rows(rows, args_for("--limit", "2"), cfg, {})
    assert [r.source_id for r, p in limited if p == "crawl"] == ["a-rag-1", "a-rag-4"]
    assert all(r.source_id != "a-rag-5" for r, _ in limited)  # beyond limit is dropped, not skipped

    typed = crawl_sources.select_rows(rows, args_for("--type", "image"), cfg, {})
    assert [r.source_id for r, _ in typed] == ["a-rag-4"]

    by_id = crawl_sources.select_rows(rows, args_for("--only-id", "a-rag-5"), cfg, {})
    assert [r.source_id for r, _ in by_id] == ["a-rag-5"]

    rates = crawl_sources.select_rows(rows, args_for("--include-rate-sources"), cfg, {})
    assert dict((r.source_id, p) for r, p in rates)["a-rate-1"] == "crawl"


def test_is_already_done_checks_files_and_assets(cfg: dict, tmp_path: Path) -> None:
    md = tmp_path / "a.md"
    md.write_text("x", encoding="utf-8")
    assets = tmp_path / "raw" / "images"
    assets.mkdir(parents=True)
    row = make_row("a-rag-1")
    ok = {"status": STATUS_OK, "md_path": str(md), "raw_dir": ""}
    pending = {"status": STATUS_OK_OCR_PENDING, "md_path": str(md), "raw_dir": str(assets.parent)}
    failed = {"status": "failed_http", "md_path": str(md), "raw_dir": ""}

    assert crawl_sources.is_already_done(row, {"a-rag-1": ok})
    assert not crawl_sources.is_already_done(row, {"a-rag-1": failed})
    assert not crawl_sources.is_already_done(row, {})
    assert not crawl_sources.is_already_done(row, {"a-rag-1": pending})  # no image file yet

    (assets / "img-001.jpg").write_bytes(b"x")
    assert crawl_sources.is_already_done(row, {"a-rag-1": pending})

    md.unlink()
    assert not crawl_sources.is_already_done(row, {"a-rag-1": ok})


def test_select_rows_skips_done_unless_force(cfg: dict, tmp_path: Path) -> None:
    md = tmp_path / "a.md"
    md.write_text("x", encoding="utf-8")
    old = {"a-rag-1": {"status": STATUS_OK, "md_path": str(md), "raw_dir": ""}}
    rows = [make_row("a-rag-1")]
    assert crawl_sources.select_rows(rows, args_for(), cfg, old)[0][1] == STATUS_SKIPPED_DONE
    assert crawl_sources.select_rows(rows, args_for("--force"), cfg, old)[0][1] == "crawl"


def test_dispatch_row_handles_unknown_type_and_exceptions(cfg: dict) -> None:
    unknown = crawl_sources.dispatch_row(make_row("a", content_type="video"), cfg, None, None, crawlers={})
    assert unknown.status == "failed_unsupported_type"

    def boom(row, cfg, session, limiter):
        raise RuntimeError("kaboom")

    broken = crawl_sources.dispatch_row(make_row("a"), cfg, None, None, crawlers={"html": boom})
    assert broken.status == "failed_unexpected" and "kaboom" in broken.message
    assert broken.duration_s >= 0


def test_run_batch_order_and_workers(cfg: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_crawler(row, cfg, session, limiter):
        calls.append(row.source_id)
        return CrawlResult.from_row(row, STATUS_OK, "ok")

    monkeypatch.setattr(crawl_sources, "build_session", lambda cfg: object())
    monkeypatch.setattr(crawl_sources, "DomainRateLimiter", lambda delay: object())
    rows = [make_row("a-1"), make_row("a-rate", purpose="rate"), make_row("a-2")]
    tasks = crawl_sources.select_rows(rows, args_for("--workers", "2"), cfg, {})
    results = crawl_sources.run_batch(tasks, args_for("--workers", "2"), cfg, crawlers={"html": fake_crawler})

    assert [r.source_id for r in results] == ["a-1", "a-rate", "a-2"]
    assert [r.status for r in results] == [STATUS_OK, STATUS_SKIPPED_RATE, STATUS_OK]
    assert sorted(calls) == ["a-1", "a-2"]


def test_merge_and_manifest_roundtrip(tmp_path: Path) -> None:
    old = {"a-1": {"source_id": "a-1", "status": STATUS_OK, "md_path": "x.md", "content_hash": "old"}}
    done = CrawlResult.from_row(make_row("a-1"), STATUS_SKIPPED_DONE)
    review = CrawlResult.from_row(make_row("a-2"), STATUS_NEEDS_REVIEW, "short")
    merged = crawl_sources.merge_manifest(old, [done, review])
    assert merged["a-1"]["md_path"] == "x.md" and merged["a-1"]["content_hash"] == "old"
    assert merged["a-2"]["status"] == STATUS_NEEDS_REVIEW

    path = tmp_path / "manifest.csv"
    crawl_sources.write_manifest(path, merged)
    loaded = crawl_sources.load_manifest(path)
    assert list(loaded) == ["a-1", "a-2"]
    assert loaded["a-2"]["status"] == STATUS_NEEDS_REVIEW
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert not list(tmp_path.glob("*.tmp"))


def test_main_dry_run_does_not_write_manifest(cfg: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = tmp_path / "cfg.yaml"
    import yaml

    cfg["paths"]["manifest_csv"] = str(tmp_path / "manifest.csv")
    cfg["paths"]["log_file"] = str(tmp_path / "crawl.log")
    cfg["paths"]["register_csv"] = str(CONFIG_PATH.parents[1] / cfg["paths"]["register_csv"])
    config_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    code = crawl_sources.main(["--config", str(config_path), "--dry-run", "--type", "pdf"])
    assert code == 0
    out = capsys.readouterr().out
    assert "estjt-rag-005" in out and "estjt-rag-043" in out and "crawl" in out
    assert not (tmp_path / "manifest.csv").exists()
