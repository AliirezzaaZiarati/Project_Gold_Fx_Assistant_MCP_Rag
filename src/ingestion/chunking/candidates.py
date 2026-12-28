#!/usr/bin/env python3
# src/ingestion/chunking/candidates.py — Build token-budgeted chunk candidates.
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

from docling_core.types.doc import (
    DocItemLabel,
    ListItem,
    SectionHeaderItem,
    TableItem,
    TitleItem,
)
from pydantic import BaseModel

from .boundaries import DocumentStructure
from .config import RunConfig
from .contract import ElementRole
from .relations import DocumentRelations, RelationKind
from .sentences import sentence_ends
from .units import DocumentLayout, Unit, analyze_layout, form_units, merge_short_units

if TYPE_CHECKING:
    from ..chunk_documents import Block, DocumentBlocks


class TokenCounter(Protocol):
    """Measure the exact text that will be passed to the tokenizer."""

    __slots__ = ()

    def __call__(self, text: str, *, add_special_tokens: bool) -> int:
        """Count tokens without truncating the input."""
        ...


@dataclass(slots=True, frozen=True)
class SourceSpan:
    """Reference an exact half-open interval in the original cleaned block."""

    block: Block
    start: int
    end: int
    role: ElementRole = "body"

    @classmethod
    def whole(cls, block: Block, role: ElementRole = "body") -> SourceSpan:
        """Reference a complete block with the specified role."""
        return cls(block, 0, len(block.text), role)

    @property
    def text(self) -> str:
        """Render a source slice with its original list marker, when present."""
        text: str = self.block.text[self.start : self.end]
        item = self.block.element
        if self.start == 0 and isinstance(item, ListItem) and item.marker:
            prefix: str = f"{item.marker} "
            if not text.startswith(prefix):
                return prefix + text
        return text


@dataclass(slots=True, frozen=True)
class Continuation:
    """Record the preceding part of a split before final chunk IDs exist."""

    previous_candidate: int
    overlap_tokens: int
    reason: str | None


@dataclass(slots=True, frozen=True)
class ChunkCandidate:
    """Keep citable text, actual model input, and the evidence for both."""

    text: str
    embedding_text: str
    token_count: int
    spans: tuple[SourceSpan, ...]
    continuation: Continuation | None = None
    review_reasons: tuple[str, ...] = ()

    @property
    def source_elements(self) -> tuple[BaseModel, ...]:
        """Project spans through the selected version of the metadata contract."""
        return tuple(
            span.block.as_source_element(
                role=span.role, start_char=span.start, end_char=span.end
            )
            for span in self.spans
        )


@dataclass(slots=True, frozen=True)
class _Overlap:
    spans: tuple[SourceSpan, ...]
    tokens: int


def _join(spans: tuple[SourceSpan, ...]) -> str:
    return "\n\n".join(span.text for span in spans)


def _coalesce(spans: tuple[SourceSpan, ...]) -> tuple[SourceSpan, ...]:
    combined: list[SourceSpan] = []
    for span in spans:
        if combined:
            previous: SourceSpan = combined[-1]
            if previous.block is span.block and previous.end == span.start:
                combined[-1] = replace(previous, end=span.end)
                continue
        combined.append(span)
    return tuple(combined)


def _protected_kind(block: Block) -> str | None:
    match block.element:
        case TableItem():
            return "table"
        case TitleItem() | SectionHeaderItem():
            return "heading"
        case item:
            meta = item.meta.get_custom_part() if item.meta is not None else {}
            if (
                item.label is DocItemLabel.FORMULA
                or meta.get("goldfx__content_kind") == "formula"
            ):
                return "formula"
            if meta.get("goldfx__incomplete") is True:
                return "incomplete source element"
    return None


def _sentences(span: SourceSpan) -> tuple[tuple[SourceSpan, ...], bool]:
    ends: tuple[int, ...] = sentence_ends(span.block.text[span.start : span.end])
    sentences: list[SourceSpan] = []
    start: int = span.start
    for offset in ends:
        end: int = span.start + offset
        sentences.append(replace(span, start=start, end=end))
        start = end
    terminated: bool = start == span.end
    if not terminated:
        # Keep an unpunctuated tail as evidence. It cannot serve as overlap.
        sentences.append(replace(span, start=start))
    return tuple(sentences), terminated


def _context_links(
    document: DocumentBlocks, layout: DocumentLayout, analysis: DocumentRelations
) -> dict[str, tuple[Block, ...]]:
    blocks: dict[str, Block] = {block.block_id: block for block in document.blocks}
    contexts: defaultdict[str, list[Block]] = defaultdict(list)
    for link in analysis.relations:
        if link.required and link.type in (
            RelationKind.LIST_INTRODUCTION,
            RelationKind.TABLE,
        ):
            source: Block = blocks[link.source_block_id]
            target: Block = blocks[link.target_block_id]
            if layout.same_scope(source, target) and _protected_kind(target) is None:
                contexts[source.block_id].append(target)
    return {key: tuple(values) for key, values in contexts.items()}


