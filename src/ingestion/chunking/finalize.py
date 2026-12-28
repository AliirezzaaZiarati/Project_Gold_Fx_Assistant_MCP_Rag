#!/usr/bin/env python3
# src/ingestion/chunking/finalize.py — Finalize candidate identity and evidence links.
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, TypeAlias

from docling_core.types.doc import SectionHeaderItem, TableItem, TitleItem

from .boundaries import DocumentStructure
from .candidates import ChunkCandidate, SourceSpan, TokenCounter, _join, _protected_kind
from .config import RunConfig
from .contract_v1 import (
    ChunkRecord,
    ChunkRelation,
    ChunkSourceFields,
    ContractV1,
    SourceElement,
    SplitPart,
    TableReference,
)
from .relations import DocumentRelations, RelationKind

if TYPE_CHECKING:
    from ..chunk_documents import Block, DocumentBlocks


@dataclass(slots=True, frozen=True)
class ProcessingNote:
    """Associate a review or split decision with its final chunk ID."""

    chunk_id: str
    kind: Literal["needs_review", "continuation", "boundary"]
    reason: str


@dataclass(slots=True, frozen=True)
class FinalizedDocument:
    """Return final records and the decisions that accompany their export."""

    records: tuple[ChunkRecord, ...]
    notes: tuple[ProcessingNote, ...]


@dataclass(slots=True, frozen=True)
class _EvidenceIndex:
    blocks: dict[str, Block]
    owners: dict[str, list[int]]
    bodies: dict[str, list[int]]


def _body(candidate: ChunkCandidate) -> tuple[SourceSpan, ...]:
    return tuple(span for span in candidate.spans if span.role == "body")


def _check_body(candidate: ChunkCandidate, hard_starts: set[int]) -> None:
    body: tuple[SourceSpan, ...] = _body(candidate)
    if not body or not candidate.text.strip() or candidate.text != _join(body):
        raise ValueError(
            "A candidate has empty body text or text that differs from its spans"
        )
    if candidate.embedding_text != _join(candidate.spans):
        raise ValueError("A candidate's embedding_text differs from its spans")
    first: int = body[0].block.block_index
    last: int = body[-1].block.block_index
    if any(first < index <= last for index in hard_starts):
        raise ValueError(f"Body of candidate at block {first} crosses a hard boundary")


def _check_coverage(evidence: _EvidenceIndex, ends: dict[str, int]) -> None:
    for key, block in evidence.blocks.items():
        if key not in evidence.owners:
            raise ValueError(f"Source element is missing from the candidates: {key}")
        if key in evidence.bodies:
            if ends[key] != len(block.text):
                raise ValueError(f"Body spans do not reconstruct {key}")
            if len(evidence.bodies[key]) > 1 and _protected_kind(block) is not None:
                raise ValueError(f"Protected element was split: {key}")


def _index_evidence(
    document: DocumentBlocks,
    structure: DocumentStructure,
    candidates: tuple[ChunkCandidate, ...],
) -> _EvidenceIndex:
    blocks: dict[str, Block] = {block.block_id: block for block in document.blocks}
    bodies: defaultdict[str, list[int]] = defaultdict(list)
    headings: defaultdict[str, list[int]] = defaultdict(list)
    ends: dict[str, int] = {}
    last_block_index: int = 0
    hard_starts: set[int] = {
        boundary.before_block_index
        for boundary in structure.boundaries
        if boundary.is_hard
    }
    for index, candidate in enumerate(candidates):
        _check_body(candidate, hard_starts)
        for span in candidate.spans:
            block: Block = span.block
            key: str = block.block_id
            if blocks.get(key) is not block or not 0 <= span.start < span.end <= len(
                block.text
            ):
                raise ValueError(f"Unresolvable source span for {key}")
            match span.role:
                case "body":
                    if (
                        block.block_index < last_block_index
                        or span.start != ends.get(key, 0)
                        or index in bodies[key]
                    ):
                        raise ValueError(
                            f"Out-of-order, missing or duplicate body span for {key}"
                        )
                    bodies[key].append(index)
                    ends[key] = span.end
                    last_block_index = block.block_index
                case "heading":
                    if (
                        span.start
                        or span.end != len(block.text)
                        or not isinstance(block.element, (TitleItem, SectionHeaderItem))
                    ):
                        raise ValueError(f"Invalid heading span for {key}")
                    headings[key].append(index)
    # A repeated context or overlap is never an owner. A heading without a
    # body occurrence is owned by the candidates that carry it as a heading.
    evidence = _EvidenceIndex(blocks, {**headings, **bodies}, bodies)
    _check_coverage(evidence, ends)
    return evidence


