#!/usr/bin/env python3
# src/ingestion/cleaning/pipeline.py — Build traceable, chunk-ready Docling documents.
from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import version
from re import fullmatch, match, search, sub
from typing import Final

from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.document_converter import DocumentConverter
from docling_core.transforms.chunker.hierarchical_chunker import (
    ChunkingDocSerializer,
    TripletTableSerializer,
)
from docling_core.types.doc import (
    BaseMeta,
    DoclingDocument,
    FloatingMeta,
    ListItem,
    NodeItem,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)

from .normalize import check_evidence, normalize_text, protected_values
from .prepare import Block, Review, Source, deduplicate, prepare

Progress = Callable[[str], None]
NAMESPACE: Final = "goldfx"


def _metadata(node: NodeItem) -> BaseMeta:
    if node.meta is None:
        node.meta = FloatingMeta() if isinstance(node, TableItem) else BaseMeta()
    return node.meta


def _context(source: Source, section: list[str], text: str) -> list[str]:
    """Distinguish examples and dated statements from knowledge about prices."""
    scope: str = " ".join([*section, text])
    tags: list[str] = []
    if source.name == "tgju-rag-004" and search(r"\d+.*(?:دلار|تومان)", text):
        tags.append("historical_example")
    if "امروز" in text and "قیمت" in text and search(r"\d.*(?:تومان|ریال)", text):
        tags.append("historical_quote")
    if "فرضی" in text or "مثال عددی" in scope or "همان دستبند" in text:
        tags.append("hypothetical_example")
    if source.name == "tgju-rag-007" and "اجرت؛" in scope:
        tags.append("hypothetical_example")
    if "۱۴۰۵" in text or (source.name == "tgju-rag-007" and "مالیات" in scope):
        tags.append("year_specific")
    return list(dict.fromkeys(tags))


def _annotate(
    item: NodeItem, block: Block, section: list[str], source: Source, text: str
) -> None:
    meta: BaseMeta = _metadata(item)
    meta.set_custom_field(NAMESPACE, "lines", [block.start, block.end])
    meta.set_custom_field(NAMESPACE, "section_path", section.copy())
    if block.image:
        meta.set_custom_field(NAMESPACE, "image", block.image)
        page: int = list(source.images.values()).index(block.image) + 1
        meta.set_custom_field(NAMESPACE, "page", page)
    if block.duplicates:
        meta.set_custom_field(NAMESPACE, "duplicate_lines", block.duplicates)
    if block.similar_to is not None:
        meta.set_custom_field(NAMESPACE, "similar_to_line", block.similar_to)
    if tags := _context(source, section, text):
        meta.set_custom_field(NAMESPACE, "context", tags)
    if source.name == "estjt-rag-002" and text.endswith("به مبلغ"):
        meta.set_custom_field(NAMESPACE, "incomplete", True)


def _clean_cell(raw: str, extracted: str) -> str:
    if not raw and not extracted:
        return ""
    clean: str = normalize_text(extracted)
    if normalize_text(raw) != clean:
        raise ValueError("Docling altered the source text")
    check_evidence(raw, clean)
    return clean


def _clean_table(doc: DoclingDocument, item: TableItem, block: Block) -> str:
    # Validate cells against the original rows before serializing by column.
    rows: list[str] = block.text.splitlines()
    if len(rows) < 3 or not fullmatch(r"\|(?:\s*:?-+:?\s*\|)+", rows[1]):
        raise ValueError(f"Unrecognized table at line {block.start}")
    data_rows: list[str] = [rows[0], *rows[2:]]
    grid = item.data.grid
    for line, cells in zip(data_rows, grid, strict=True):
        values: list[str] = [s.strip() for s in line.strip()[1:-1].split("|")]
        for raw, cell in zip(values, cells, strict=True):
            cell.text = _clean_cell(raw, cell.text)
    result: str = (
        TripletTableSerializer()
        .serialize(item=item, doc=doc, doc_serializer=ChunkingDocSerializer(doc=doc))
        .text
    )
    # Triplets use the first column as the row key. Keep its header too.
    if len(grid[0]) > 1 and grid[0][0].text:
        result = f"{grid[0][0].text}: {result}"
    if not result or any(c.text not in result for row in grid for c in row):
        raise ValueError(f"Incomplete table serialization at line {block.start}")
    meta: BaseMeta = _metadata(item)
    meta.set_custom_field(NAMESPACE, "linearized", result)
    meta.set_custom_field(
        NAMESPACE, "row_lines", [block.start, *range(block.start + 2, block.end + 1)]
    )
    return result


def _clean_text(item: TextItem, block: Block, section: list[str]) -> str:
    expected: str = block.content
    content: str = _clean_cell(expected, item.text)
    # Store only clean evidence in the exported document. Original wording
    # remains accessible via the file hash, page marker and line range.
    item.orig = item.text = content
    match item:
        case TitleItem():
            section[:] = [content]
        case SectionHeaderItem():
            section[item.level :] = [content]
        case ListItem():
            if marker := match(r"^\d+\.", block.text):
                item.marker = marker[0]
                item.enumerated = True
    if "=" in content:
        _metadata(item).set_custom_field(NAMESPACE, "content_kind", "formula")
    return content


