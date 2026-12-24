#!/usr/bin/env python3
# src/ingestion/chunk_documents.py — Read the validated Phase 0 documents.
from __future__ import annotations

from csv import Error
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from sys import stderr
from typing import cast

from docling_core.types.doc import (
    DocItemLabel,
    DoclingDocument,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)

from .clean_sources import (
    NORMALIZATION_VERSION,
    OUTPUT,
    REGISTER,
    SAMPLE,
    Entry,
    Index,
    Register,
    _read_index,
    _register,
)


@dataclass(slots=True, frozen=True)
class Block:
    """Keep a Docling element with its location in the cleaned document."""

    block_id: str
    block_index: int
    element: TextItem | TableItem
    section_index: int
    heading_block_index: int | None
    paragraph_index: int | None
    section_path: tuple[str, ...]
    source_lines: tuple[int, int]
    text: str


@dataclass(slots=True, frozen=True)
class DocumentBlocks:
    """Keep the ordered blocks and the exact document revision they came from."""

    source_id: str
    normalization_version: str
    output_sha256: str
    document: DoclingDocument
    blocks: tuple[Block, ...]


def _source_lines(value: object, location: str) -> tuple[int, int]:
    if isinstance(value, list) and len(value) == 2:
        start, end = value
        if type(start) is int and type(end) is int and 1 <= start <= end:
            return start, end
    raise ValueError(f"{location}: invalid source line range")


def _block_text(item: TextItem | TableItem, linearized: object, location: str) -> str:
    if isinstance(item, TextItem):
        return item.text
    if isinstance(linearized, str) and linearized.strip():
        return linearized
    raise ValueError(f"{location}: missing linearized table")


def _extract_blocks(document: DoclingDocument, digest: str) -> tuple[Block, ...]:
    blocks: list[Block] = []
    section_index: int = 0  # The document introduction precedes the first section.
    heading_block_index: int | None = None
    paragraphs_under_heading: int = 0

    for index, (item, _) in enumerate(document.iterate_items(), start=1):
        location: str = f"{document.name} {item.self_ref}"
        if not isinstance(item, (TextItem, TableItem)) or item.meta is None:
            raise ValueError(f"{location}: unsupported element or missing metadata")
        meta = item.meta.get_custom_part()
        headings = meta.get("goldfx__section_path")
        if not isinstance(headings, list) or not headings or not all(
            isinstance(heading, str) and heading.strip() for heading in headings
        ):
            raise ValueError(f"{location}: missing or invalid section path")

        paragraph_index: int | None = None
        match item:
            case TitleItem() | SectionHeaderItem():
                heading_block_index = index
                paragraphs_under_heading = 0
                if isinstance(item, SectionHeaderItem) and item.level == 1:
                    section_index += 1
            case TextItem(label=DocItemLabel.TEXT) if (
                meta.get("goldfx__content_kind") != "formula"
            ):
                paragraphs_under_heading += 1
                paragraph_index = paragraphs_under_heading

        blocks.append(
            Block(
                block_id=f"{document.name}@{digest}:{item.self_ref}",
                block_index=index,
                element=item,
                section_index=section_index,
                heading_block_index=heading_block_index,
                paragraph_index=paragraph_index,
                section_path=tuple(cast(list[str], headings)),
                source_lines=_source_lines(meta.get("goldfx__lines"), location),
                text=_block_text(item, meta.get("goldfx__linearized"), location),
            )
        )

    if not blocks or len({block.block_id for block in blocks}) != len(blocks):
        raise ValueError(
            f"{document.name}: empty document or repeated element reference"
        )
    return tuple(blocks)


def _load_document(
    entry: Entry, folder: Path, registered: dict[str, str]
) -> DocumentBlocks:
    relative: str = f"v{entry.normalization_version}/{entry.source_id}.json"
    if entry.output_path != relative:
        raise ValueError(f"{entry.source_id}: unexpected path in the cleaning index")
    data: bytes = (folder / relative).read_bytes()
    digest: str = sha256(data).hexdigest()
    if digest != entry.output_sha256:
        raise ValueError(f"{entry.source_id}: cleaned JSON differs from the index")

    document: DoclingDocument = DoclingDocument.model_validate_json(data)
    meta = document.body.meta.get_custom_part() if document.body.meta else {}
    source = meta.get("goldfx__source")
    if (
        document.name != entry.source_id
        or meta.get("goldfx__normalization_version") != entry.normalization_version
        or not isinstance(source, dict)
        or source.get("source_id") != entry.source_id
        or source.get("permission_status") != "approved"
        or source.get("source_uri") != registered.get("url")
        or source.get("source_type") != registered.get("content_type")
    ):
        raise ValueError(
            f"{entry.source_id}: JSON metadata differs from the index or register"
        )

    return DocumentBlocks(
        source_id=entry.source_id,
        normalization_version=entry.normalization_version,
        output_sha256=digest,
        document=document,
        blocks=_extract_blocks(document, digest),
    )


def load_documents(
    index_path: Path = OUTPUT / "index.csv", register_path: Path = REGISTER
) -> tuple[DocumentBlocks, ...]:
    """Read the Phase 0 sample in source order and verify each cleaned document."""
    entries: Index = _read_index(index_path)
    register: Register = _register(register_path)
    documents: list[DocumentBlocks] = []

    for source_id in sorted(SAMPLE):
        entry: Entry | None = entries.get((source_id, NORMALIZATION_VERSION))
        if entry is None or entry.status != "passed":
            raise ValueError(
                f"{source_id}: no passed entry for v{NORMALIZATION_VERSION}"
            )
        registered: dict[str, str] = register.get(source_id, {})
        if registered.get("permission_status") != "approved" or (
            registered.get("purpose") != "rag"
        ):
            raise ValueError(f"{source_id}: the register does not approve RAG use")
        documents.append(_load_document(entry, index_path.parent, registered))
    return tuple(documents)


def main() -> int:
    """Read the cleaned sample and print the number of blocks per document."""
    try:
        documents: tuple[DocumentBlocks, ...] = load_documents()
    except (Error, OSError, ValueError) as exc:
        print(f"Chunk input error: {exc}", file=stderr)
        return 1
    for document in documents:
        print(f"{document.source_id}: {len(document.blocks)} blocks")
    total_blocks: int = sum(len(document.blocks) for document in documents)
    print(f"Total: {len(documents)} documents, {total_blocks} blocks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
