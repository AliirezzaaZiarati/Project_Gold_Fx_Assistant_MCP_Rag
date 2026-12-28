#!/usr/bin/env python3
# tests/chunking/test_relations.py — Check Phase 0 dependency evidence.
from __future__ import annotations

from dataclasses import replace

from pytest import fixture, mark

from src.ingestion.chunk_documents import Block, DocumentBlocks, load_documents
from src.ingestion.chunking.boundaries import BoundaryReason, analyze_boundaries
from src.ingestion.chunking.relations import (
    DocumentRelations,
    RelationKind,
    analyze_relations,
)

LineLink = tuple[int, int, RelationKind, bool]


@fixture(scope="module")
def documents() -> dict[str, DocumentBlocks]:
    """Load the same source documents as the CLI."""
    return {doc.source_id: doc for doc in load_documents()}


def _lines(document: DocumentBlocks, analysis: DocumentRelations) -> set[LineLink]:
    locations: dict[str, int] = {
        block.block_id: block.source_lines[0] for block in document.blocks
    }
    return {
        (locations[link.source_block_id], locations[link.target_block_id],
         link.type, link.required)
        for link in analysis.relations
    }


def test_formula_evidence_and_cross_section_review(
    documents: dict[str, DocumentBlocks],
) -> None:
    """Follow an explicit formula number, but keep each example under its heading."""
    article: DocumentBlocks = documents["tgju-rag-006"]
    links: set[LineLink] = _lines(
        article, analyze_relations(article, analyze_boundaries(article))
    )
    assert (37, 35, RelationKind.FORMULA, True) in links
    assert (33, 31, RelationKind.RESULT, True) in links

    formulas: DocumentBlocks = documents["tgju-rag-004"]
    analysis: DocumentRelations = analyze_relations(
        formulas, analyze_boundaries(formulas)
    )
    links = _lines(formulas, analysis)
    assert (61, 55, RelationKind.FORMULA, True) in links
    assert (43, 41, RelationKind.RESULT, True) in links
    for formula, lead in ((68, 66), (78, 76), (87, 85)):
        assert (formula, lead, RelationKind.FORMULA, True) in links
    for example, formula in (
        (40, 38), (50, 48), (57, 55), (63, 61), (70, 68), (80, 78), (89, 87)
    ):
        assert (example, formula, RelationKind.EXAMPLE, True) in links
    assert (51, 50, RelationKind.EXAMPLE, True) in links
    assert (51, 48, RelationKind.EXAMPLE, True) in links
    assert (52, 51, RelationKind.CONTINUATION, True) in links
    assert not any(
        source in {50, 51, 52} and target >= 54 for source, target, _, _ in links
    )
    assert not analysis.review_items


def test_bracelet_references_point_to_the_same_table(
    documents: dict[str, DocumentBlocks],
) -> None:
    """Keep the original example through a change of fee and later list items."""
    doc: DocumentBlocks = documents["tgju-rag-007"]
    analysis: DocumentRelations = analyze_relations(doc, analyze_boundaries(doc))
    links: set[LineLink] = _lines(doc, analysis)
    examples: set[LineLink] = {
        link for link in links
        if link[0] in (109, 140) and link[2] is RelationKind.EXAMPLE
    }
    assert examples == {
        (109, 85, RelationKind.EXAMPLE, True),
        (140, 85, RelationKind.EXAMPLE, True),
    }
    assert (140, 139, RelationKind.LIST_MEMBERSHIP, False) in links
    assert not analysis.review_items


@mark.parametrize(
    ("new_example", "target"),
    [
        ("مثال دوم: یک انگشتر را با اجرت دیگری می‌خریم.", 111),
        ("مثال:", 113),
        ("برای مقایسه، همان مثال را با اجرت دیگری حساب کنید.", 85),
    ],
)
def test_only_a_new_example_changes_the_reference(
    documents: dict[str, DocumentBlocks], new_example: str, target: int
) -> None:
    """Switch to a new worked example, leaving earlier references untouched."""
    doc: DocumentBlocks = documents["tgju-rag-007"]
    blocks: tuple[Block, ...] = tuple(
        replace(block, text=new_example) if block.source_lines[0] == 111 else block
        for block in doc.blocks
    )
    changed: DocumentBlocks = replace(doc, blocks=blocks)
    analysis: DocumentRelations = analyze_relations(
        changed, analyze_boundaries(changed)
    )
    links: set[LineLink] = _lines(changed, analysis)
    assert (109, 85, RelationKind.EXAMPLE, True) in links
    assert {
        line for source, line, kind, required in links
        if source == 140 and kind == RelationKind.EXAMPLE and required
    } == {target}