def _validate_kind(block: Block, item: NodeItem) -> None:
    correct: bool
    match block.text:
        case text if text.startswith("|"):
            correct = isinstance(item, TableItem)
        case text if text.startswith("# "):
            correct = isinstance(item, TitleItem)
        case text if match(r"^#{2,6} ", text):
            correct = isinstance(item, SectionHeaderItem)
        case text if match(r"^(?:[-*+]|\d+\.) ", text):
            correct = isinstance(item, ListItem)
        case _:
            correct = isinstance(item, TextItem)
    if not correct:
        raise ValueError(f"Unexpected Markdown structure at line {block.start}")


def _clean_items(doc: DoclingDocument, source: Source, blocks: list[Block]) -> None:
    # Do not silently misalign locations when a parser merges/splits a block.
    items: list[NodeItem] = [item for item, _ in doc.iterate_items()]
    if len(items) != len(blocks):
        raise ValueError(f"Parser returned {len(items)} items for {len(blocks)} blocks")
    section: list[str] = []
    for block, item in zip(blocks, items, strict=True):
        _validate_kind(block, item)
        try:
            match item:
                case TableItem():
                    value: str = _clean_table(doc, item, block)
                case TextItem():
                    value = _clean_text(item, block, section)
                case _:
                    raise ValueError(f"Unsupported {type(item).__name__}")
        except ValueError as exc:
            raise ValueError(f"Line {block.start}: {exc}") from exc
        _annotate(item, block, section, source, value)


def _attach_source(
    doc: DoclingDocument, source: Source, revision: str, reviewed: bool
) -> None:
    meta: BaseMeta = _metadata(doc.body)
    meta.set_custom_field(NAMESPACE, "source", source.meta)
    meta.set_custom_field(NAMESPACE, "normalization_version", revision)
    meta.set_custom_field(NAMESPACE, "docling_version", version("docling"))
    meta.set_custom_field(NAMESPACE, "ocr_reviewed", reviewed)
    if source.attribution:
        meta.set_custom_field(NAMESPACE, "attribution", source.attribution)
    if not source.meta.get("source_title") and doc.texts:
        meta.set_custom_field(NAMESPACE, "derived_title", doc.texts[0].text)


def _markdown_block(block: Block) -> str:
    """Keep autolinks and bare list markers within the original text block."""
    # These escapes are for Docling. The unescaped block remains the evidence.
    text: str = sub(r"\bwww\.(?=[\w-])", r"www\\.", block.text)
    return sub(r"^([0-9]{1,9})([.)])$", r"\1\\\2", text)


def clean_document(
    source: Source,
    review: Review | None,
    converter: DocumentConverter,
    revision: str,
    passed: Progress,
) -> str:
    """Return one validated, reloadable Docling JSON document."""
    prepared: list[Block] = prepare(source, review)
    if review:
        passed("OCR review matched the exact scan revision and page order")
    passed(f"Page boundaries ({len(source.images)}) and Markdown repairs")
    passed("Protected values before and after repair")
    blocks: list[Block] = deduplicate(prepared)
    passed(f"Deduplication ({len(prepared) - len(blocks)} repeated paragraphs)")
    markdown: str = "\n\n".join(_markdown_block(block) for block in blocks)
    result = converter.convert_string(
        markdown, format=InputFormat.MD, name=f"{source.name}.md"
    )
    if result.status != ConversionStatus.SUCCESS:
        raise ValueError(f"Docling conversion: {result.status}")
    doc: DoclingDocument = result.document
    passed(f"Docling ({len(doc.texts)} text items, {len(doc.tables)} tables)")
    _clean_items(doc, source, blocks)
    passed("Block alignment, headings, lists and table cells")
    passed("Persian text, spelling, spacing and idempotence")
    passed("Numbers, operators, units, qualifiers and context")
    _attach_source(doc, source, revision, review is not None)
    data: str = doc.model_dump_json(indent=2, exclude_none=True) + "\n"
    restored: DoclingDocument = DoclingDocument.model_validate_json(data)
    if not restored.validate_tree(restored.body):
        raise ValueError("Empty or invalid Docling tree")
    if not restored.texts:
        # A document can consist entirely of a table. Require actual body
        # evidence, already checked cell by cell against the Markdown above.
        if not any(
            cell.text.strip()
            for table in restored.tables
            for cell in table.data.table_cells
            if not cell.column_header
        ):
            raise ValueError("Empty or invalid Docling tree")
        passed("Table-only document with verified body cells")
    for (item, _), block in zip(restored.iterate_items(), blocks, strict=True):
        if not item.meta or item.meta.get_custom_part().get("goldfx__lines") != [
            block.start,
            block.end,
        ]:
            raise ValueError("Lost source references during serialization")
        if (
            isinstance(item, ListItem)
            and item.enumerated
            and protected_values(item.marker) != protected_values(block.text)[:1]
        ):
            raise ValueError(f"Item numbering changed at line {block.start}")
    passed("Source mapping, JSON reload and document tree validation")
    return data
