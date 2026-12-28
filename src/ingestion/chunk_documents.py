#!/usr/bin/env python3
# src/ingestion/chunk_documents.py — Read and analyze the Phase 0 documents.
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from csv import Error
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from hashlib import sha256
from json import dumps
from pathlib import Path
from sys import stderr
from typing import Final, cast

from docling_core.types.doc import (
    DocItemLabel,
    DoclingDocument,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)
from pydantic import BaseModel
from transformers import AutoTokenizer, PreTrainedTokenizerBase

from .chunking.boundaries import DocumentStructure, GroupKind, analyze_boundaries
from .chunking.candidates import ChunkCandidate, TokenCounter, build_candidates
from .chunking.config import RunConfig, load_config
from .chunking.contract import ElementRole, MetadataContract
from .chunking.contract_v1 import ChunkRecord
from .chunking.export import write_jsonl
from .chunking.finalize import FinalizedDocument, ProcessingNote, finalize_document
from .chunking.relations import DocumentRelations, RelationKind, analyze_relations
from .clean_sources import (
    NORMALIZATION_VERSION,
    OUTPUT,
    REGISTER,
    ROOT,
    SAMPLE,
    Entry,
    Index,
    Register,
    _read_index,
    _register,
)

SAMPLE_JSONL: Final[Path] = ROOT / "data/processed/phase-0/phase0-vector-kb.sample.jsonl"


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
    _contract: MetadataContract = field(repr=False, compare=False)

    def as_source_element(
        self,
        *,
        role: ElementRole | None = None,
        start_char: int = 0,
        end_char: int | None = None,
    ) -> BaseModel:
        """Project a whole block or an exact span into source_elements."""
        end: int = len(self.text) if end_char is None else end_char
        if not 0 <= start_char < end <= len(self.text):
            raise ValueError(f"{self.block_id}: invalid span [{start_char}, {end})")
        if role is None:
            is_heading: bool = isinstance(self.element, (TitleItem, SectionHeaderItem))
            role = "heading" if is_heading else "body"
        return self._contract.project_element(
            self, role=role, start_char=start_char, end_char=end
        )


@dataclass(slots=True, frozen=True)
class DocumentBlocks:
    """Keep the ordered blocks and the exact document revision they came from."""

    source_id: str
    normalization_version: str
    output_sha256: str
    document: DoclingDocument
    blocks: tuple[Block, ...]
    chunk_source: BaseModel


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


def _extract_blocks(
    document: DoclingDocument, digest: str, contract: MetadataContract
) -> tuple[Block, ...]:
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
                _contract=contract,
            )
        )

    if not blocks or len({block.block_id for block in blocks}) != len(blocks):
        raise ValueError(
            f"{document.name}: empty document or repeated element reference"
        )
    return tuple(blocks)


def _load_document(
    entry: Entry, folder: Path, registered: dict[str, str], contract: MetadataContract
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
        blocks=_extract_blocks(document, digest, contract),
        chunk_source=contract.project_document(document.name, digest, source, meta),
    )


def load_documents(
    index_path: Path = OUTPUT / "index.csv",
    register_path: Path = REGISTER,
    *,
    contract: MetadataContract | None = None,
) -> tuple[DocumentBlocks, ...]:
    """Read the Phase 0 sample in source order and verify each cleaned document."""
    if contract is None:
        contract = load_config().contract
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
        documents.append(_load_document(entry, index_path.parent, registered, contract))
    return tuple(documents)


def _inspect_block(
    documents: tuple[DocumentBlocks, ...],
    config: RunConfig,
    source_id: str,
    index: int,
) -> None:
    document: DocumentBlocks | None = next(
        (doc for doc in documents if doc.source_id == source_id), None
    )
    if document is None or not 1 <= index <= len(document.blocks):
        raise ValueError(f"Unknown block: {source_id} {index}")
    block: Block = document.blocks[index - 1]
    analysis: DocumentRelations = analyze_relations(
        document, analyze_boundaries(document)
    )
    # Keep processing decisions in the preview, separate from chunk metadata.
    preview: dict[str, object] = {
        **document.chunk_source.model_dump(mode="json"),
        "chunker_name": config.chunker_name,
        "chunker_version": config.chunker_version,
        "config_hash": config.config_hash,
        "block_text": block.text,
        "source_elements": [block.as_source_element().model_dump(mode="json")],
        "block_analysis": {
            "relations": [
                asdict(link) for link in analysis.relations
                if block.block_id in (link.source_block_id, link.target_block_id)
            ],
            "review_items": [
                asdict(item) for item in analysis.review_items
                if block.block_id in (item.source_block_id, item.candidate_block_id)
            ],
        },
    }
    print(dumps(preview, ensure_ascii=False, indent=2))