def test_missing_antecedent_stays_in_review(
    documents: dict[str, DocumentBlocks],
) -> None:
    """A reference before the first example cannot borrow one from another run."""
    doc: DocumentBlocks = documents["tgju-rag-007"]
    reference: Block = replace(doc.blocks[1], text="در مثال‌ بالا این مبلغ کمتر است.")
    changed: DocumentBlocks = replace(
        doc, blocks=(doc.blocks[0], reference, *doc.blocks[2:])
    )
    analysis: DocumentRelations = analyze_relations(
        changed, analyze_boundaries(changed)
    )
    assert [item.source_block_id for item in analysis.review_items] == [
        reference.block_id
    ]
    assert all(
        link.source_block_id != reference.block_id for link in analysis.relations
    )


def test_table_assumptions_faq_and_list_introductions(
    documents: dict[str, DocumentBlocks],
) -> None:
    """Preserve dependencies identified by table, list, and FAQ structure."""
    article: DocumentBlocks = documents["tgju-rag-007"]
    analysis: DocumentRelations = analyze_relations(
        article, analyze_boundaries(article)
    )
    links: set[LineLink] = _lines(article, analysis)
    assert {
        (83, 81, RelationKind.EXAMPLE, True),
        (85, 83, RelationKind.TABLE, True),
        (93, 85, RelationKind.RESULT, True),
        (60, 58, RelationKind.LIST_INTRODUCTION, True),
        (61, 60, RelationKind.LIST_MEMBERSHIP, False),
        (148, 146, RelationKind.ANSWER, True),
        (152, 150, RelationKind.ANSWER, True),
        (156, 154, RelationKind.ANSWER, True),
        (77, 75, RelationKind.EXPLANATION, True),
    } <= links
    assert not any(25 in (source, target) for source, target, _, _ in links)


def test_ocr_continuation_preserves_hard_boundary(
    documents: dict[str, DocumentBlocks],
) -> None:
    """Link the two lettered clauses without changing the OCR page boundary."""
    notice: DocumentBlocks = documents["estjt-rag-008"]
    structure = analyze_boundaries(notice)
    (boundary,) = (
        item for item in structure.boundaries if BoundaryReason.OCR_PAGE in item.reasons
    )
    analysis: DocumentRelations = analyze_relations(notice, structure)
    assert boundary.is_hard
    assert (75, 51, RelationKind.CONTINUATION, False) in _lines(notice, analysis)
    assert not analysis.review_items


def test_ambiguous_rate_reference_records_review(
    documents: dict[str, DocumentBlocks],
) -> None:
    """Keep a rate reference unresolved when two percentages match."""
    article: DocumentBlocks = documents["tgju-rag-007"]
    original: Block = next(b for b in article.blocks if b.source_lines[0] == 75)
    # The source can use both Persian digits and the Persian percent symbol.
    text: str = "نرخ‌ها ممکن است ۵٪ یا ۱۰ درصد باشند."  # noqa: RUF001
    changed: Block = replace(original, text=text)
    blocks: tuple[Block, ...] = tuple(
        changed if block is original else block for block in article.blocks
    )
    article = replace(article, blocks=blocks)
    analysis: DocumentRelations = analyze_relations(
        article, analyze_boundaries(article)
    )
    assert (77, 75, RelationKind.EXPLANATION, True) not in _lines(article, analysis)
    reference: Block = next(b for b in blocks if b.source_lines[0] == 77)
    assert any(
        item.source_block_id == reference.block_id for item in analysis.review_items
    )


def test_relations_are_stable_within_each_document(
    documents: dict[str, DocumentBlocks],
) -> None:
    """Check deterministic output, document ownership, and real incomplete content."""
    for document in documents.values():
        structure = analyze_boundaries(document)
        analysis: DocumentRelations = analyze_relations(document, structure)
        by_id: dict[str, Block] = {block.block_id: block for block in document.blocks}
        assert analysis == analyze_relations(document, structure)
        for relation in analysis.relations:
            assert relation.source_block_id in by_id
            assert relation.target_block_id in by_id
            assert relation.source_block_id != relation.target_block_id
            assert relation.reason
        for item in analysis.review_items:
            assert item.source_block_id in by_id
            assert item.candidate_block_id is None or item.candidate_block_id in by_id
    incomplete: DocumentBlocks = documents["estjt-rag-002"]
    assert not analyze_relations(
        incomplete, analyze_boundaries(incomplete)
    ).review_items