@dataclass(slots=True, frozen=True)
class _CandidateBuilder:
    layout: DocumentLayout
    context_links: dict[str, tuple[Block, ...]]
    config: RunConfig
    count: TokenCounter

    def _render(
        self,
        body: tuple[SourceSpan, ...],
        context: tuple[SourceSpan, ...] = (),
        overlap: tuple[SourceSpan, ...] = (),
    ) -> ChunkCandidate:
        # Interleave headings with the sections they describe, even after a merge.
        used: set[str] = {span.block.block_id for span in body}
        pieces: list[SourceSpan] = []
        for index, span in enumerate(body):
            block: Block = span.block
            for heading in self.layout.headings[block.block_index]:
                if heading.block_id not in used:
                    pieces.append(SourceSpan.whole(heading, "heading"))
                    used.add(heading.block_id)
            for extra in context:
                if extra.block.block_id not in used and self.layout.same_scope(
                    extra.block, block
                ):
                    pieces.append(extra)
                    used.add(extra.block.block_id)
            if index == 0:
                pieces.extend(overlap)
            pieces.append(span)
        embedding_text: str = _join(tuple(pieces))
        return ChunkCandidate(
            _join(body),
            embedding_text,
            self.count(embedding_text, add_special_tokens=True),
            tuple(pieces),
        )

    def measure(self, unit: Unit) -> int:
        """Measure a whole unit with the headings and context it would carry."""
        candidate, _ = self.fit(tuple(SourceSpan.whole(block) for block in unit))
        return candidate.token_count

    def fit(
        self, body: tuple[SourceSpan, ...], overlaps: tuple[_Overlap, ...] = ()
    ) -> tuple[ChunkCandidate, int]:
        """Render the body, then fit repeated context and the longest legal overlap."""
        body = _coalesce(body)
        draft: ChunkCandidate = self._render(body)
        if draft.token_count > self.config.max_tokens:
            return draft, 0
        context_blocks: dict[str, Block] = {
            target.block_id: target
            for span in body
            for target in self.context_links.get(span.block.block_id, ())
        }
        included: set[str] = {span.block.block_id for span in draft.spans}
        context: tuple[SourceSpan, ...] = ()
        for target in context_blocks.values():
            if target.block_id in included:
                continue
            extra: tuple[SourceSpan, ...] = (
                *context,
                SourceSpan.whole(target, "context"),
            )
            with_context: ChunkCandidate = self._render(body, extra)
            if with_context.token_count <= self.config.max_tokens:
                draft, context = with_context, extra
        for overlap in overlaps:
            # A repeated introduction or table assumption is always context.
            if any(span.block.block_id in context_blocks for span in overlap.spans):
                continue
            with_overlap: ChunkCandidate = self._render(body, context, overlap.spans)
            if with_overlap.token_count <= self.config.max_tokens:
                return with_overlap, overlap.tokens
        return draft, 0

    def overlap_options(self, previous: ChunkCandidate) -> tuple[_Overlap, ...]:
        """Enumerate eligible sentence suffixes, longest first."""
        if self.config.overlap_tokens == 0:
            return ()
        suffix: tuple[SourceSpan, ...] = ()
        options: list[_Overlap] = []
        for span in reversed(previous.spans):
            if span.role != "body":
                continue
            if _protected_kind(span.block) is not None:
                break
            sentences, terminated = _sentences(span)
            if not terminated:
                break
            for sentence in reversed(sentences):
                suffix = _coalesce((replace(sentence, role="overlap"), *suffix))
                tokens: int = self.count(_join(suffix), add_special_tokens=False)
                if 0 < tokens <= self.config.overlap_tokens:
                    options.append(_Overlap(suffix, tokens))
        return tuple(reversed(options))


def _split_sequences(
    unit: Unit, builder: _CandidateBuilder
) -> Iterator[tuple[SourceSpan, ...]]:
    blocks: list[SourceSpan] = []
    for block in unit:
        span: SourceSpan = SourceSpan.whole(block)
        protected: str | None = _protected_kind(block)
        oversized: bool = builder.measure((block,)) > builder.config.max_tokens
        if protected != "table" and not oversized:
            blocks.append(span)
            continue
        if blocks:
            yield tuple(blocks)
            blocks.clear()
        # Use block boundaries first. Isolate tables and use sentence boundaries
        # when a prose block is too large on its own.
        sentences: tuple[SourceSpan, ...] = (
            _sentences(span)[0] if protected is None else (span,)
        )
        yield sentences
    if blocks:
        yield tuple(blocks)