def _print_relation_summary(analyses: tuple[DocumentRelations, ...]) -> None:
    counts: Counter[RelationKind] = Counter(
        link.type for analysis in analyses for link in analysis.relations
    )
    required: int = sum(
        link.required for analysis in analyses for link in analysis.relations
    )
    review: int = sum(len(analysis.review_items) for analysis in analyses)
    print(f"Block relations: {counts.total()} total, {required} required")
    print("Relation types: " + ", ".join(
        f"{kind}={counts[kind]}" for kind in RelationKind if kind in counts
    ))
    print(f"Relation review items: {review}")


def _load_token_counter(config: RunConfig) -> TokenCounter:
    # A preview must use the pinned tokenizer revision even when offline.
    tokenizer: PreTrainedTokenizerBase = AutoTokenizer.from_pretrained(
        config.tokenizer_name,
        revision=config.tokenizer_revision,
        local_files_only=True,
        trust_remote_code=False,
    )
    if config.max_tokens > tokenizer.model_max_length:
        raise ValueError(
            f"max_tokens exceeds the {tokenizer.model_max_length}-token model limit"
        )

    @lru_cache(maxsize=1024)
    def count(text: str, *, add_special_tokens: bool) -> int:
        """Count the full sequence with the selected special-token policy."""
        return len(tokenizer.encode(
            text, add_special_tokens=add_special_tokens, truncation=False, verbose=False
        ))

    return count


def _candidate_preview(candidate: ChunkCandidate) -> dict[str, object]:
    return {
        "text": candidate.text,
        "embedding_text": candidate.embedding_text,
        "token_count": candidate.token_count,
        "status": "needs_review" if candidate.review_reasons else "ready",
        "source_elements": [
            element.model_dump(mode="json") for element in candidate.source_elements
        ],
        "continuation": (
            asdict(candidate.continuation) if candidate.continuation else None
        ),
        "review_reasons": candidate.review_reasons,
    }


def _analyze_candidates(
    document: DocumentBlocks, config: RunConfig, count: TokenCounter
) -> tuple[DocumentStructure, DocumentRelations, tuple[ChunkCandidate, ...]]:
    structure: DocumentStructure = analyze_boundaries(document)
    analysis: DocumentRelations = analyze_relations(document, structure)
    candidates: tuple[ChunkCandidate, ...] = build_candidates(
        document, structure, analysis, config, count
    )
    return structure, analysis, candidates


def _preview_chunks(
    documents: tuple[DocumentBlocks, ...], config: RunConfig, source_id: str
) -> None:
    selected: tuple[DocumentBlocks, ...] = tuple(
        doc for doc in documents if not source_id or doc.source_id == source_id
    )
    if not selected:
        raise ValueError(f"Unknown source: {source_id}")
    count: TokenCounter = _load_token_counter(config)
    previews: list[dict[str, object]] = []
    for document in selected:
        _, analysis, candidates = _analyze_candidates(document, config, count)
        # Keep block-level links available until candidate spans get final chunk IDs.
        previews.append({
            **document.chunk_source.model_dump(mode="json"),
            "candidates": [_candidate_preview(candidate) for candidate in candidates],
            "block_relations": [asdict(link) for link in analysis.relations],
            "relation_review_items": [asdict(item) for item in analysis.review_items],
        })
    print(dumps({
        "chunker_name": config.chunker_name,
        "chunker_version": config.chunker_version,
        "contract_version": config.contract_version,
        "config_hash": config.config_hash,
        "documents": previews,
    }, ensure_ascii=False, indent=2))


