#!/usr/bin/env python3
# tests/chunking/test_finalization.py — Exercise final IDs, split links, and export.
from __future__ import annotations

from dataclasses import replace
from json import loads
from pathlib import Path
from sys import argv

from pytest import CaptureFixture, MonkeyPatch, fixture, raises

from src.ingestion.chunk_documents import DocumentBlocks, load_documents, main
from src.ingestion.chunking.boundaries import DocumentStructure, analyze_boundaries
from src.ingestion.chunking.candidates import ChunkCandidate, build_candidates
from src.ingestion.chunking.config import RunConfig, load_config
from src.ingestion.chunking.contract_v1 import ChunkRecord
from src.ingestion.chunking.export import SCHEMA_PATH, write_jsonl
from src.ingestion.chunking.finalize import FinalizedDocument, finalize_document
from src.ingestion.chunking.relations import (
    BlockRelation,
    DocumentRelations,
    RelationKind,
    analyze_relations,
)


@fixture(scope="module")
def sample() -> dict[str, DocumentBlocks]:
    """Load the approved source sample without requiring a model cache."""
    return {doc.source_id: doc for doc in load_documents()}


def _words(text: str, *, add_special_tokens: bool) -> int:
    return len(text.split()) + (2 if add_special_tokens else 0)


def test_export_is_deterministic_and_keeps_the_bracelet_references(
    tmp_path: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    """Export the same bytes twice and resolve both references to the source table."""
    output: Path = tmp_path / "sample.jsonl"
    monkeypatch.setattr(
        "src.ingestion.chunk_documents._load_token_counter", lambda _: _words
    )
    monkeypatch.setattr("sys.argv", [argv[0], "--export-jsonl", str(output)])
    assert main() == 0
    first: bytes = output.read_bytes()
    assert main() == 0
    assert output.read_bytes() == first
    assert capsys.readouterr().err == ""
    schema = loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema == {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **ChunkRecord.model_json_schema(),
    }
    assert len(schema["properties"]) == 39
    records: tuple[ChunkRecord, ...] = tuple(
        ChunkRecord.model_validate_json(line) for line in first.splitlines()
    )
    locations: dict[int, ChunkRecord] = {
        element.source_lines[0]: record
        for record in records
        if record.source_id == "tgju-rag-007"
        for element in record.source_elements
        if element.role == "body"
    }
    table: ChunkRecord = locations[85]
    assert table.tables[0].table_headers == ("مرحله", "محاسبه", "مبلغ (تومان)")
    assert table.tables[0].table_row_lines == (85, 87, 88, 89, 90, 91)
    assert {locations[line].chunk_id for line in (81, 83, 85, 93)} == {table.chunk_id}
    for line in (109, 140):
        assert any(
            link.required and link.target_chunk_id == table.chunk_id
            for link in locations[line].relations
        )
    invalid: ChunkRecord = records[-1].model_copy(update={"text": ""})
    with raises(ValueError, match="Schema violation"):
        write_jsonl((*records[:-1], invalid), output)
    assert output.read_bytes() == first and not list(tmp_path.glob("*.tmp"))


def test_table_links_to_every_body_fragment_in_both_directions(
    sample: dict[str, DocumentBlocks],
    tmp_path: Path,
) -> None:
    """Keep the split offsets, overlap and evidence pointers in the final records."""
    doc: DocumentBlocks = sample["tgju-rag-007"]
    title, heading, assumptions, table = (doc.blocks[i - 1] for i in (1, 33, 35, 36))
    assumptions = replace(
        assumptions,
        text=" ".join(f"بند {number} {'متن ' * 17}تمام." for number in range(12)),
    )
    doc = replace(doc, blocks=(title, heading, assumptions, table))
    limit: int = _words(
        f"{title.text}\n\n{heading.text}\n\n{table.text}", add_special_tokens=True
    )
    config: RunConfig = load_config().model_copy(
        update={
            "max_tokens": limit,
            "target_tokens": limit,
            "small_chunk_tokens": 1,
            "overlap_tokens": 24,
        }
    )
    analysis = DocumentRelations(
        (
            BlockRelation(
                table.block_id,
                assumptions.block_id,
                RelationKind.TABLE,
                True,
                "Table assumptions.",
            ),
        ),
        (),
    )
    structure: DocumentStructure = analyze_boundaries(doc)
    candidates: tuple[ChunkCandidate, ...] = build_candidates(
        doc, structure, analysis, config, _words
    )
    result: FinalizedDocument = finalize_document(
        doc, structure, analysis, candidates, config, _words
    )
    *parts, table_record = result.records
    assert table_record.tables[0].table_id == table.block_id
    assert len(parts) > 1
    assert "".join(record.text for record in parts) == assumptions.text
    assert any(record.overlap_tokens and record.overlap_chars for record in parts)
    assert {
        link.target_chunk_id
        for link in table_record.relations
        if link.type is RelationKind.TABLE
    } == {record.chunk_id for record in parts}
    for index, record in enumerate(parts):
        (part,) = record.split_parts
        assert part.block_id == assumptions.block_id
        assert (part.part_index, part.part_count) == (index + 1, len(parts))
        assert part.continues_from == (parts[index - 1].chunk_id if index else None)
        assert part.continues_to == (
            parts[index + 1].chunk_id if index + 1 < len(parts) else None
        )
        assert any(
            link.target_chunk_id == table_record.chunk_id and link.required
            for link in record.relations
            if link.type is RelationKind.TABLE
        )
    changed: RunConfig = config.model_copy(
        update={"target_tokens": config.target_tokens - 1}
    )
    updated: FinalizedDocument = finalize_document(
        doc, structure, analysis, candidates, changed, _words
    )
    assert table_record.chunk_id != updated.records[-1].chunk_id
    assert table_record.text_hash == updated.records[-1].text_hash
    write_jsonl(result.records, tmp_path / "split.jsonl")


def test_missing_body_is_rejected_before_export(
    sample: dict[str, DocumentBlocks],
) -> None:
    """Require full source coverage even when the remaining records pass schema."""
    doc: DocumentBlocks = sample["estjt-rag-040"]
    structure: DocumentStructure = analyze_boundaries(doc)
    analysis: DocumentRelations = analyze_relations(doc, structure)
    config: RunConfig = load_config()
    candidates: tuple[ChunkCandidate, ...] = build_candidates(
        doc, structure, analysis, config, _words
    )
    with raises(ValueError, match="Source element is missing"):
        finalize_document(doc, structure, analysis, candidates[:-1], config, _words)


def test_review_preserves_existing_export(
    tmp_path: Path, monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    """Report review decisions by chunk ID and leave the prior JSONL in place."""
    output: Path = tmp_path / "sample.jsonl"
    output.write_bytes(b"previous")
    config = tmp_path / "small.json"
    config.write_text(
        load_config()
        .model_copy(
            update={
                "max_tokens": 12,
                "target_tokens": 10,
                "small_chunk_tokens": 5,
                "overlap_tokens": 4,
            }
        )
        .model_dump_json(),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "src.ingestion.chunk_documents._load_token_counter", lambda _: _words
    )
    monkeypatch.setattr(
        "sys.argv", [argv[0], "--config", str(config), "--export-jsonl", str(output)]
    )
    assert main() == 1
    assert output.read_bytes() == b"previous"
    report = loads(capsys.readouterr().out)
    assert report["needs_review"] > 0 and report["output"] is None
    assert all(note["chunk_id"] and note["reason"] for note in report["notes"])
