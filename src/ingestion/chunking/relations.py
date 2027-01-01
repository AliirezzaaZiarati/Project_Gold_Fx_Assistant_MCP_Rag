#!/usr/bin/env python3
# src/ingestion/chunking/relations.py — Identify dependencies before chunk packing.
# Persian cue patterns deliberately include non-ASCII digits and punctuation.
# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from itertools import groupby, pairwise
from re import Pattern, compile
from typing import TYPE_CHECKING, Final

from docling_core.types.doc import DocItemLabel, SectionHeaderItem, TableItem

from .boundaries import BoundaryReason, DocumentStructure, GroupKind

if TYPE_CHECKING:
    from src.ingestion.chunk_documents import Block, DocumentBlocks


TRANSLATION: Final[dict[int, int]] = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك\u200c", "01234567890123456789یک "
)
FORMULA_INTRO: Final[Pattern[str]] = compile(
    r"فرمول(?: های)? زیر|^فرمول .*:$|^به دست آوردن |بنابراین\s*:$|"
    r"با این \S+ خط حساب می کنند\s*:$"
)
FORMULA_HEADING: Final[Pattern[str]] = compile(
    r"فرمول(?: بسیار مهم)? (\d+)(?:\s*:\s*.+|\.\s+.+)?"
)
FORMULA_REFERENCE: Final[Pattern[str]] = compile(
    r"\bفرمول(?: شماره)?\s+([0-9]+)\b(?![./٫][0-9])"
)
LIST_INTRO: Final[Pattern[str]] = compile(
    r"(?:به (?:دو|سه|چند) شکل|عبارت اند از|این موارد را بررسی کنید|"
    r"حاصل جمع \S+ مبلغ است|اعلام می گردد|معرفی نمایید)[^.!؟?]*[.:]$"
)
TABLE_INTRO: Final[Pattern[str]] = compile(
    r"^(?:فرض ها|واحد جدول|واحد مبالغ)\s*:|جدول (?:زیر|بعدی)\b|در جدول بعد\b"
)
# Match an actual label, not a passing mention such as «در این مثال».
EXAMPLE_MARKER: Final[Pattern[str]] = compile(
    r"^مثال(?: (?:عددی|عملی|محاسباتی|جدید|دیگر|اول|دوم|سوم|بعدی|(?:شماره )?\d+))*"
    r"\s*(?:[:：.]|$)"
)
EXAMPLE_REFERENCE: Final[Pattern[str]] = compile(r"\bمثال (?:بالا|قبلی|فوق)\b")
RESULT_CUE: Final[Pattern[str]] = compile(
    r"^(?:به این عدد\b|این مبلغ\b|در این جدول\b|حاصل (?:این|محاسبه)\b)"
)
PERCENT: Final[Pattern[str]] = compile(r"([0-9]+(?:[.٫][0-9]+)?)\s*(?:درصد\b|[%٪])")
ATTRIBUTION_CUE: Final[Pattern[str]] = compile(r"^(?:به گفته وی\b|وی گفت\s*:)")
NAMED_SPEAKER: Final[Pattern[str]] = compile(
    r"^(?:در این رابطه[،,]\s*)?(?P<speaker>[^:،–—]{2,55}?)\s+"
    r"(?:[–—-]\s+[^:]{1,250}\s+)?(?:گفت|ت[أا]کید کرد|خاطر نشان کرد)\s*:"
)
LETTERED_ITEM: Final[Pattern[str]] = compile(r"^(الف|ب|ج|د|هـ|ه)\s*[-–—)]")
OCR_LETTERS: Final[tuple[str, ...]] = ("الف", "ب", "ج", "د", "ه")
EXAMPLE_TAGS: Final[frozenset[str]] = frozenset({
    "historical_example", "hypothetical_example",
})


class RelationKind(StrEnum):
    """Name the evidence connecting two source blocks."""

    __slots__ = ()
    CONTINUATION = "continuation"
    EXPLANATION = "explanation"
    FORMULA = "formula"
    TABLE = "table"
    EXAMPLE = "example"
    RESULT = "result"
    ANSWER = "answer"
    LIST_MEMBERSHIP = "list_membership"
    LIST_INTRODUCTION = "list_introduction"