def _split_parts(
    chunk_ids: tuple[str, ...], evidence: _EvidenceIndex
) -> list[list[SplitPart]]:
    parts: list[list[SplitPart]] = [[] for _ in chunk_ids]
    for block in evidence.blocks.values():
        indices: list[int] = evidence.bodies.get(block.block_id, [])
        if len(indices) < 2:
            continue
        for number, index in enumerate(indices):
            parts[index].append(
                SplitPart(
                    block_id=block.block_id,
                    part_index=number + 1,
                    part_count=len(indices),
                    continues_from=chunk_ids[indices[number - 1]] if number else None,
                    continues_to=chunk_ids[indices[number + 1]]
                    if number + 1 < len(indices)
                    else None,
                )
            )
    return parts


@dataclass(slots=True)
class _Link:
    required: bool
    reasons: list[str]


LinkMap: TypeAlias = dict[tuple[int, RelationKind], _Link]


def _link(
    links: list[LinkMap],
    source: int,
    target: int,
    kind: RelationKind,
    required: bool,
    reason: str,
) -> None:
    if source == target:
        return
    entry: _Link = links[source].setdefault((target, kind), _Link(False, []))
    entry.required |= required
    if reason not in entry.reasons:
        entry.reasons.append(reason)


def _block_links(
    evidence: _EvidenceIndex, analysis: DocumentRelations, links: list[LinkMap]
) -> None:
    for relation in analysis.relations:
        left: str = relation.source_block_id
        right: str = relation.target_block_id
        if left not in evidence.owners or right not in evidence.owners:
            raise ValueError(f"Unresolved block relation {left} → {right}")
        sources: list[int] = evidence.owners[left]
        targets: list[int] = evidence.owners[right]
        table_and_split: bool = relation.required and (
            (
                isinstance(evidence.blocks[left].element, TableItem)
                and len(evidence.bodies.get(right, [])) > 1
            )
            or (
                isinstance(evidence.blocks[right].element, TableItem)
                and len(evidence.bodies.get(left, [])) > 1
            )
        )
        for source in sources:
            for target in targets:
                _link(
                    links,
                    source,
                    target,
                    relation.type,
                    relation.required,
                    relation.reason,
                )
                if table_and_split:
                    _link(
                        links,
                        target,
                        source,
                        relation.type,
                        True,
                        f"Reciprocal table link to split evidence. {relation.reason}",
                    )


def _relations(
    candidates: tuple[ChunkCandidate, ...],
    chunk_ids: tuple[str, ...],
    evidence: _EvidenceIndex,
    analysis: DocumentRelations,
    parts: list[list[SplitPart]],
) -> list[tuple[ChunkRelation, ...]]:
    links: list[LinkMap] = [{} for _ in chunk_ids]
    _block_links(evidence, analysis, links)
    for index, candidate in enumerate(candidates):
        if candidate.continuation is None:
            continue
        if index == 0 or candidate.continuation.previous_candidate != index:
            raise ValueError("Continuation does not point to the previous candidate")
        if any(part.continues_from == chunk_ids[index - 1] for part in parts[index]):
            continue
        # A split between whole blocks has no split_parts entry. Keep its semantic
        # continuation separate from the ordinary document-order neighbors.
        reason: str = "Adjacent fragments of the same oversized semantic unit."
        _link(links, index, index - 1, RelationKind.CONTINUATION, True, reason)
        _link(links, index - 1, index, RelationKind.CONTINUATION, True, reason)
    return [
        tuple(
            ChunkRelation(
                type=kind,
                target_chunk_id=chunk_ids[target],
                required=link.required,
                reason=" ".join(link.reasons),
            )
            for (target, kind), link in sorted(edges.items())
        )
        for edges in links
    ]


