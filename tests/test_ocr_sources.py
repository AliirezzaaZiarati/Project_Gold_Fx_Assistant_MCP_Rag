"""Offline tests for ocr_sources with a fake OCR function."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.ingestion import ocr_sources
from src.ingestion.ocr_sources import (
    load_results,
    process_row,
    split_markdown,
    write_results,
)

CFG = {"ocr": {"min_chars": 10}}


def make_source(tmp_path: Path, names: list[str], ocr_status: str = "pending") -> dict[str, str]:
    raw = tmp_path / "raw" / "x-1"
    (raw / "images").mkdir(parents=True)
    for name in names:
        (raw / "images" / name).write_bytes(b"x")
    md = tmp_path / "md" / "x-1.md"
    md.parent.mkdir()
    front = {"source_id": "x-1", "source_title": "عنوان", "ocr_status": ocr_status,
             "extraction_method": "image_only", "content_hash": "old"}
    md.write_text(f"---\n{yaml.safe_dump(front, allow_unicode=True, sort_keys=False)}---\n\nstub\n", encoding="utf-8")
    return {"source_id": "x-1", "md_path": str(md), "raw_dir": str(raw)}


def test_ok_updates_markdown(tmp_path: Path) -> None:
    row = make_source(tmp_path, ["img-002.jpg", "img-001.jpg"])
    result = process_row(row, lambda path: f"متن {path.name} کافی است", CFG)
    assert result["status"] == "ok" and result["n_images"] == 2 and result["n_chars"] > 10
    front, body = split_markdown(Path(row["md_path"]))
    assert front["ocr_status"] == "done" and front["extraction_method"] == "oneocr"
    assert front["content_hash"] != "old" and front["source_title"] == "عنوان"
    assert body.index("img-001.jpg") < body.index("img-002.jpg") and "# عنوان" in body


def test_partial_failure_needs_review(tmp_path: Path) -> None:
    row = make_source(tmp_path, ["img-001.jpg", "img-002.jpg"])

    def flaky(path: Path) -> str:
        if path.name == "img-002.jpg":
            raise RuntimeError("bad image")
        return "متن کافی برای تست"

    result = process_row(row, flaky, CFG)
    assert result["status"] == "needs_review" and "img-002.jpg" in result["message"]


def test_failures(tmp_path: Path) -> None:
    row = make_source(tmp_path, ["img-001.jpg"])
    assert process_row(row, lambda p: (_ for _ in ()).throw(RuntimeError("dll")), CFG)["status"] == "failed_ocr"
    assert process_row(row, lambda p: "  ", CFG)["status"] == "failed_empty_text"
    assert split_markdown(Path(row["md_path"]))[0]["ocr_status"] == "pending"  # untouched
    assert process_row({**row, "md_path": "missing.md"}, lambda p: "x", CFG)["status"] == "failed_no_stub"
    empty = make_source(tmp_path / "e", [])
    assert process_row(empty, lambda p: "x", CFG)["status"] == "failed_no_images"


def test_skip_done_unless_force(tmp_path: Path) -> None:
    row = make_source(tmp_path, ["img-001.jpg"], ocr_status="done")
    assert process_row(row, lambda p: "متن کافی برای تست", CFG) is None
    assert process_row(row, lambda p: "متن کافی برای تست", CFG, force=True)["status"] == "ok"


def test_results_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "r.csv"
    write_results(path, {"b": {"source_id": "b", "status": "ok", "n_images": 1, "n_chars": 5, "message": ""},
                         "a": {"source_id": "a", "status": "failed_ocr", "n_images": 2, "n_chars": 0, "message": "m"}})
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert list(load_results(path)) == ["a", "b"] and load_results(path)["a"]["message"] == "m"


def test_main_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = yaml.safe_load(Path("config/crawl_config.yaml").read_text(encoding="utf-8"))
    manifest = tmp_path / "m.csv"
    manifest.write_text("source_id,status,md_path,raw_dir\nx-1,ok_ocr_pending,a.md,raw\nx-2,ok,b.md,raw\n", encoding="utf-8")
    cfg["paths"].update(manifest_csv=str(manifest), log_file=str(tmp_path / "crawl.log"))
    config = tmp_path / "c.yaml"
    config.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert ocr_sources.main(["--config", str(config), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "1 rows" in out and "x-1" in out and "x-2" not in out