@dataclass(slots=True, frozen=True)
class BlockRelation:
    """Keep one link from a dependent block to its related evidence."""

    source_block_id: str
    target_block_id: str
    type: RelationKind
    required: bool
    reason: str


@dataclass(slots=True, frozen=True)
class RelationReview:
    """Keep unresolved evidence separate from accepted links."""

    source_block_id: str
    candidate_block_id: str | None
    reason: str


@dataclass(slots=True, frozen=True)
class DocumentRelations:
    """Return relationships and review items for one document revision."""

    relations: tuple[BlockRelation, ...]
    review_items: tuple[RelationReview, ...]


@dataclass(slots=True, frozen=True)
class _Evidence:
    """Hold a block and normalized cues without modifying its source text."""

    block: Block
    text: str
    formula: bool
    example_tags: frozenset[str]

    @property
    def prose(self) -> bool:
        """Identify a paragraph that is neither a heading nor a tagged formula."""
        return self.block.element.label is DocItemLabel.TEXT and not self.formula

    @property
    def example_label(self) -> bool:
        """Identify a heading or marker whose example body follows separately."""
        if isinstance(self.block.element, SectionHeaderItem):
            return (
                self.text.startswith("مثال ")
                and not EXAMPLE_REFERENCE.search(self.text)
            ) or EXAMPLE_MARKER.match(self.text) is not None
        return EXAMPLE_MARKER.fullmatch(self.text) is not None


def _evidence(block: Block) -> _Evidence:
    metadata = block.element.meta
    fields = metadata.get_custom_part() if metadata is not None else {}
    context: object = fields.get("goldfx__context")
    tags: frozenset[str] = (
        frozenset(tag for tag in context if isinstance(tag, str))
        if isinstance(context, list)
        else frozenset()
    )
    return _Evidence(
        block=block,
        text=" ".join(block.text.translate(TRANSLATION).split()),
        formula=fields.get("goldfx__content_kind") == "formula",
        example_tags=tags & EXAMPLE_TAGS,
    )


def _link(
    source: _Evidence,
    target: _Evidence,
    kind: RelationKind,
    reason: str,
    *,
    required: bool = True,
) -> BlockRelation:
    return BlockRelation(
        source.block.block_id, target.block.block_id, kind, required, reason
    )


def _same_scope(left: _Evidence, right: _Evidence) -> bool:
    return (
        left.block.heading_block_index == right.block.heading_block_index
        and left.block.section_path == right.block.section_path
    )


def _local_predecessors(
    blocks: tuple[_Evidence, ...], structure: DocumentStructure
) -> dict[int, _Evidence]:
    hard_before: set[int] = {
        boundary.before_block_index
        for boundary in structure.boundaries
        if boundary.is_hard
    }
    # Adjacency supports inference only within the same heading and OCR scope.
    return {
        current.block.block_index: previous
        for previous, current in pairwise(blocks)
        if current.block.block_index not in hard_before
        and _same_scope(previous, current)
    }


def _group_relations(
    blocks: tuple[_Evidence, ...],
    structure: DocumentStructure,
    previous: dict[int, _Evidence],
    review: list[RelationReview],
) -> Iterator[BlockRelation]:
    for group in structure.groups:
        members: tuple[_Evidence, ...] = tuple(
            blocks[index - 1] for index in group.block_indices
        )
        first: _Evidence = members[0]
        match group.kind:
            case GroupKind.LIST:
                for left, right in pairwise(members):
                    yield _link(
                        right, left, RelationKind.LIST_MEMBERSHIP,
                        "Consecutive members of the same Docling list.",
                        required=False,
                    )
                intro: _Evidence | None = previous.get(first.block.block_index)
                if intro is not None and intro.prose and LIST_INTRO.search(intro.text):
                    preceding: _Evidence = intro
                    for member in members:
                        # The introduction applies only to the local run of list items.
                        if previous.get(member.block.block_index) is not preceding:
                            break
                        yield _link(
                            member, intro, RelationKind.LIST_INTRODUCTION,
                            "The adjacent paragraph explicitly introduces this list.",
                        )
                        preceding = member
            case GroupKind.FAQ_QUESTION:
                answers: list[_Evidence] = [
                    member for member in members[1:]
                    if not isinstance(member.block.element, SectionHeaderItem)
                ]
                for answer in answers:
                    yield _link(
                        answer, first, RelationKind.ANSWER,
                        "This answer is under the same FAQ question.",
                    )
                if not answers:
                    review.append(
                        RelationReview(first.block.block_id, None, "FAQ has no answer.")
                    )
            case GroupKind.TABLE:
                # Table links are inferred from captions and surrounding text below.
                continue


