#!/usr/bin/env python3
# src/ingestion/chunking/contract_v1.py — Metadata contract 1.0.0.
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from docling_core.types.doc import ListItem, TableItem, TextItem
from pydantic import BaseModel, ConfigDict, PositiveInt

from .contract import ElementRole

if TYPE_CHECKING:
    from ..chunk_documents import Block


class ChunkSourceFields(BaseModel):
    """Define the document fields inherited by a chunk."""

    __slots__ = ()
    model_config = ConfigDict(extra="forbid", frozen=True)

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
    model_config = ConfigDict(extra="forbid", frozen=True)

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
            "start_char": start_char,
            "end_char": end_char,
            "role": role,
            "content_kind": metadata.get("goldfx__content_kind", label),
            "context_tags": metadata.get("goldfx__context", ()),
            "incomplete": metadata.get("goldfx__incomplete", False),
        })
