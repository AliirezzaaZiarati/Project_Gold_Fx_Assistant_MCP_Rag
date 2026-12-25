#!/usr/bin/env python3
# src/ingestion/chunking/boundaries.py — Mark document boundaries and groups.
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from docling_core.types.doc import GroupLabel, ListItem, SectionHeaderItem, TableItem

if TYPE_CHECKING:
    from ..chunk_documents import Block, DocumentBlocks

FAQ_HEADINGS: Final[frozenset[str]] = frozenset(
    {"پرسش های رایج", "پرسش های متداول", "سوالات متداول", "سؤالات متداول"}
)


class BoundaryReason(StrEnum):
    """Identify the structural change between adjacent blocks."""

    __slots__ = ()
    MAIN_SECTION = "main_section"
    SUBSECTION = "subsection"
    OCR_PAGE = "ocr_page"
    FAQ_QUESTION = "faq_question"


@dataclass(slots=True, frozen=True)
class Boundary:
    """Keep decision evidence tied to a source block until chunk IDs are assigned."""

    before_block_index: int
    reasons: tuple[BoundaryReason, ...]
    before_block_id: str

    @property
    def is_hard(self) -> bool:
        """Require a split when a reason other than a subsection applies."""
        return any(reason is not BoundaryReason.SUBSECTION for reason in self.reasons)


class GroupKind(StrEnum):
    """Identify a group represented in the document structure."""

    __slots__ = ()
    LIST = "list"
    TABLE = "table"
    FAQ_QUESTION = "faq_question"


@dataclass(slots=True, frozen=True)
class StructuralGroup:
    """Record related blocks by their original group or element reference."""

    kind: GroupKind
    element_ref: str
    block_indices: tuple[int, ...]


@dataclass(slots=True, frozen=True)
class DocumentStructure:
    """Store boundaries and groups within a single document."""

    boundaries: tuple[Boundary, ...]
    groups: tuple[StructuralGroup, ...]


PageLocation = tuple[int | None, str | None]
GroupKey = tuple[GroupKind, str]


def _ocr_transition(
    previous: PageLocation, block: Block
) -> tuple[PageLocation, bool]:
    meta = block.element.meta
    if meta is None:
        return previous, False

    fields = meta.get_custom_part()
    page_value: object = fields.get("goldfx__page")
    image_value: object = fields.get("goldfx__image")
    page: int | None = (
        page_value if type(page_value) is int and page_value > 0 else None
    )
    image: str | None = (
        image_value if isinstance(image_value, str) and image_value else None
    )
    previous_page, previous_image = previous
    changed: bool = (
        page is not None and previous_page is not None and page != previous_page
    ) or (
        image is not None and previous_image is not None and image != previous_image
    )
    if changed:
        return (page, image), True
    return (
        page if page is not None else previous_page,
        image if image is not None else previous_image,
    ), False


def _faq_question(block: Block, active: Block | None) -> Block | None:
    if isinstance(block.element, SectionHeaderItem) and len(block.section_path) > 1:
        parent: str = " ".join(block.section_path[-2].replace("\u200c", " ").split())
        if parent in FAQ_HEADINGS and block.text.rstrip().endswith(("؟", "?")):
            return block
    if active is not None:
        if block.section_path[: len(active.section_path)] == active.section_path:
            return active
    return None


def _element_group(block: Block, list_refs: frozenset[str]) -> GroupKey | None:
    match block.element:
        case ListItem(parent=parent, self_ref=element_ref):
            if parent is not None and parent.cref in list_refs:
                return GroupKind.LIST, parent.cref
            return GroupKind.LIST, element_ref
        case TableItem(self_ref=element_ref):
            return GroupKind.TABLE, element_ref
    return None


def analyze_boundaries(document: DocumentBlocks) -> DocumentStructure:
    """Find boundaries and group membership in one ordered document."""
    list_refs: frozenset[str] = frozenset(
        group.self_ref
        for group in document.document.groups
        if group.label == GroupLabel.LIST
    )
    boundaries: list[Boundary] = []
    groups: dict[GroupKey, list[int]] = {}
    previous: Block | None = None
    question: Block | None = None
    location: PageLocation = (None, None)

    for block in document.blocks:
        location, page_changed = _ocr_transition(location, block)
        current_question: Block | None = _faq_question(block, question)

        if previous is not None:
            reasons: list[BoundaryReason] = []
            if block.section_index != previous.section_index:
                reasons.append(BoundaryReason.MAIN_SECTION)
            elif block.heading_block_index != previous.heading_block_index:
                reasons.append(BoundaryReason.SUBSECTION)
            if page_changed:
                reasons.append(BoundaryReason.OCR_PAGE)
            if current_question is not question:
                reasons.append(BoundaryReason.FAQ_QUESTION)
            if reasons:
                boundaries.append(
                    Boundary(block.block_index, tuple(reasons), block.block_id)
                )

        element_group: GroupKey | None = _element_group(block, list_refs)
        if element_group is not None:
            groups.setdefault(element_group, []).append(block.block_index)
        if current_question is not None:
            question_key: GroupKey = (
                GroupKind.FAQ_QUESTION,
                current_question.element.self_ref,
            )
            groups.setdefault(question_key, []).append(block.block_index)

        previous = block
        question = current_question

    return DocumentStructure(
        boundaries=tuple(boundaries),
        groups=tuple(
            StructuralGroup(kind, ref, tuple(indices))
            for (kind, ref), indices in groups.items()
        ),
    )