def _formula_introductions(
    blocks: tuple[_Evidence, ...],
    previous: dict[int, _Evidence],
) -> Iterator[BlockRelation]:
    intro: _Evidence | None = None
    for current in blocks:
        if not current.formula or EXAMPLE_MARKER.match(current.text):
            intro = None
            continue
        before: _Evidence | None = previous.get(current.block.block_index)
        if before is None or before.example_label:
            intro = None
        elif not before.formula:
            heading: _Evidence | None = previous.get(before.block.block_index)
            # A numbered section may start with instructions without a colon.
            under_numbered_heading: bool = (
                heading is not None
                and isinstance(heading.block.element, SectionHeaderItem)
                and FORMULA_HEADING.fullmatch(heading.text) is not None
            )
            intro = None
            if before.prose and (
                under_numbered_heading or FORMULA_INTRO.search(before.text)
            ):
                intro = before
        if intro is not None:
            yield _link(
                current, intro, RelationKind.FORMULA,
                "The preceding calculation lead-in introduces this formula.",
            )


def _numbered_formula_targets(
    blocks: tuple[_Evidence, ...],
) -> dict[str, list[_Evidence]]:
    targets: dict[str, list[_Evidence]] = {}
    sections = groupby(blocks, key=lambda entry: entry.block.heading_block_index)
    for _, section in sections:
        first, *body = section
        heading = FORMULA_HEADING.fullmatch(first.text)
        if not isinstance(first.block.element, SectionHeaderItem) or heading is None:
            continue
        candidates: list[_Evidence] = targets.setdefault(heading[1], [])
        for entry in body:
            if EXAMPLE_MARKER.match(entry.text):
                break
            if entry.formula:
                candidates.append(entry)
    return targets


def _numbered_formula_links(
    blocks: tuple[_Evidence, ...], review: list[RelationReview]
) -> Iterator[BlockRelation]:
    targets: dict[str, list[_Evidence]] = _numbered_formula_targets(blocks)
    for block in blocks:
        if not (block.prose or block.formula):
            continue
        for number in dict.fromkeys(FORMULA_REFERENCE.findall(block.text)):
            candidates: list[_Evidence] = targets.get(number, [])
            if len(candidates) != 1:
                review.append(RelationReview(
                    block.block.block_id, None,
                    f"No unique definition for formula {number}.",
                ))
            elif candidates[0] is not block:
                yield _link(
                    block, candidates[0], RelationKind.FORMULA,
                    f"The text explicitly references numbered formula {number}.",
                )


def _prose_reference(
    current: _Evidence, before: _Evidence | None, review: list[RelationReview]
) -> BlockRelation | None:
    reason: str
    match current.text:
        case text if text.startswith("این نرخ"):
            rates: list[str] = (
                PERCENT.findall(before.text) if before is not None else []
            )
            if before is not None and len(set(rates)) == 1:
                return _link(
                    current, before, RelationKind.EXPLANATION,
                    "The rate reference follows a single explicit percentage.",
                )
            reason = "The rate reference has no single preceding percentage."
        case text if ATTRIBUTION_CUE.match(text):
            speaker = NAMED_SPEAKER.match(before.text) if before is not None else None
            if (
                before is not None and speaker is not None
                and speaker["speaker"].split()[0] not in {"وی", "او", "ایشان", "به"}
            ):
                return _link(
                    current, before, RelationKind.EXPLANATION,
                    "The previous paragraph identifies the quoted speaker.",
                )
            reason = "The pronoun has no explicit local speaker."
        case _:
            return None
    review.append(RelationReview(current.block.block_id, None, reason))
    return None


