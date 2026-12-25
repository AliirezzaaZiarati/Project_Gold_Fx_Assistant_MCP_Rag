#!/usr/bin/env python3
# tests/chunking/test_metadata.py — Check chunk metadata on the real corpus.
from __future__ import annotations

from io import StringIO
from pathlib import Path
from sys import argv

from pytest import MonkeyPatch, fixture, raises

from src.ingestion.chunk_documents import DocumentBlocks, load_documents, main
from src.ingestion.chunking.boundaries import analyze_boundaries
from src.ingestion.chunking.config import RunConfig, load_config
from src.ingestion.chunking.contract_v1 import (
    ChunkSourceFields,
    ContractV1,
    SourceElement,
)


@fixture(scope="module")
def documents() -> dict[str, DocumentBlocks]:
    return {doc.source_id: doc for doc in load_documents()}


def test_document_projection(documents: dict[str, DocumentBlocks]) -> None:
    doc = documents["estjt-rag-005"]
    source = doc.chunk_source
    assert isinstance(source, ChunkSourceFields)
    assert set(source.model_dump()) == {
        "document_id", "document_version", "source_id", "source_uri", "source_title",
        "source_type", "publisher", "attribution", "language", "permission_status",
        "retrieved_at", "published_at", "content_hash", "ocr_status", "ocr_reviewed",
    }
    assert doc.document.body.meta is not None
    original = doc.document.body.meta.get_custom_part()
    assert source.source_uri == original["goldfx__source"]["source_uri"]
    assert source.source_title == original["goldfx__derived_title"]
    assert source.document_version == doc.output_sha256
    assert source.published_at is None
    attributed_source = documents["estjt-rag-040"].chunk_source.model_dump()
    assert attributed_source["attribution"] == "ایسنا"


def test_element_spans(documents: dict[str, DocumentBlocks]) -> None:
    block = documents["estjt-rag-040"].blocks[6]
    whole = block.as_source_element()
    assert isinstance(whole, SourceElement)
    assert set(whole.model_dump()) == {
        "block_id", "block_index", "element_ref", "label", "section_path",
        "paragraph_index", "list_marker", "source_lines", "page", "image",
        "start_char", "end_char", "role", "content_kind", "context_tags", "incomplete",
    }
    assert whole.context_tags == ("historical_quote",)
    assert whole.role == "body"
    assert (whole.start_char, whole.end_char) == (0, len(block.text))
    offset = block.text.index("امروز")
    span = block.as_source_element(
        start_char=offset, end_char=offset + 5, role="overlap"
    )
    assert isinstance(span, SourceElement)
    assert block.text[span.start_char:span.end_char] == "امروز"
    assert (span.block_id, span.role) == (whole.block_id, "overlap")
    with raises(ValueError, match="invalid span"):
        block.as_source_element(end_char=len(block.text) + 1)


def test_clean_metadata_and_boundary_anchors(
    documents: dict[str, DocumentBlocks],
) -> None:
    for doc in documents.values():
        for block in doc.blocks:
            assert block.element.meta is not None
            raw = block.element.meta.get_custom_part()
            element = block.as_source_element().model_dump(mode="json")
            assert element["context_tags"] == raw.get("goldfx__context", [])
            assert element["incomplete"] == raw.get("goldfx__incomplete", False)
            assert element["section_path"] == raw["goldfx__section_path"]
            assert element["page"] == raw.get("goldfx__page")
            assert element["image"] == raw.get("goldfx__image")
            expected_kind = raw.get("goldfx__content_kind", block.element.label.value)
            assert element["content_kind"] == expected_kind
        for boundary in analyze_boundaries(doc).boundaries:
            after_boundary = doc.blocks[boundary.before_block_index - 1]
            assert boundary.before_block_id == after_boundary.block_id


def test_resolve_versioned_settings() -> None:
    config = load_config()
    assert load_config(config.config_hash) == config
    assert config.contract_version == "1.0.0"
    assert isinstance(config.contract, ContractV1)
    assert config.tokenizer_name == "PartAI/TookaBERT-Base"
    assert config.tokenizer_revision == "fa5ca89df5670700d9325b8872ac65c17cb24582"
    assert (config.max_tokens, config.overlap_tokens) == (448, 40)
    changed_config = config.model_copy(update={"overlap_tokens": 0})
    assert changed_config.config_hash != config.config_hash
    with raises(ValueError, match="Unknown chunking config_hash"):
        load_config("unknown")


def test_cli_selects_metadata_contract_from_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    config: RunConfig = load_config()
    unsupported: RunConfig = config.model_copy(update={"contract_version": "99.0.0"})
    assert unsupported.config_hash != config.config_hash
    path: Path = tmp_path / "test-config.json"
    path.write_text(unsupported.model_dump_json(), encoding="utf-8")
    errors: StringIO = StringIO()
    monkeypatch.setattr("src.ingestion.chunk_documents.stderr", errors)
    monkeypatch.setattr("sys.argv", [argv[0], "--config", str(path)])
    assert main() == 1
    assert "Unsupported contract_version: 99.0.0" in errors.getvalue()
