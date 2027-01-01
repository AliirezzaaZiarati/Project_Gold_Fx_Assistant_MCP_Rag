#!/usr/bin/env python3
# src/ingestion/chunking/contract_v1.py — Metadata contract 1.0.0.
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal, TypeAlias

from docling_core.types.doc import ListItem, TableItem, TextItem
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

from .contract import ElementRole
from .relations import RelationKind

if TYPE_CHECKING:
    from ..chunk_documents import Block

NonEmptyText: TypeAlias = Annotated[str, Field(min_length=1)]
SHA256Hex: TypeAlias = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ChunkSourceFields(BaseModel):
    """Define the document fields inherited by a chunk."""

    __slots__ = ()
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    document_id: str
    document_version: str
    source_id: str
    source_uri: str
    source_title: str | None
    source_type: str
    publisher: str | None
    attribution: str | None
    language: str | None
    permission_status: str
    retrieved_at: str | None
    published_at: str | None
    content_hash: str
    ocr_status: str | None
    ocr_reviewed: bool | None


class SourceElement(BaseModel):
    """Define one half-open span of a cleaned element used by a chunk."""

    __slots__ = ()
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    block_id: str
    block_index: int
    element_ref: str
    label: str
    section_path: tuple[str, ...]
    paragraph_index: int | None
    list_marker: str | None
    source_lines: tuple[int, int]
    page: PositiveInt | None
    image: str | None
    start_char: int
    end_char: int
    role: ElementRole
    content_kind: str
    context_tags: tuple[str, ...]
    incomplete: bool


class SplitPart(BaseModel):
    """Locate one body fragment and its neighbors in the same source block."""

    __slots__ = ()
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    block_id: str
    part_index: PositiveInt
    part_count: Annotated[int, Field(ge=2)]
    continues_from: str | None
    continues_to: str | None


class ChunkRelation(BaseModel):
    """Point to evidence in another chunk of the same document version."""

    __slots__ = ()
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    type: RelationKind
    target_chunk_id: str
    required: bool
    reason: NonEmptyText


class TableReference(BaseModel):
    """Trace a complete table back to its original header cells and row lines."""

    __slots__ = ()
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    table_id: str
    element_ref: str
    table_headers: tuple[str, ...]
    table_row_lines: tuple[PositiveInt, ...]


class ChunkRecord(ChunkSourceFields):
    """Define the complete version 1 record written to the sample JSONL."""

    __slots__ = ()

    chunk_id: str
    chunk_index: PositiveInt
    retrieved_at: (
        Annotated[str, Field(json_schema_extra={"format": "date-time"})] | None
    )
    section_id: str
    section_path: Annotated[tuple[str, ...], Field(min_length=1)]
    subsection_ids: tuple[str, ...]
    text: NonEmptyText
    embedding_text: NonEmptyText
    source_elements: Annotated[tuple[SourceElement, ...], Field(min_length=1)]
    previous_chunk_id: str | None
    next_chunk_id: str | None
    split_parts: tuple[SplitPart, ...]
    dependency_group_ids: tuple[str, ...]
    relations: tuple[ChunkRelation, ...]
    content_kinds: Annotated[tuple[str, ...], Field(min_length=1)]
    tables: tuple[TableReference, ...]
    chunk_size_tokens: PositiveInt
    chunk_size_chars: PositiveInt
    overlap_tokens: NonNegativeInt
    overlap_chars: NonNegativeInt
    validation_status: Literal["passed", "needs_review"]
    chunker_name: str
    chunker_version: str
    config_hash: SHA256Hex
    text_hash: SHA256Hex


class ContractV1:
    """Select and validate the documented v1 metadata fields."""

    __slots__ = ()

    def project_document(
        self,
        document_id: str,
        document_version: str,
        source: Mapping[str, object],
        metadata: Mapping[str, object],
    ) -> ChunkSourceFields:
        """Keep only document metadata required by the v1 chunk schema."""
        return ChunkSourceFields.model_validate({
            "document_id": document_id,
            "document_version": document_version,
            "source_id": source.get("source_id"),
            "source_uri": source.get("source_uri"),
            "source_title": source.get("source_title") or metadata.get(
                "goldfx__derived_title"
            ),
            "source_type": source.get("source_type"),
            "publisher": source.get("publisher"),
            "attribution": metadata.get("goldfx__attribution"),
            "language": source.get("language"),
            "permission_status": source.get("permission_status"),
            "retrieved_at": source.get("retrieved_at"),
            "published_at": source.get("published_at"),
            "content_hash": source.get("content_hash"),
            "ocr_status": source.get("ocr_status"),
            "ocr_reviewed": metadata.get("goldfx__ocr_reviewed"),
        })

    def project_element(
        self, block: Block, *, role: ElementRole, start_char: int, end_char: int
    ) -> SourceElement:
        """Keep segment provenance and context in its v1 source element."""
        item: TextItem | TableItem = block.element
        metadata: Mapping[str, object] = (
            item.meta.get_custom_part() if item.meta else {}
        )
        # Project a recovered list or heading back into the stored table text.
        offset = metadata.get("goldfx__table_offset", 0)
        if type(offset) is not int or offset < 0:
            raise ValueError(f"Invalid table offset for {block.block_id}")
        label: str = item.label.value
        marker: str | None = (
            (item.marker or None) if isinstance(item, ListItem) else None
        )
        return SourceElement.model_validate({
            "block_id": block.block_id,
            "block_index": block.block_index,
            "element_ref": item.self_ref,
            "label": label,
            "section_path": block.section_path,
            "paragraph_index": block.paragraph_index,
            "list_marker": marker,
            "source_lines": block.source_lines,
            "page": metadata.get("goldfx__page"),
            "image": metadata.get("goldfx__image"),
            "start_char": offset + start_char,
            "end_char": offset + end_char,
            "role": role,
            "content_kind": metadata.get("goldfx__content_kind", label),
            "context_tags": metadata.get("goldfx__context", ()),
            "incomplete": metadata.get("goldfx__incomplete", False),
        })
