#!/usr/bin/env python3
# src/ingestion/chunking/units.py — Group adjacent evidence within document scopes.
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias

from docling_core.types.doc import SectionHeaderItem, TitleItem

from .boundaries import DocumentStructure
from .config import RunConfig
from .relations import BlockRelation

if TYPE_CHECKING:
    from ..chunk_documents import Block, DocumentBlocks

Unit: TypeAlias = tuple["Block", ...]


@dataclass(slots=True, frozen=True)
class DocumentLayout:
    """Keep the original heading stack and hard region of each block."""

    body: tuple[Block, ...]
    headings: dict[int, tuple[Block, ...]]
    regions: dict[int, int]
    scope_sizes: Counter[int | None]

    def same_scope(self, left: Block, right: Block) -> bool:
        """Require the same heading and hard region for local dependencies."""
        return (
            left.heading_block_index == right.heading_block_index
            and self.regions[left.block_index] == self.regions[right.block_index]
        )


def analyze_layout(
    document: DocumentBlocks, structure: DocumentStructure
) -> DocumentLayout:
    """Attach headings to their descendants and keep leaf headings as evidence."""
    hard_starts: set[int] = {
        boundary.before_block_index
        for boundary in structure.boundaries
        if boundary.is_hard
    }
    headings: dict[int, tuple[Block, ...]] = {}
    regions: dict[int, int] = {}
    stack: list[Block] = []
    region: int = 0
    for block in document.blocks:
        index: int = block.block_index
        region += index in hard_starts
        regions[index] = region
        is_heading: bool = isinstance(block.element, (TitleItem, SectionHeaderItem))
        while stack:
            path: tuple[str, ...] = stack[-1].section_path
            if block.section_path[: len(path)] == path and not (
                is_heading and path == block.section_path
            ):
                break
            stack.pop()
        headings[index] = tuple(stack)
        if is_heading:
            stack.append(block)

    # Some OCR headings are form fields with no body. Keep their text in the body.
    attached: set[int] = {
        heading.block_index for path in headings.values() for heading in path
    }
    body: tuple[Block, ...] = tuple(
        block for block in document.blocks if block.block_index not in attached
    )
    return DocumentLayout(
        body, headings, regions, Counter(b.heading_block_index for b in body)
    )


def form_units(
    layout: DocumentLayout, relations: tuple[BlockRelation, ...]
) -> Iterator[Unit]:
    """Start with single blocks and group contiguous, required dependencies."""
    targets: defaultdict[str, set[str]] = defaultdict(set)
    for link in relations:
        if link.required:
            targets[link.source_block_id].add(link.target_block_id)

    active: list[Block] = []
    anchors: set[str] = set()
    for block in layout.body:
        if active:
            previous: Block = active[-1]
            current_targets: set[str] = targets[block.block_id]
            previous_targets: set[str] = targets[previous.block_id]
            # Shared anchors join adjacent members of a local run, such as list
            # items under one introduction. A remote reference cannot join a run.
            connected: bool = (
                previous.block_id in current_targets
                or block.block_id in previous_targets
                or bool(current_targets & previous_targets & anchors)
            )
            if not (connected and layout.same_scope(previous, block)):
                yield tuple(active)
                active.clear()
                anchors.clear()
        if not active:
            anchors.update(
                heading.block_id for heading in layout.headings[block.block_index]
            )
        active.append(block)
        anchors.add(block.block_id)
    if active:
        yield tuple(active)


def _whole_sibling_sections(layout: DocumentLayout, left: Unit, right: Unit) -> bool:
    if left[0].heading_block_index != left[-1].heading_block_index or (
        right[0].heading_block_index != right[-1].heading_block_index
    ):
        return False
    left_size: int = layout.scope_sizes[left[-1].heading_block_index]
    right_size: int = layout.scope_sizes[right[0].heading_block_index]
    if len(left) != left_size or len(right) != right_size:
        return False
    left_path: tuple[Block, ...] = layout.headings[left[-1].block_index]
    right_path: tuple[Block, ...] = layout.headings[right[0].block_index]
    if not left_path or not right_path:
        return False
    match left_path[-1].element, right_path[-1].element:
        case SectionHeaderItem(level=left_level), SectionHeaderItem(level=right_level):
            return left_level == right_level > 1 and left_path[:-1] == right_path[:-1]
        case _:
            return False


def _merge_priority(
    layout: DocumentLayout, left: Unit, right: Unit, evidence: set[frozenset[str]]
) -> int:
    before, after = left[-1], right[0]
    if layout.regions[before.block_index] != layout.regions[after.block_index]:
        return 0
    if layout.same_scope(before, after):
        return 2 if frozenset((before.block_id, after.block_id)) in evidence else 0
    return int(_whole_sibling_sections(layout, left, right))


def merge_short_units(
    required_units: Iterable[Unit],
    layout: DocumentLayout,
    relations: tuple[BlockRelation, ...],
    config: RunConfig,
    measure: Callable[[Unit], int],
) -> list[Unit]:
    """Merge short units with eligible neighbors within the optional budget."""
    units: list[Unit] = list(required_units)
    evidence: set[frozenset[str]] = {
        frozenset((link.source_block_id, link.target_block_id)) for link in relations
    }
    index: int = 0
    while index < len(units):
        best_priority: int = 0
        best_start: int = index
        if measure(units[index]) < config.small_chunk_tokens:
            # A direct link outranks a shared parent. Ties keep the earlier neighbor.
            for start in (index - 1, index):
                if not 0 <= start < len(units) - 1:
                    continue
                left, right = units[start : start + 2]
                priority: int = _merge_priority(layout, left, right, evidence)
                if (
                    priority > best_priority
                    and measure(left + right) <= config.target_tokens
                ):
                    best_start, best_priority = start, priority
        if best_priority:
            units[best_start : best_start + 2] = [
                units[best_start] + units[best_start + 1]
            ]
            index = best_start
        else:
            index += 1
    return units