def _export_chunks(
    documents: tuple[DocumentBlocks, ...], config: RunConfig, output: Path
) -> int:
    count: TokenCounter = _load_token_counter(config)
    records: list[ChunkRecord] = []
    notes: list[ProcessingNote] = []
    for document in documents:
        structure, analysis, candidates = _analyze_candidates(document, config, count)
        finalized: FinalizedDocument = finalize_document(
            document, structure, analysis, candidates, config, count
        )
        records.extend(finalized.records)
        notes.extend(finalized.notes)
    review: int = sum(record.validation_status == "needs_review" for record in records)
    if not review:
        write_jsonl(tuple(records), output)
    print(dumps({
        "output": str(output) if not review else None,
        "documents": len(documents),
        "source_blocks": sum(len(document.blocks) for document in documents),
        "chunks": len(records),
        "needs_review": review,
        "config_hash": config.config_hash,
        "notes": [asdict(note) for note in notes],
    }, ensure_ascii=False, indent=2))
    return int(review > 0)


def main() -> int:
    """Inspect Phase 0 chunk inputs, preview candidates, or export final records."""
    parser = ArgumentParser(description="Inspect and export Phase 0 chunks.")
    parser.add_argument("--config", type=Path, metavar="PATH", help="use a config JSON")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--show-config", metavar="HASH", help="show the run settings for a config_hash"
    )
    modes.add_argument(
        "--inspect-block", nargs=2, metavar=("SOURCE_ID", "INDEX"),
        help="print metadata and dependency evidence for a block (index starts at 1)",
    )
    modes.add_argument(
        "--preview-chunks", nargs="?", const="", metavar="SOURCE_ID",
        help="print candidate text, token counts, provenance and links as JSON",
    )
    modes.add_argument(
        "--export-jsonl", nargs="?", const=SAMPLE_JSONL, type=Path, metavar="PATH",
        help="validate and write the Phase 0 sample JSONL",
    )
    args = parser.parse_args()
    try:
        config: RunConfig = load_config(args.show_config, path=args.config)
        contract: MetadataContract = config.contract
        if args.show_config is not None:
            print(config.model_dump_json(indent=2))
            return 0
        documents: tuple[DocumentBlocks, ...] = load_documents(contract=contract)
        if args.inspect_block:
            source_id, index_text = args.inspect_block
            _inspect_block(documents, config, source_id, int(index_text))
            return 0
        if args.preview_chunks is not None:
            _preview_chunks(documents, config, args.preview_chunks)
            return 0
        if args.export_jsonl is not None:
            return _export_chunks(documents, config, args.export_jsonl)
        structures: tuple[DocumentStructure, ...] = tuple(
            analyze_boundaries(document) for document in documents
        )
        analyses: tuple[DocumentRelations, ...] = tuple(
            analyze_relations(document, structure)
            for document, structure in zip(documents, structures, strict=True)
        )
        elements: list[dict[str, object]] = [
            block.as_source_element().model_dump()
            for document in documents
            for block in document.blocks
        ]
    except (Error, OSError, ValueError) as exc:
        print(f"Chunk input error: {exc}", file=stderr)
        return 1

    for document in documents:
        print(f"{document.source_id}: {len(document.blocks)} blocks")
    total_blocks: int = sum(len(document.blocks) for document in documents)
    print(f"Total: {len(documents)} documents, {total_blocks} blocks")
    tagged: int = sum(bool(e.get("context_tags")) for e in elements)
    incomplete: int = sum(e.get("incomplete") is True for e in elements)
    print(f"Source elements: {tagged} with context, {incomplete} marked incomplete")
    print(f"Contract version: {config.contract_version}")
    print(f"config_hash: {config.config_hash}")

    total_boundaries: int = sum(len(structure.boundaries) for structure in structures)
    hard: int = sum(
        boundary.is_hard
        for structure in structures
        for boundary in structure.boundaries
    )
    print(f"Boundaries: {hard} hard, {total_boundaries - hard} conditional")
    groups: Counter[GroupKind] = Counter(
        group.kind for structure in structures for group in structure.groups
    )
    print(
        f"Groups: {groups[GroupKind.LIST]} lists, {groups[GroupKind.TABLE]} tables, "
        f"{groups[GroupKind.FAQ_QUESTION]} FAQ questions"
    )
    _print_relation_summary(analyses)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
