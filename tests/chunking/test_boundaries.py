#!/usr/bin/env python3
# tests/chunking/test_boundaries.py — Verify source structure in the Phase 0 sample.
from __future__ import annotations

from pytest import fixture

from src.ingestion.chunk_documents import DocumentBlocks, load_documents
from src.ingestion.chunking.boundaries import (
    BoundaryReason,
    GroupKind,
    analyze_boundaries,
)


@fixture(scope="module")
def sample() -> dict[str, DocumentBlocks]:
    """Load the same approved documents that the CLI analyzes."""
    return {document.source_id: document for document in load_documents()}


def test_tgju_boundaries_and_groups(sample: dict[str, DocumentBlocks]) -> None:
    """Keep FAQ questions independent and leave tables available for context."""
    document: DocumentBlocks = sample["tgju-rag-007"]
    structure = analyze_boundaries(document)
    by_line = {
        document.blocks[boundary.before_block_index - 1].source_lines[0]: boundary
        for boundary in structure.boundaries
    }
    group_lines = {
        (
            group.kind,
            tuple(document.blocks[i - 1].source_lines[0] for i in group.block_indices),
        )
        for group in structure.groups
    }

    assert by_line[79].is_hard
    assert by_line[79].reasons == (BoundaryReason.MAIN_SECTION,)
    assert by_line[56].reasons == by_line[67].reasons == (BoundaryReason.SUBSECTION,)
    assert not by_line[56].is_hard and not by_line[67].is_hard
    for heading, answer in ((146, 148), (150, 152), (154, 156)):
        assert by_line[heading].is_hard
        assert BoundaryReason.FAQ_QUESTION in by_line[heading].reasons
        assert (GroupKind.FAQ_QUESTION, (heading, answer)) in group_lines
    assert (GroupKind.LIST, (60, 61)) in group_lines
    assert (GroupKind.TABLE, (25,)) in group_lines
    assert (GroupKind.TABLE, (85,)) in group_lines
    assert 85 not in by_line


def test_ocr_page_break_within_section(sample: dict[str, DocumentBlocks]) -> None:
    """Keep pages separate even when both pages share the same heading."""
    document: DocumentBlocks = sample["estjt-rag-008"]
    structure = analyze_boundaries(document)
    page_boundaries = [
        boundary
        for boundary in structure.boundaries
        if BoundaryReason.OCR_PAGE in boundary.reasons
    ]
    assert len(page_boundaries) == 1
    (boundary,) = page_boundaries
    assert boundary.is_hard
    before = document.blocks[boundary.before_block_index - 2]
    after = document.blocks[boundary.before_block_index - 1]
    assert before.section_index == after.section_index
    assert after.source_lines[0] == 75