def _example_links(
    blocks: tuple[_Evidence, ...],
    previous: dict[int, _Evidence],
    review: list[RelationReview],
) -> Iterator[BlockRelation]:
    """Resolve named examples and backward references in document order."""
    # Keep the anchor local to this document revision. A heading can prevent
    # merging two blocks without invalidating an explicit reference between them.
    anchor: _Evidence | None = None
    for entry in blocks:
        if EXAMPLE_REFERENCE.search(entry.text):
            if anchor is None:
                review.append(RelationReview(
                    entry.block.block_id, None,
                    "The reference has no preceding worked example in this document.",
                ))
            else:
                yield _link(
                    entry, anchor, RelationKind.EXAMPLE,
                    "The text refers to the last explicit example in this document.",
                )
            # A reference to an example does not start a new one.
            continue

        before: _Evidence | None = previous.get(entry.block.block_index)
        if entry.example_label or EXAMPLE_MARKER.match(entry.text):
            # A bare marker introduces the next block. An inline example contains
            # its own evidence, as in «مثال: ۶۵۲۷۷ ÷ ۴.۶۰۸ = ...».
            anchor = None if entry.example_label else entry
            if before is not None and before.formula and not before.example_tags:
                yield _link(
                    entry, before, RelationKind.EXAMPLE,
                    "The example illustrates the preceding formula in this section.",
                )
            continue

        if before is not None and before.example_label:
            anchor = entry
            yield _link(
                entry, before, RelationKind.EXAMPLE,
                "The example body follows its heading or marker.",
            )
            formula: _Evidence | None = previous.get(before.block.block_index)
            if formula is not None and formula.formula and not formula.example_tags:
                yield _link(
                    entry, formula, RelationKind.EXAMPLE,
                    "The worked example uses the formula above its marker.",
                )
        elif entry.formula and before is not None and before.prose:
            marker: _Evidence | None = previous.get(before.block.block_index)
            if marker is not None and marker.example_label:
                anchor = entry
                yield _link(
                    entry, before, RelationKind.RESULT,
                    "The worked calculation follows its example inputs.",
                )

        # A table carries the complete calculation. Later paragraphs about the
        # same example may share its metadata, even when discussing a variant.
        if isinstance(entry.block.element, TableItem):
            under_example_heading: bool = (
                entry.block.heading_block_index is not None
                and blocks[entry.block.heading_block_index - 1].example_label
            )
            if entry.example_tags or under_example_heading:
                anchor = entry


def _local_links(before: _Evidence, current: _Evidence) -> Iterator[BlockRelation]:
    if (
        isinstance(current.block.element, TableItem)
        and before.prose
        and TABLE_INTRO.search(before.text)
    ):
        yield _link(
            current, before, RelationKind.TABLE,
            "The adjacent paragraph supplies table assumptions or names the table.",
        )
    if not current.prose:
        return
    after_table: bool = isinstance(before.block.element, TableItem)
    if (
        after_table and current.text.startswith("در این مثال")
        and current.example_tags & before.example_tags
    ):
        yield _link(
            current, before, RelationKind.RESULT,
            "The result follows the table in the same tagged example.",
        )
    if (before.formula or after_table) and RESULT_CUE.match(current.text):
        yield _link(
            current, before, RelationKind.RESULT,
            "The paragraph explicitly refers to the preceding computation.",
        )
    if (
        current.text.startswith("فرض ها:") and "مثال" in before.text
        and current.example_tags & before.example_tags
    ):
        yield _link(
            current, before, RelationKind.EXAMPLE,
            "The assumptions follow the introduction to the same tagged example.",
        )