def _dependency_groups(
    evidence: _EvidenceIndex,
    structure: DocumentStructure,
    analysis: DocumentRelations,
    count: int,
) -> list[tuple[str, ...]]:
    by_index: dict[int, str] = {
        block.block_index: key for key, block in evidence.blocks.items()
    }
    neighbors: defaultdict[str, set[str]] = defaultdict(set)
    for group in structure.groups:
        first, *rest = group.block_indices
        root: str = by_index[first]
        neighbors[root].update(by_index[index] for index in rest)
        for index in rest:
            neighbors[by_index[index]].add(root)
    for link in analysis.relations:
        if link.required:
            neighbors[link.source_block_id].add(link.target_block_id)
            neighbors[link.target_block_id].add(link.source_block_id)

    # Group IDs follow the first original block in each dependency component.
    # Components annotate evidence and can span hard boundaries.
    remaining: set[str] = set(neighbors)
    groups: list[list[str]] = [[] for _ in range(count)]
    number: int = 0
    for key in evidence.blocks:
        if key not in remaining:
            continue
        number += 1
        stack: list[str] = [key]
        owners: set[int] = set()
        remaining.remove(key)
        while stack:
            current: str = stack.pop()
            owners.update(evidence.owners[current])
            adjacent: set[str] = neighbors[current] & remaining
            remaining.difference_update(adjacent)
            stack.extend(adjacent)
        for owner in owners:
            groups[owner].append(f"G{number:02d}")
    return [tuple(group_ids) for group_ids in groups]


def _section_ids(document: DocumentBlocks) -> dict[int, str]:
    counts: defaultdict[int, int] = defaultdict(int)
    ids: dict[int, str] = {}
    for block in document.blocks:
        if isinstance(block.element, SectionHeaderItem) and block.element.level > 1:
            counts[block.section_index] += 1
            ids[block.block_index] = (
                f"S{block.section_index:02d}.{counts[block.section_index]}"
            )
    return ids


def _common_path(body: tuple[SourceSpan, ...]) -> tuple[str, ...]:
    common: list[str] = []
    for level in zip(*(span.block.section_path for span in body), strict=False):
        if len(set(level)) > 1:
            break
        common.append(level[0])
    return tuple(common)


def _boundary_notes(
    structure: DocumentStructure,
    evidence: _EvidenceIndex,
    candidates: tuple[ChunkCandidate, ...],
    chunk_ids: tuple[str, ...],
) -> list[ProcessingNote]:
    notes: list[ProcessingNote] = []
    for boundary in structure.boundaries:
        index: int = evidence.owners[boundary.before_block_id][0]
        first_body: int = _body(candidates[index])[0].block.block_index
        action: str = "Combined" if first_body < boundary.before_block_index else "Kept"
        reasons: str = ", ".join(boundary.reasons)
        notes.append(
            ProcessingNote(
                chunk_ids[index],
                "boundary",
                f"{action} boundary before block {boundary.before_block_index} "
                f"({reasons}).",
            )
        )
    return notes


def _table(block: Block, item: TableItem) -> TableReference:
    meta = item.meta.get_custom_part() if item.meta is not None else {}
    rows = meta.get("goldfx__row_lines")
    if (
        not isinstance(rows, list)
        or len(rows) != item.data.num_rows
        or any(
            type(line) is not int
            or not block.source_lines[0] <= line <= block.source_lines[1]
            for line in rows
        )
        or sorted(set(rows)) != rows
    ):
        raise ValueError(f"Invalid table row locations for {block.block_id}")
    headers = sorted(
        (cell for cell in item.data.table_cells if cell.column_header),
        key=lambda cell: (cell.start_row_offset_idx, cell.start_col_offset_idx),
    )
    return TableReference(
        table_id=block.block_id,
        element_ref=item.self_ref,
        table_headers=tuple(cell.text for cell in headers),
        table_row_lines=tuple(rows),
    )


def _measure(
    candidate: ChunkCandidate,
    previous: ChunkCandidate | None,
    config: RunConfig,
    count: TokenCounter,
) -> tuple[int, int, int]:
    tokens: int = count(candidate.embedding_text, add_special_tokens=True)
    if tokens != candidate.token_count:
        raise ValueError("Final token count differs from the candidate token count")
    overlap: tuple[SourceSpan, ...] = tuple(
        span for span in candidate.spans if span.role == "overlap"
    )
    text: str = _join(overlap)
    expected: int = (
        candidate.continuation.overlap_tokens if candidate.continuation else 0
    )
    measured: int = count(text, add_special_tokens=False) if overlap else 0
    if measured != expected or measured > config.overlap_tokens:
        raise ValueError(
            "Final overlap count differs from the candidate or exceeds the budget"
        )
    if overlap and (
        candidate.continuation is None
        or previous is None
        or not previous.text.endswith(text)
        or not all(
            any(
                old.block is span.block
                and old.start <= span.start < span.end <= old.end
                for old in _body(previous)
            )
            for span in overlap
        )
    ):
        raise ValueError("Overlap must come from the previous candidate's body")
    return tokens, measured, len(text)


