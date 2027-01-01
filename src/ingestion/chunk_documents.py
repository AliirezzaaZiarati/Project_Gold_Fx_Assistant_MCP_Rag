#!/usr/bin/env python3
# src/ingestion/chunk_documents.py — Read and analyze the Phase 0 documents.
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from csv import DictReader, Error
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from hashlib import sha256
from json import dumps
from pathlib import Path
from re import fullmatch
from sys import stderr
from typing import Final, Literal, cast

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
from .chunking.export import load_validator, validated_payloads, write_jsonl
from .chunking.finalize import FinalizedDocument, ProcessingNote, finalize_document
from .chunking.recovery import (
    layout_items,
    needs_layout_recovery,
    recover_formula_headings,
    recover_sections,
)
from .chunking.relations import DocumentRelations, RelationKind, analyze_relations
from .clean_sources import (
    INPUT,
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
from .cleaning.prepare import read_source
from .crawlers.common import STATUS_OK_OCR_PENDING, SUCCESS_STATUSES

SAMPLE_JSONL: Final[Path] = ROOT / "data/processed/phase-0/phase0-vector-kb.sample.jsonl"
MANIFEST: Final[Path] = ROOT / "reports/phase-0/crawl/phase-0-crawl-manifest.csv"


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


def _chunk_items(document: DoclingDocument) -> list[TextItem | TableItem]:
    """Use the normal Docling structure unless it lacks a column or section heading."""
    items: list[TextItem | TableItem] = []
    only_table = not document.texts and len(document.tables) == 1
    for item, _ in document.iterate_items():
        location = f"{document.name} {item.self_ref}"
        if not isinstance(item, (TextItem, TableItem)) or item.meta is None:
            raise ValueError(f"{location}: unsupported element or missing metadata")
        if isinstance(item, TableItem) and needs_layout_recovery(
            item, only_table=only_table
        ):
            meta = item.meta.get_custom_part()
            items.extend(layout_items(
                item,
                _source_lines(meta.get("goldfx__lines"), location),
                _block_text(item, meta.get("goldfx__linearized"), location),
                only_table=only_table,
            ))
        else:
            items.append(item)

    if items and items[0].meta.get_custom_part().get("goldfx__section_path") == []:
        body = document.body.meta.get_custom_part() if document.body.meta else {}
        source = body.get("goldfx__source", {})
        recover_sections(items, source.get("source_title") or document.name)
    recover_formula_headings(items)
    return items


def _extract_blocks(
    document: DoclingDocument, digest: str, contract: MetadataContract
) -> tuple[Block, ...]:
    blocks: list[Block] = []
    section_index: int = 0  # The document introduction precedes the first section.
    heading_block_index: int | None = None
    paragraphs_under_heading: int = 0

    for index, item in enumerate(_chunk_items(document), start=1):
        location: str = f"{document.name} {item.self_ref}"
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

        # A layout table may give rise to several distinct spans of one element.
        block_id = f"{document.name}@{digest}:{item.self_ref}"
        if "goldfx__table_offset" in meta:
            block_id += f":{meta['goldfx__table_offset']}"
        blocks.append(
            Block(
                block_id=block_id,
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

    blocks = _extract_blocks(document, digest, contract)
    if not meta.get("goldfx__derived_title") and isinstance(
        blocks[0].element, SectionHeaderItem
    ):
        meta = {**meta, "goldfx__derived_title": blocks[0].text}
    return DocumentBlocks(
        source_id=entry.source_id,
        normalization_version=entry.normalization_version,
        output_sha256=digest,
        document=document,
        blocks=blocks,
        chunk_source=contract.project_document(document.name, digest, source, meta),
    )


def load_documents(
    index_path: Path = OUTPUT / "index.csv",
    register_path: Path = REGISTER,
    *,
    contract: MetadataContract | None = None,
    source_ids: frozenset[str] = SAMPLE,
) -> tuple[DocumentBlocks, ...]:
    """Verify selected cleaned documents, defaulting to the Phase 0 sample."""
    if contract is None:
        contract = load_config().contract
    entries: Index = _read_index(index_path)
    register: Register = _register(register_path)
    documents: list[DocumentBlocks] = []

    for source_id in sorted(source_ids):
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
    documents: tuple[DocumentBlocks, ...], config: RunConfig, output: Path | None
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
    if not review and output is not None:
        write_jsonl(tuple(records), output)
    if not review and output is None:
        for _ in validated_payloads(tuple(records), load_validator()):
            pass
    print(dumps({
        "output": str(output) if not review and output is not None else None,
        "documents": len(documents),
        "source_blocks": sum(len(document.blocks) for document in documents),
        "chunks": len(records),
        "needs_review": review,
        "config_hash": config.config_hash,
        "notes": [asdict(note) for note in notes],
    }, ensure_ascii=False, indent=2))
    return int(review > 0)


def _read_manifest(path: Path) -> tuple[dict[str, dict[str, str]], set[str]]:
    """Keep ambiguous crawl IDs visible so other documents can still be checked."""
    manifest: dict[str, dict[str, str]] = {}
    duplicates: set[str] = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = DictReader(stream)
        if not {"source_id", "status", "md_path", "source_uri", "content_type"}.issubset(
            rows.fieldnames or ()
        ):
            raise ValueError(f"Missing columns in {path}")
        for row in rows:
            source_id = row["source_id"]
            if not source_id:
                raise ValueError(f"Missing source ID in {path} at row {rows.line_num}")
            if source_id in manifest:
                duplicates.add(source_id)
            manifest[source_id] = row
    return manifest, duplicates


def _corpus_entry(
    source_id: str,
    registered: dict[str, str],
    crawl: dict[str, str],
    entries: Index,
) -> Entry:
    """Match the registered and crawled input to the active cleaning revision."""
    if not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", source_id):
        raise ValueError("Invalid source ID")
    if (
        registered.get("permission_status") != "approved"
        or registered.get("purpose") != "rag"
        or registered.get("access_route") != "crawl"
    ):
        raise ValueError("Source register does not approve crawled RAG use")
    if crawl.get("status") not in SUCCESS_STATUSES:
        raise ValueError(f"No successful crawl entry (status={crawl.get('status')})")
    markdown: Path = INPUT / f"{source_id}.md"
    if (
        (ROOT / crawl["md_path"]).resolve() != markdown.resolve()
        or crawl["source_uri"] != registered.get("url")
        or crawl["content_type"] != registered.get("content_type")
    ):
        raise ValueError("Crawl path, source URL or type differs from the register or input")
    entry: Entry | None = entries.get((source_id, NORMALIZATION_VERSION))
    if entry is None or entry.status != "passed":
        raise ValueError(f"No passed cleaning entry for v{NORMALIZATION_VERSION}")
    raw: bytes = markdown.read_bytes()
    if sha256(raw).hexdigest() != entry.source_sha256:
        raise ValueError("Markdown SHA-256 differs from the cleaning index")
    source = read_source(
        source_id, raw.decode("utf-8-sig").replace("\r\n", "\n"), registered
    )
    expected_ocr = "done" if crawl["status"] == STATUS_OK_OCR_PENDING else "not_needed"
    if source.meta["ocr_status"] != expected_ocr:
        raise ValueError(f"Expected ocr_status={expected_ocr} in {markdown.name}")
    return entry


@dataclass(slots=True)
class CorpusDocumentResult:
    """Report one document and retain the evidence needed to investigate it."""

    source_id: str
    stage: str = "input"
    status: Literal["passed", "failed", "needs_review", "excluded"] = "failed"
    source_blocks: int = 0
    chunks: int = 0
    max_tokens: int = 0
    error: str | None = None
    reviews: list[dict[str, object]] = field(default_factory=list)


def _run_corpus(
    config: RunConfig, output: Path | None, exclude_fatal: frozenset[str]
) -> int:
    """Check all expected sources and publish only validated records."""
    register: Register = _register(REGISTER)
    index_path: Path = OUTPUT / "index.csv"
    entries: Index = _read_index(index_path)
    manifest, duplicates = _read_manifest(MANIFEST)
    source_ids: set[str] = {
        source_id for source_id, row in register.items()
        if row.get("purpose") == "rag" and row.get("permission_status") == "approved"
        and row.get("access_route") == "crawl"
    }
    source_ids.update(
        sid for sid, row in manifest.items() if row["status"] in SUCCESS_STATUSES
    )
    source_ids.update(path.stem for path in INPUT.glob("*.md"))
    source_ids.update(
        sid for sid, revision in entries if revision in {"", NORMALIZATION_VERSION}
    )
    source_ids.update(duplicates)
    count: TokenCounter = _load_token_counter(config)
    validator = load_validator()
    contract: MetadataContract = config.contract
    results: list[CorpusDocumentResult] = []
    records: list[ChunkRecord] = []
    for source_id in sorted(source_ids):
        result = CorpusDocumentResult(source_id)
        results.append(result)
        registered = register.get(source_id, {})
        try:
            if source_id in duplicates:
                raise ValueError("Duplicate source ID in the crawl manifest")
            entry = _corpus_entry(
                source_id, registered, manifest.get(source_id, {}), entries
            )
            result.stage = "docling"
            document = _load_document(entry, index_path.parent, registered, contract)
            result.source_blocks = len(document.blocks)
            result.stage = "boundaries"
            structure = analyze_boundaries(document)
            result.stage = "relations"
            analysis = analyze_relations(document, structure)
            result.stage = "candidates"
            candidates = build_candidates(document, structure, analysis, config, count)
            result.stage = "finalize"
            finalized = finalize_document(
                document, structure, analysis, candidates, config, count
            )
            result.chunks = len(finalized.records)
            result.max_tokens = max(
                (record.chunk_size_tokens for record in finalized.records), default=0
            )

            reviews = {
                record.chunk_id: record for record in finalized.records
                if record.validation_status == "needs_review"
            }
            if reviews:
                result.stage = "review"
                result.status = "needs_review"
                for note in finalized.notes:
                    if note.kind != "needs_review":
                        continue
                    record = reviews[note.chunk_id]
                    result.reviews.append({
                        **asdict(note),
                        "tokens": record.chunk_size_tokens,
                        "limit": config.max_tokens,
                        "locations": [
                            {
                                "block_id": element.block_id,
                                "lines": element.source_lines,
                                "page": element.page,
                                "image": element.image,
                            }
                            for element in record.source_elements
                            if element.role in {"body", "heading"}
                        ],
                    })
                continue
            result.stage = "schema"
            for _ in validated_payloads(finalized.records, validator):
                pass
        except (Error, OSError, ValueError) as exc:
            result.error = str(exc)
            continue
        result.stage = "complete"
        result.status = "passed"
        records.extend(finalized.records)

    failed_ids = {result.source_id for result in results if result.status != "passed"}
    if invalid_exclusions := exclude_fatal - failed_ids:
        raise ValueError(
            f"Cannot exclude passed or unknown sources: {sorted(invalid_exclusions)}"
        )
    for result in results:
        if result.source_id in exclude_fatal:
            result.status = "excluded"
    statuses = Counter(result.status for result in results)
    success = bool(records) and not (failed_ids - exclude_fatal)
    if success and output is not None:
        write_jsonl(tuple(records), output, validator=validator)
    print(dumps({
        "output": str(output) if success and output is not None else None,
        "expected": len(source_ids),
        "passed": statuses["passed"],
        "needs_review": statuses["needs_review"],
        "failed": statuses["failed"],
        "excluded": sorted(exclude_fatal),
        "chunks": len(records),
        "config_hash": config.config_hash,
        "documents": [asdict(result) for result in results],
    }, ensure_ascii=False, indent=2))
    return int(not success)


def main() -> int:
    """Inspect Phase 0 chunk inputs, preview candidates, or export final records."""
    parser = ArgumentParser(description="Inspect and export Phase 0 chunks.")
    parser.add_argument("--config", type=Path, metavar="PATH", help="use a config JSON")
    parser.add_argument(
        "--all", action="store_true", dest="all_sources",
        help="check or export the whole crawled RAG corpus",
    )
    parser.add_argument(
        "--exclude-fatal", action="append", default=[], metavar="SOURCE_ID",
        help="exclude a confirmed unprocessable source from a full export (repeatable)",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--check", action="store_true", help="validate without writing JSONL"
    )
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
        help="validate and write JSONL (the sample path is the default)",
    )
    args = parser.parse_args()
    if args.all_sources and not (args.check or args.export_jsonl is not None):
        parser.error("--all requires --check or --export-jsonl PATH")
    if args.exclude_fatal and not (args.all_sources and args.export_jsonl is not None):
        parser.error("--exclude-fatal requires --all --export-jsonl PATH")
    try:
        if (
            args.all_sources and args.export_jsonl is not None
            and args.export_jsonl.resolve() == SAMPLE_JSONL.resolve()
        ):
            parser.error("--all requires an output path distinct from the sample")
        config: RunConfig = load_config(args.show_config, path=args.config)
        contract: MetadataContract = config.contract
        if args.show_config is not None:
            print(config.model_dump_json(indent=2))
            return 0
        if args.all_sources:
            return _run_corpus(config, args.export_jsonl, frozenset(args.exclude_fatal))
        requested = args.inspect_block[0] if args.inspect_block else args.preview_chunks
        documents = load_documents(
            contract=contract, source_ids=frozenset({requested}) if requested else SAMPLE
        )
        if args.inspect_block:
            source_id, index_text = args.inspect_block
            _inspect_block(documents, config, source_id, int(index_text))
            return 0
        if args.preview_chunks is not None:
            _preview_chunks(documents, config, args.preview_chunks)
            return 0
        if args.check or args.export_jsonl is not None:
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