def _ocr_continuation(before: _Evidence, current: _Evidence) -> BlockRelation | None:
    first = LETTERED_ITEM.match(before.text)
    second = LETTERED_ITEM.match(current.text)
    if first is None or second is None or not _same_scope(before, current):
        return None
    start: int = OCR_LETTERS.index(first[1].replace("ـ", ""))
    end: int = OCR_LETTERS.index(second[1].replace("ـ", ""))
    if end != start + 1:
        return None
    return _link(
        current, before, RelationKind.CONTINUATION,
        "Consecutive lettered clauses in the same section across OCR pages.",
        required=False,
    )


def _boundary_links(
    blocks: tuple[_Evidence, ...],
    structure: DocumentStructure,
    previous: dict[int, _Evidence],
    review: list[RelationReview],
) -> Iterator[BlockRelation]:
    for boundary in structure.boundaries:
        index: int = boundary.before_block_index - 1
        before, current = blocks[index - 1], blocks[index]
        if BoundaryReason.OCR_PAGE in boundary.reasons:
            continuation: BlockRelation | None = _ocr_continuation(before, current)
            if continuation is not None:
                yield continuation
        # A sentence immediately before a new formula heading can also be the
        # trailing line of the example that just ended in the current section.
        following: _Evidence | None = (
            blocks[index + 1] if index + 1 < len(blocks) else None
        )
        if (
            BoundaryReason.MAIN_SECTION in boundary.reasons
            and before.prose
            and before.text.startswith(("برای به دست آوردن ", "برای محاسبه "))
            and FORMULA_HEADING.fullmatch(current.text)
            and following is not None and following.formula
            and _same_scope(current, following)
        ):
            worked: _Evidence | None = previous.get(before.block.block_index)
            if (
                worked is not None and worked.formula and worked.example_tags
                and worked.block.source_lines[1] + 1 == before.block.source_lines[0]
            ):
                yield _link(
                    before, worked, RelationKind.CONTINUATION,
                    "Contiguous source lines keep the tail with the preceding "
                    "worked example under its original heading.",
                )
                continue
            review.append(RelationReview(
                before.block.block_id, following.block.block_id,
                "Verify the possible formula lead-in across this section boundary.",
            ))


def _article_links(
    blocks: tuple[_Evidence, ...],
    previous: dict[int, _Evidence],
    review: list[RelationReview],
) -> Iterator[BlockRelation]:
    by_ref: dict[str, _Evidence] = {
        entry.block.element.self_ref: entry for entry in blocks
    }
    for entry in blocks:
        before: _Evidence | None = previous.get(entry.block.block_index)
        if before is not None:
            yield from _local_links(before, entry)
        if entry.prose or entry.block.element.label is DocItemLabel.LIST_ITEM:
            reference: BlockRelation | None = _prose_reference(entry, before, review)
            if reference is not None:
                yield reference
        table = entry.block.element
        if isinstance(table, TableItem):
            for caption in table.captions:
                target: _Evidence | None = by_ref.get(caption.cref)
                if target is None or target is entry:
                    review.append(RelationReview(
                        entry.block.block_id, None,
                        f"Cannot resolve the table caption reference {caption.cref}.",
                    ))
                    continue
                yield _link(
                    entry, target, RelationKind.TABLE,
                    "The table names this caption in its Docling references.",
                )


def analyze_relations(
    document: DocumentBlocks, structure: DocumentStructure
) -> DocumentRelations:
    """Derive evidence links in one document while keeping its merge boundaries."""
    blocks: tuple[_Evidence, ...] = tuple(_evidence(block) for block in document.blocks)
    previous: dict[int, _Evidence] = _local_predecessors(blocks, structure)
    review: list[RelationReview] = []
    links: dict[tuple[str, str, RelationKind], BlockRelation] = {}
    for candidates in (
        _group_relations(blocks, structure, previous, review),
        _formula_introductions(blocks, previous),
        _example_links(blocks, previous, review),
        _article_links(blocks, previous, review),
        _boundary_links(blocks, structure, previous, review),
        _numbered_formula_links(blocks, review),
    ):
        for link in candidates:
            key: tuple[str, str, RelationKind] = (
                link.source_block_id, link.target_block_id, link.type
            )
            links[key] = link
    return DocumentRelations(tuple(links.values()), tuple(review))
