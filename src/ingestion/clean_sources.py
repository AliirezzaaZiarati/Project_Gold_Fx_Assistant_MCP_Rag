#!/usr/bin/env python3
# src/ingestion/clean_sources.py — Run with python -m src.ingestion.clean_sources  # noqa: EXE001
from __future__ import annotations

from argparse import ArgumentParser
from collections.abc import Sequence
from csv import DictReader, DictWriter, Error
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from hashlib import sha256
from io import StringIO
from logging import INFO, Logger, basicConfig, getLogger
from pathlib import Path
from re import fullmatch
from sys import stdout
from typing import Final

from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter
from docling.exceptions import ConversionError
from yaml import YAMLError

from .cleaning.pipeline import clean_document
from .cleaning.prepare import Review, Source, load_reviews, read_source
from .crawlers.common import sha256_file, sha256_text, write_text_atomic

# Parameters. Bump this version after changing rules or reviewed OCR corrections.
NORMALIZATION_VERSION: Final[str] = "1.0.0"
ROOT: Final = Path(__file__).resolve().parents[2]
INPUT: Final = ROOT / "data/interim/phase-0/markdown"
OUTPUT: Final = ROOT / "data/processed/phase-0/cleaning"
REGISTER: Final = ROOT / "docs/SOURCE_REGISTER.csv"
LOGGER: Final[Logger] = getLogger("goldfx.cleaning")
SAMPLE: Final = frozenset(
    {
        "tgju-rag-004",
        "tgju-rag-006",
        "tgju-rag-007",
        "estjt-rag-002",
        "estjt-rag-040",
        "estjt-rag-005",
        "estjt-rag-008",
    }
)


@dataclass(slots=True, frozen=True)
class Settings:
    """Select the input corpus and the target cleaning revision."""

    folder: Path = INPUT
    output: Path = OUTPUT
    register: Path = REGISTER
    revision: str = NORMALIZATION_VERSION
    include_all: bool = False
    include: frozenset[str] = frozenset()


@dataclass(slots=True, frozen=True)
class Entry:
    """Record a validated artifact or a deliberately deferred source."""

    source_id: str
    status: str
    normalization_version: str = ""
    processed_at_utc: str = ""
    source_sha256: str = ""
    output_sha256: str = ""
    output_path: str = ""


Key = tuple[str, str]
Index = dict[Key, Entry]
Register = dict[str, dict[str, str]]
COLUMNS: Final = tuple(f.name for f in fields(Entry))


def _read_index(path: Path) -> Index:
    entries: Index = {}
    if not path.exists():
        return entries
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader: DictReader[str] = DictReader(stream)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError(f"Unexpected columns in {path}")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"Incomplete row in {path}")
            entry: Entry = Entry(**row)
            key: Key = (entry.source_id, entry.normalization_version)
            if key in entries or entry.status not in {"passed", "deferred"}:
                raise ValueError(f"Invalid or duplicate index entry: {key}")
            entries[key] = entry
    return entries


def _save_index(path: Path, entries: Index) -> None:
    with StringIO(newline="") as stream:
        writer: DictWriter[str] = DictWriter(stream, COLUMNS, lineterminator="\n")
        writer.writeheader()
        for key in sorted(entries):
            writer.writerow(asdict(entries[key]))
        write_text_atomic(path, stream.getvalue())


def _register(path: Path) -> Register:
    rows: Register = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in DictReader(stream):
            name: str = row.get("source_id", "")
            if not name or name in rows:
                raise ValueError(f"Missing or duplicate register ID: {name}")
            rows[name] = row
    return rows


def _passed(message: str) -> None:
    LOGGER.info("  [PASS] %s", message)


def _current(entry: Entry | None, raw_hash: str, dest: Path) -> bool:
    # A CSV alone is insufficient if an output was deleted or truncated.
    return bool(
        entry
        and entry.status == "passed"
        and entry.source_sha256 == raw_hash
        and entry.output_path == f"{dest.parent.name}/{dest.name}"
        and dest.is_file()
        and entry.output_sha256 == sha256_file(dest)
    )


