#!/usr/bin/env python3
# tests/cleaning/test_clean_sources.py — Exercise the offline cleaning workflow.
from __future__ import annotations

# ruff: noqa: RUF001
# These tests deliberately compare Persian digits, Arabic forms and math symbols.
from csv import DictReader
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from docling_core.types.doc import DoclingDocument, ListItem
from pytest import mark, raises, skip
from yaml import safe_dump

from src.ingestion.clean_sources import INPUT, REGISTER, SAMPLE, Settings, run
from src.ingestion.cleaning.normalize import check_evidence, format_math, normalize_text
from src.ingestion.crawlers.common import sha256_text


def make_settings(tmp_path: Path) -> Settings:
    """Create an independent register and working directory."""
    config: Settings = Settings(
        tmp_path / "input",
        tmp_path / "output",
        tmp_path / "register.csv",
        revision="1.0",
        include_all=True,
    )
    config.folder.mkdir()
    config.register.write_text(
        "source_id,url,purpose,content_type,permission_status\n", encoding="utf-8"
    )
    return config


def add_source(config: Settings, name: str, body: str, purpose: str = "rag") -> Path:
    """Write a Markdown source following the crawler contract."""
    url: str = f"https://example.org/{name}"
    path: Path = config.folder / f"{name}.md"
    if not path.exists():
        with config.register.open("a", encoding="utf-8") as register:
            register.write(f"{name},{url},{purpose},html,approved\n")
    meta: dict[str, str] = {
        "source_id": name,
        "source_uri": url,
        "canonical_url": url,
        "publisher": "Example",
        "source_type": "html",
        "retrieved_at": "2026-01-01T10:00:00+00:00",
        "permission_status": "approved",
        "language": "fa",
        "content_hash": sha256_text(body.strip() + "\n"),
        "ocr_status": "not_needed",
    }
    path.write_text(f"---\n{safe_dump(meta)}---\n\n{body}\n", encoding="utf-8")
    return path


def test_incremental_discovery_and_version_history(tmp_path: Path) -> None:
    """Ensure new documents and revisions leave completed files untouched."""
    config: Settings = make_settings(tmp_path)
    source: Path = add_source(config, "a", "# سکه\n\nقیمت سکه")
    initial: bytes = source.read_bytes()
    assert run(config) == 0
    ledger: Path = config.output / "index.csv"
    first: Path = config.output / "v1.0/a.json"
    old: int = first.stat().st_mtime_ns
    stamp: int = ledger.stat().st_mtime_ns
    config = replace(config, include_all=False)
    assert run(config) == 0
    assert ledger.stat().st_mtime_ns == stamp
    add_source(config, "b", "## نمونه\n\nقیمت طلای ۱۸ عیار")
    assert run(config) == 0
    assert (config.output / "v1.0/b.json").exists()
    assert first.stat().st_mtime_ns == old
    assert run(replace(config, revision="2.0")) == 0
    assert len(list((config.output / "v2.0").glob("*.json"))) == 2
    assert run(config) == 0
    assert first.stat().st_mtime_ns == old
    assert source.read_bytes() == initial
    with ledger.open(encoding="utf-8") as stream:
        entries: list[dict[str, str]] = list(DictReader(stream))
    assert len(entries) == 4
    for entry in entries:
        assert datetime.fromisoformat(entry["processed_at_utc"]).tzinfo


def test_modified_input_and_corrupt_or_missing_output(tmp_path: Path) -> None:
    """Repair a broken cache entry and invalidate changes to the input."""
    config: Settings = make_settings(tmp_path)
    add_source(config, "a", "متن قدیمی")
    assert run(config) == 0
    result: Path = config.output / "v1.0/a.json"
    result.write_text("corrupt", encoding="utf-8")
    assert run(config) == 0
    assert "متن قدیمی" in result.read_text(encoding="utf-8")
    result.unlink()
    assert run(config) == 0
    assert result.exists()
    add_source(config, "a", "متن جدید")
    assert run(config) == 0
    assert "متن جدید" in result.read_text(encoding="utf-8")


def test_failed_sources_do_not_block_or_poison_successes(tmp_path: Path) -> None:
    """Commit valid inputs independently and fail the run for rejected inputs."""
    config: Settings = make_settings(tmp_path)
    add_source(config, "rate", "نرخ روز", purpose="rate")
    add_source(config, "broken", "متن").write_text("---\n", encoding="utf-8")
    add_source(config, "empty", "")
    bad: Path = add_source(config, "modified", "نسخه اولیه")
    with bad.open("a", encoding="utf-8") as stream:
        stream.write("unregistered edit")
    add_source(config, "ok", "متن معتبر")
    assert run(config) == 1
    assert [p.stem for p in (config.output / "v1.0").glob("*.json")] == ["ok"]
    with (config.output / "index.csv").open(encoding="utf-8") as stream:
        assert [row["source_id"] for row in DictReader(stream)] == ["ok"]


def test_repeated_paragraphs_and_different_amounts(tmp_path: Path) -> None:
    """Keep distinct figures and retain both locations for identical passages."""
    config: Settings = make_settings(tmp_path)
    sentence: str = "این مثال برای توضیح هزینه ساخت یک قطعه با مبلغ ۱۲۰۰ تومان است."
    changed: str = sentence.replace("۱۲۰۰", "۱۳۰۰")
    add_source(config, "one", "\n\n".join([sentence, sentence, changed]))
    assert run(config) == 0
    doc: DoclingDocument = DoclingDocument.load_from_json(
        config.output / "v1.0/one.json"
    )
    assert [t.text for t in doc.texts] == [sentence, changed]
    for item, field in zip(
        doc.texts, ("goldfx__duplicate_lines", "goldfx__similar_to_line"), strict=True
    ):
        assert item.meta and item.meta.get_custom_part()[field]