def finalize_document(
    document: DocumentBlocks,
    structure: DocumentStructure,
    analysis: DocumentRelations,
    candidates: tuple[ChunkCandidate, ...],
    config: RunConfig,
    count: TokenCounter,
) -> FinalizedDocument:
    """Finalize one document and validate its coverage before any output is written."""
    source = document.chunk_source
    if (
        not isinstance(config.contract, ContractV1)
        or not isinstance(source, ChunkSourceFields)
        or source.document_version != document.output_sha256
    ):
        raise ValueError(
            f"{document.source_id}: document version or metadata contract differs"
        )
    if source.permission_status != "approved" or source.source_id != document.source_id:
        raise ValueError(
            f"{document.source_id}: source identity or RAG permission differs"
        )
    config_hash: str = config.config_hash
    chunk_ids: tuple[str, ...] = tuple(
        f"{source.document_id}:{source.document_version}:{config_hash}:{number}"
        for number in range(1, len(candidates) + 1)
    )
    evidence: _EvidenceIndex = _index_evidence(document, structure, candidates)
    parts: list[list[SplitPart]] = _split_parts(chunk_ids, evidence)
    relations: list[tuple[ChunkRelation, ...]] = _relations(
        candidates, chunk_ids, evidence, analysis, parts
    )
    groups: list[tuple[str, ...]] = _dependency_groups(
        evidence, structure, analysis, len(candidates)
    )
    subsections: dict[int, str] = _section_ids(document)
    records: list[ChunkRecord] = []
    notes: list[ProcessingNote] = _boundary_notes(
        structure, evidence, candidates, chunk_ids
    )
    for index, candidate in enumerate(candidates):
        body: tuple[SourceSpan, ...] = _body(candidate)
        elements = candidate.source_elements
        previous: ChunkCandidate | None = candidates[index - 1] if index else None
        tokens, overlap_tokens, overlap_chars = _measure(
            candidate, previous, config, count
        )
        chunk_id: str = chunk_ids[index]
        reasons: tuple[str, ...] = candidate.review_reasons
        if tokens > config.max_tokens and not reasons:
            reasons = (f"{tokens} tokens exceed the {config.max_tokens}-token limit.",)
        notes.extend(
            ProcessingNote(chunk_id, "needs_review", reason) for reason in reasons
        )
        if candidate.continuation is not None:
            reason: str = (
                candidate.continuation.reason
                or "Continued with complete-sentence overlap."
            )
            notes.append(ProcessingNote(chunk_id, "continuation", reason))
        records.append(
            ChunkRecord.model_validate(
                {
                    **source.model_dump(),
                    "chunk_id": chunk_id,
                    "chunk_index": index + 1,
                    "section_id": f"S{body[0].block.section_index:02d}",
                    "section_path": _common_path(body),
                    "subsection_ids": tuple(
                        dict.fromkeys(
                            subsections[span.block.block_index]
                            for span in candidate.spans
                            if span.role in ("body", "heading")
                            and span.block.block_index in subsections
                        )
                    ),
                    "text": candidate.text,
                    "embedding_text": candidate.embedding_text,
                    "source_elements": elements,
                    "previous_chunk_id": chunk_ids[index - 1] if index else None,
                    "next_chunk_id": chunk_ids[index + 1]
                    if index + 1 < len(chunk_ids)
                    else None,
                    "split_parts": parts[index],
                    "dependency_group_ids": groups[index],
                    "relations": relations[index],
                    "content_kinds": tuple(
                        dict.fromkeys(
                            element.content_kind
                            for element in elements
                            if isinstance(element, SourceElement)
                            and element.role == "body"
                        )
                    ),
                    "tables": tuple(
                        _table(span.block, span.block.element)
                        for span in body
                        if isinstance(span.block.element, TableItem)
                    ),
                    "chunk_size_tokens": tokens,
                    "chunk_size_chars": len(candidate.text),
                    "overlap_tokens": overlap_tokens,
                    "overlap_chars": overlap_chars,
                    "validation_status": "needs_review" if reasons else "passed",
                    "chunker_name": config.chunker_name,
                    "chunker_version": config.chunker_version,
                    "config_hash": config_hash,
                    "text_hash": sha256(candidate.text.encode("utf-8")).hexdigest(),
                }
            )
        )
    return FinalizedDocument(tuple(records), tuple(notes))
