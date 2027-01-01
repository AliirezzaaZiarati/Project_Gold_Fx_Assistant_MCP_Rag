"""Exercise full-corpus checking and publishing with local fixture sources."""
from __future__ import annotations

from csv import DictWriter
from json import loads
from pathlib import Path
from sys import argv

from pytest import CaptureFixture, MonkeyPatch, raises
from yaml import safe_dump

from src.ingestion import chunk_documents
from src.ingestion.clean_sources import Settings, run
from src.ingestion.crawlers.common import sha256_text


def test_full_corpus_reports_all_failures_before_export(
    tmp_path: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    config = Settings(
        folder=tmp_path / "markdown",
        output=tmp_path / "cleaning",
        register=tmp_path / "register.csv",
        include_all=True,
    )
    manifest = tmp_path / "manifest.csv"
    config.folder.mkdir()
    with (
        config.register.open("w", encoding="utf-8", newline="") as register_file,
        manifest.open("w", encoding="utf-8", newline="") as manifest_file,
    ):
        register = DictWriter(
            register_file,
            ("source_id", "url", "purpose", "content_type", "permission_status", "access_route"),
        )
        crawl = DictWriter(
            manifest_file, ("source_id", "status", "md_path", "source_uri", "content_type")
        )
        register.writeheader()
        crawl.writeheader()
        for source_id in ("good", "missing", "stale", "overlong"):
            url = f"https://example.org/{source_id}"
            path = config.folder / f"{source_id}.md"
            body = "# قیمت طلا\n\n"
            body += ("توضیح " * 460 if source_id == "overlong" else "") + "اجرت ساخت.\n"
            meta = {
                "source_id": source_id, "source_uri": url, "canonical_url": url,
                "source_type": "html", "source_title": "قیمت طلا", "publisher": "example",
                "permission_status": "approved", "language": "fa", "ocr_status": "not_needed",
                "retrieved_at": "2026-01-01T10:00:00+00:00",
                "content_hash": sha256_text(body),
            }
            path.write_text(f"---\n{safe_dump(meta)}---\n\n{body}", encoding="utf-8")
            register.writerow({
                "source_id": source_id, "url": url, "purpose": "rag",
                "content_type": "html", "permission_status": "approved", "access_route": "crawl",
            })
            crawl.writerow({
                "source_id": source_id, "status": "ok", "md_path": str(path),
                "source_uri": url, "content_type": "html",
            })
    assert run(config) == 0
    (config.output / "v1.0.0/missing.json").unlink()
    with (config.folder / "stale.md").open("a", encoding="utf-8") as stream:
        stream.write("\n")
    monkeypatch.setattr(chunk_documents, "INPUT", config.folder)
    monkeypatch.setattr(chunk_documents, "OUTPUT", config.output)
    monkeypatch.setattr(chunk_documents, "REGISTER", config.register)
    monkeypatch.setattr(chunk_documents, "MANIFEST", manifest)
    monkeypatch.setattr(
        chunk_documents, "_load_token_counter",
        lambda _: lambda text, *, add_special_tokens: (
            len(text.split()) + (2 if add_special_tokens else 0)
        ),
    )

    monkeypatch.setattr("sys.argv", [argv[0], "--all", "--check"])
    assert chunk_documents.main() == 1
    report = loads(capsys.readouterr().out)
    assert (report["expected"], report["passed"], report["failed"], report["needs_review"]) == (
        4, 1, 2, 1
    )
    assert report["output"] is None
    results = {doc["source_id"]: doc for doc in report["documents"]}
    assert results["missing"]["stage"] == "docling"
    assert "SHA-256" in results["stale"]["error"]
    assert results["overlong"]["reviews"][0]["tokens"] > 448

    output = tmp_path / "chunks.jsonl"
    output.write_text("previous output", encoding="utf-8")
    export = [argv[0], "--all", "--export-jsonl", str(output)]
    monkeypatch.setattr("sys.argv", export)
    assert chunk_documents.main() == 1
    assert output.read_text(encoding="utf-8") == "previous output"
    assert loads(capsys.readouterr().out)["output"] is None

    monkeypatch.setattr(
        "sys.argv",
        [*export, "--exclude-fatal", "missing", "--exclude-fatal", "stale",
         "--exclude-fatal", "overlong"],
    )
    assert chunk_documents.main() == 0
    assert loads(capsys.readouterr().out)["excluded"] == ["missing", "overlong", "stale"]
    assert {loads(line)["source_id"] for line in output.read_text().splitlines()} == {"good"}


def test_full_export_rejects_default_sample_path(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", [argv[0], "--all", "--export-jsonl"])
    with raises(SystemExit, match="2"):
        chunk_documents.main()