def _begin_part(
    sequence: list[SourceSpan],
    start: int,
    builder: _CandidateBuilder,
    overlaps: tuple[_Overlap, ...],
) -> tuple[ChunkCandidate, int]:
    span: SourceSpan = sequence[start]
    candidate, tokens = builder.fit((span,), overlaps)
    if tokens or not overlaps or _protected_kind(span.block) is not None:
        return candidate, tokens
    # Prefer the whole paragraph, then try a legal sentence boundary if the
    # whole paragraph leaves no room for overlap.
    sentences, _ = _sentences(span)
    if len(sentences) > 1:
        shorter, shorter_tokens = builder.fit(sentences[:1], overlaps)
        if shorter_tokens:
            sequence[start : start + 1] = sentences
            return shorter, shorter_tokens
    return candidate, tokens


def _split_unit(
    unit: Unit, builder: _CandidateBuilder, preceding_count: int
) -> Iterator[ChunkCandidate]:
    previous: ChunkCandidate | None = None
    part_count: int = 0
    for sequence_parts in _split_sequences(unit, builder):
        sequence: list[SourceSpan] = list(sequence_parts)
        start: int = 0
        while start < len(sequence):
            end: int = start + 1
            overlaps: tuple[_Overlap, ...] = (
                builder.overlap_options(previous) if previous else ()
            )
            candidate, tokens = _begin_part(sequence, start, builder, overlaps)
            while (
                end < len(sequence)
                and candidate.token_count <= builder.config.max_tokens
            ):
                trial, trial_tokens = builder.fit(
                    tuple(sequence[start : end + 1]), overlaps
                )
                # Try the earlier legal cut if a larger body would remove all overlap.
                if trial.token_count > builder.config.max_tokens or (
                    tokens and not trial_tokens
                ):
                    break
                candidate, tokens = trial, trial_tokens
                end += 1
            if previous is not None:
                reason: str | None = None
                if not tokens:
                    reason = _overlap_reason(builder.config, overlaps)
                candidate = replace(
                    candidate,
                    continuation=Continuation(
                        preceding_count + part_count,  # One-based preview position.
                        tokens,
                        reason,
                    ),
                )
            yield candidate
            previous = candidate
            part_count += 1
            start = end


def _overlap_reason(config: RunConfig, overlaps: tuple[_Overlap, ...]) -> str:
    if config.overlap_tokens == 0:
        return "Overlap is disabled for this configuration."
    if not overlaps:
        return "No complete trailing sentence fits the overlap budget."
    return "No eligible sentence suffix fits alongside the body and its context."


def _review(
    candidate: ChunkCandidate, limit: int, relation_reviews: dict[str, list[str]]
) -> ChunkCandidate:
    reasons: list[str] = [
        f"Block {span.block.block_index}: {reason}"
        for span in candidate.spans
        if span.role in ("body", "heading")
        for reason in relation_reviews.get(span.block.block_id, ())
    ]
    if candidate.token_count > limit:
        body: SourceSpan = next(span for span in candidate.spans if span.role == "body")
        kind: str = _protected_kind(body.block) or "sentence or unpunctuated text"
        reasons.append(
            f"Block {body.block.block_index} [{body.start}, {body.end}): "
            f"{kind} with its headings uses {candidate.token_count} tokens "
            f"and exceeds the {limit}-token limit."
        )
    return (
        replace(candidate, review_reasons=tuple(dict.fromkeys(reasons)))
        if reasons
        else candidate
    )


def build_candidates(
    document: DocumentBlocks,
    structure: DocumentStructure,
    analysis: DocumentRelations,
    config: RunConfig,
    count: TokenCounter,
) -> tuple[ChunkCandidate, ...]:
    """Form, pack, and measure candidates in document order using section 4.3."""
    for block in document.blocks:
        if not block.text.strip():
            raise ValueError(
                f"{document.source_id}: empty text in block {block.block_index}"
            )
    layout: DocumentLayout = analyze_layout(document, structure)
    builder = _CandidateBuilder(
        layout, _context_links(document, layout, analysis), config, count
    )
    units: list[Unit] = merge_short_units(
        form_units(layout, analysis.relations),
        layout,
        analysis.relations,
        config,
        builder.measure,
    )
    reviews: defaultdict[str, list[str]] = defaultdict(list)
    for review in analysis.review_items:
        reviews[review.source_block_id].append(review.reason)

    candidates: list[ChunkCandidate] = []
    for unit in units:
        candidate, _ = builder.fit(tuple(SourceSpan.whole(block) for block in unit))
        if candidate.token_count <= config.max_tokens:
            candidates.append(_review(candidate, config.max_tokens, reviews))
            continue
        candidates.extend(
            _review(part, config.max_tokens, reviews)
            for part in _split_unit(unit, builder, len(candidates))
        )
    return tuple(candidates)