def test_autolink_and_bare_marker_keep_source_blocks(tmp_path: Path) -> None:
    config: Settings = make_settings(tmp_path)
    line = "اطلاعیه در www.estjt.ir درج شده است."
    path: Path = add_source(config, "one", f"# اطلاعیه\n\n00.\n\n{line}")
    assert run(config) == 0
    doc = DoclingDocument.load_from_json(config.output / "v1.0/one.json")
    assert [item.text for item in doc.texts] == ["اطلاعیه", "۰۰.", line]
    original = path.read_text().splitlines()
    for item, text in zip(doc.texts[1:], ("00.", line), strict=True):
        source_line = original.index(text) + 1
        assert item.meta.get_custom_part()["goldfx__lines"] == [source_line, source_line]


@mark.parametrize(
    ("raw", "expected"),
    [
        ("قیت طلا 614.2دلار", "قیمت طلا ۶۱۴.۲ دلار"),
        ("\\u200cكارت كيفى\u200f", "کارت کیفی"),
        ("فاکتور های  طلا", "فاکتور‌های طلا"),
        ("کد: ST-4-20/00", "کد: ST-4-20/00"),
        ("عیار900 و 4.608گرم", "عیار ۹۰۰ و ۴.۶۰۸ گرم"),
        ("ب- تبعات كيفرى", "ب- تبعات کیفری"),
        ("1404/09/30", "۱۴۰۴/۰۹/۳۰"),
        ("مستعمر", "مستعمر"),
        ("همچنین، \u200c به مردم", "همچنین، به مردم"),
    ],
)
def test_review_rules_preserve_persian_meaning(raw: str, expected: str) -> None:
    """Check reusable normalization separately from the reviewed scan edits."""
    assert normalize_text(raw) == expected
    assert normalize_text(expected) == expected


def test_precision_and_negation_guards() -> None:
    """Reject numerical, mathematical and semantic regressions."""
    assert format_math("614.2*915/9.5742=58698") == "614.2 × 915 ÷ 9.5742 = 58698"
    with raises(ValueError, match="numbers"):
        check_evidence("398.700", "۳۹۸.۷")
    with raises(ValueError, match="operators"):
        check_evidence("۲ × ۳", "۲ ÷ ۳")
    with raises(ValueError, match="qualifiers"):
        check_evidence("مجاز نیست", "مجاز است")


def test_real_phase_zero_corpus(tmp_path: Path) -> None:
    """Check all seven source-specific contracts when crawl inputs are available."""
    if not all((INPUT / f"{sid}.md").is_file() for sid in SAMPLE):
        skip("Local phase-0 crawl artifacts unavailable")
    config: Settings = Settings(INPUT, tmp_path, REGISTER, revision="1")
    assert run(config) == 0
    folder: Path = tmp_path / "v1"
    assert {p.stem for p in folder.glob("*.json")} == SAMPLE
    doc: DoclingDocument = DoclingDocument.load_from_json(folder / "tgju-rag-007.json")
    assert len(doc.tables) == 2
    assert not any("**" in t.text for t in doc.texts)
    table = doc.tables[1]
    assert table.meta is not None
    linear: str = table.meta.get_custom_part()["goldfx__linearized"]
    assert "سود فروشنده, مبلغ (تومان) = ۴٬۰۲۵٬۰۰۰" in linear
    assert "۶۲٬۶۷۷٬۵۰۰" in linear
    doc = DoclingDocument.load_from_json(folder / "estjt-rag-002.json")
    assert sum(isinstance(t, ListItem) for t in doc.texts) == 13
    doc = DoclingDocument.load_from_json(folder / "estjt-rag-008.json")
    content: str = " ".join(t.text for t in doc.texts)
    assert "۱۴۰۴/۰۹/۳۰" in content and "مستمر" in content
    assert "www.estjt.ir" not in content and "کاربری" not in content
    assert {
        t.meta.get_custom_part().get("goldfx__page") for t in doc.texts if t.meta
    } == {None, 1, 2}
    assert [i.marker for i in doc.texts if isinstance(i, ListItem)][-6:] == [
        f"{n}." for n in range(1, 7)
    ]
    doc = DoclingDocument.load_from_json(folder / "estjt-rag-005.json")
    assert any("ST-4-20/00" in t.text for t in doc.texts)
    doc = DoclingDocument.load_from_json(folder / "tgju-rag-004.json")
    assert any("۳۹۸.۷۰۰" in t.text and "÷" in t.text for t in doc.texts)
    doc = DoclingDocument.load_from_json(folder / "tgju-rag-006.json")
    assert any("÷ ۳۱.۱۰۳" in t.text for t in doc.texts)
    doc = DoclingDocument.load_from_json(folder / "estjt-rag-040.json")
    assert any(
        t.meta
        and "historical_quote" in t.meta.get_custom_part().get("goldfx__context", [])
        for t in doc.texts
    )
    assert (
        doc.body.meta
        and doc.body.meta.get_custom_part()["goldfx__attribution"] == "ایسنا"
    )