def _process(
    path: Path,
    config: Settings,
    entries: Index,
    row: dict[str, str],
    reviews: dict[str, Review],
    converter: DocumentConverter,
) -> Entry | None:
    name: str = path.stem
    if not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("Invalid source ID")
    if row.get("permission_status") != "approved" or row.get("purpose") != "rag":
        raise ValueError("Not registered and approved for RAG")
    revision: str = config.revision
    relative: str = f"v{revision}/{name}.json"
    destination: Path = config.output / relative
    raw: bytes = path.read_bytes()
    fingerprint: str = sha256(raw).hexdigest()
    if _current(entries.get((name, revision)), fingerprint, destination):
        LOGGER.info("[SKIP] %s already verified at v%s", name, revision)
        return None
    LOGGER.info("[CLEAN] %s -> %s", name, relative)
    source: Source = read_source(
        name, raw.decode("utf-8-sig").replace("\r\n", "\n"), row
    )
    _passed("Permission, source identity, metadata and content hash")
    data: str = clean_document(source, reviews.get(name), converter, revision, _passed)
    write_text_atomic(destination, data)
    digest: str = sha256_text(data)
    if sha256_file(destination) != digest:
        raise OSError("Saved file checksum mismatch")
    return Entry(
        name,
        "passed",
        revision,
        datetime.now(UTC).isoformat(timespec="seconds"),
        fingerprint,
        digest,
        relative,
    )


def _discover(config: Settings, ledger: Path, entries: Index) -> list[Path]:
    if not fullmatch(r"[0-9]+(?:\.[0-9]+)*", config.revision):
        raise ValueError("Specify a numeric cleaning revision, for example 1.0.0")
    files: list[Path] = sorted(config.folder.glob("*.md"))
    if not files:
        raise ValueError(f"No Markdown files in {config.folder}")
    names: set[str] = {f.stem for f in files}
    if missing := config.include - names:
        raise ValueError(f"Unknown input IDs: {sorted(missing)}")
    # Freeze the initial backlog once. IDs discovered on later runs are new,
    # even if they are not in the original seven-document experiment.
    if not ledger.exists() and not config.include_all:
        if missing := SAMPLE - names:
            raise ValueError(f"Missing phase-0 samples: {sorted(missing)}")
        for name in names - SAMPLE:
            entries[name, ""] = Entry(name, "deferred")
        if entries:
            _save_index(ledger, entries)
    return [
        f
        for f in files
        if config.include_all or f.stem in config.include or (f.stem, "") not in entries
    ]


def run(config: Settings) -> int:
    """Process eligible documents sequentially and checkpoint each verified output."""
    ledger: Path = config.output / "index.csv"
    entries: Index = _read_index(ledger)
    register: Register = _register(config.register)
    reviews: dict[str, Review] = load_reviews()
    pending: list[Path] = _discover(config, ledger, entries)
    deferred: int = sum(e.status == "deferred" for e in entries.values())
    LOGGER.info(
        "Cleaning v%s | selected=%d | deferred=%d",
        config.revision,
        len(pending),
        deferred,
    )
    converter: DocumentConverter = DocumentConverter(allowed_formats=[InputFormat.MD])
    completed: int = 0
    failed: int = 0
    for path in pending:
        name: str = path.stem
        try:
            entry: Entry | None = _process(
                path, config, entries, register.get(name, {}), reviews, converter
            )
        except (ValueError, YAMLError, ConversionError, OSError) as exc:
            failed += 1
            LOGGER.error("[FAIL] %s | review required: %s", name, exc)
            continue
        if entry is None:
            continue
        entries.pop((name, ""), None)
        entries[name, config.revision] = entry
        _save_index(ledger, entries)
        _passed(f"{name} saved and indexed")
        completed += 1
    result: str = "FAILED" if failed else "FINAL OK"
    skipped: int = len(pending) - completed - failed
    LOGGER.info(
        "[%s] cleaned=%d skipped=%d failed=%d", result, completed, skipped, failed
    )
    return int(bool(failed))


def main(argv: Sequence[str] | None = None) -> int:
    """Clean the phase-0 sample and newly registered Markdown files."""
    basicConfig(format="%(message)s", stream=stdout)
    LOGGER.setLevel(INFO)
    parser: ArgumentParser = ArgumentParser(description=main.__doc__)
    parser.add_argument(
        "--all", action="store_true", help="Include the initial backlog"
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="SOURCE_ID",
        help="Also enable a deferred source (repeatable)",
    )
    args = parser.parse_args(argv)
    try:
        return run(Settings(include_all=args.all, include=frozenset(args.include)))
    except (Error, OSError, ValueError, YAMLError) as exc:
        LOGGER.error("[FAIL] %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
