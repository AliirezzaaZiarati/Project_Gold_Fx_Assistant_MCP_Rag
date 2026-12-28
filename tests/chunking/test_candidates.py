#!/usr/bin/env python3
# tests/chunking/test_candidates.py — Verify packing, provenance, and split budgets.
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from json import loads
from sys import argv

from pytest import CaptureFixture, MonkeyPatch, fixture, mark

from src.ingestion.chunk_documents import Block, DocumentBlocks, load_documents, main
from src.ingestion.chunking.boundaries import (
    DocumentStructure,
    GroupKind,
    analyze_boundaries,
)
from src.ingestion.chunking.candidates import (
    ChunkCandidate,
    SourceSpan,
    build_candidates,
)
from src.ingestion.chunking.config import RunConfig, load_config
from src.ingestion.chunking.contract_v1 import SourceElement
from src.ingestion.chunking.relations import (
    BlockRelation,
    DocumentRelations,
    RelationKind,
    analyze_relations,
)
from src.ingestion.chunking.sentences import sentence_ends


@fixture(scope="module")
def sample() -> dict[str, DocumentBlocks]:
    """Load the real sample without requiring a Hugging Face cache for the tests."""
    return {doc.source_id: doc for doc in load_documents()}


def _words(text: str, *, add_special_tokens: bool) -> int:
    return len(text.split()) + (2 if add_special_tokens else 0)


def _budget(limit: int, *, target: int, small: int, overlap: int) -> RunConfig:
    return load_config().model_copy(
        update={
            "max_tokens": limit,
            "target_tokens": target,
            "small_chunk_tokens": small,
            "overlap_tokens": overlap,
        }
    )


def _body(candidate: ChunkCandidate) -> tuple[SourceSpan, ...]:
    return tuple(span for span in candidate.spans if span.role == "body")


def test_sample_preserves_source_elements_and_boundaries(
    sample: dict[str, DocumentBlocks],
) -> None:
    """Cover all original elements and keep tables, formulas, and FAQ intact."""
    config: RunConfig = load_config()
    protected: Counter[str] = Counter()
    element_count: int = 0
    faq_count: int = 0
    for document in sample.values():
        structure: DocumentStructure = analyze_boundaries(document)
        analysis: DocumentRelations = analyze_relations(document, structure)
        candidates: tuple[ChunkCandidate, ...] = build_candidates(
            document, structure, analysis, config, _words
        )
        referenced: set[str] = set()
        body_indices: list[int] = []
        for candidate in candidates:
            indices: list[int] = [span.block.block_index for span in _body(candidate)]
            body_indices.extend(indices)
            assert isinstance(candidate.text, str) and candidate.text.strip()
            assert candidate.token_count <= config.max_tokens
            assert not candidate.review_reasons
            assert all(
                not min(indices) < boundary.before_block_index <= max(indices)
                for boundary in structure.boundaries
                if boundary.is_hard
            )
            for span, element in zip(
                candidate.spans, candidate.source_elements, strict=True
            ):
                assert isinstance(element, SourceElement)
                assert (element.start_char, element.end_char) == (span.start, span.end)
                assert element.role == span.role
                referenced.add(element.block_id)
                if element.role == "body" and element.content_kind in (
                    "formula",
                    "table",
                ):
                    protected[element.content_kind] += 1
                    assert (span.start, span.end) == (0, len(span.block.text))
        assert body_indices == sorted(set(body_indices))
        assert referenced == {block.block_id for block in document.blocks}
        element_count += len(referenced)
        for group in structure.groups:
            if group.kind is GroupKind.FAQ_QUESTION:
                question, answer = group.block_indices
                faq_count += 1
                assert any(
                    {question, answer}
                    <= {span.block.block_index for span in candidate.spans}
                    for candidate in candidates
                )
        if document.source_id == "estjt-rag-002":
            items: list[SourceElement] = [
                element
                for candidate in candidates
                for element in candidate.source_elements
                if isinstance(element, SourceElement)
                and element.content_kind == "list_item"
            ]
            assert len(items) == 13
            assert [
                (item.list_marker, item.incomplete) for item in items if item.incomplete
            ] == [("7.", True)]
    assert (element_count, faq_count, protected) == (
        234,
        3,
        {"formula": 23, "table": 2},
    )


def test_candidate_cli_preserves_bracelet_and_remote_links(
    capsys: CaptureFixture[str], monkeypatch: MonkeyPatch
) -> None:
    """Expose the local example and its remote dependents through the CLI."""
    monkeypatch.setattr(
        "src.ingestion.chunk_documents._load_token_counter", lambda _: _words
    )
    monkeypatch.setattr("sys.argv", [argv[0], "--preview-chunks", "tgju-rag-007"])
    assert main() == 0
    (document,) = loads(capsys.readouterr().out)["documents"]
    locations: dict[str, int] = {}
    for candidate in document["candidates"]:
        body_lines: list[int] = []
        for element in candidate["source_elements"]:
            line: int = element["source_lines"][0]
            locations[element["block_id"]] = line
            if element["role"] == "body":
                body_lines.append(line)
        if 85 in body_lines:
            assert body_lines == [81, 83, 85, 93]
            assert candidate["status"] == "ready"
            assert not candidate["continuation"]
    assert {
        (locations[link["source_block_id"]], locations[link["target_block_id"]])
        for link in document["block_relations"]
        if link["type"] == "example" and link["required"]
    } >= {(109, 85), (140, 85)}


def test_optional_merge_uses_only_evidence_and_prefers_the_previous_neighbor(
    sample: dict[str, DocumentBlocks],
) -> None:
    """Use local evidence and resolve equal eligible choices in document order."""
    doc: DocumentBlocks = sample["estjt-rag-040"]
    title, left, short, right = doc.blocks[:4]
    title = replace(title, text="عنوان")
    left = replace(left, text="یک دو سه چهار پنج شش هفت.")
    right = replace(right, text="هشت نه ده یازده دوازده سیزده چهارده.")
    short = replace(short, text="نمونه.")
    doc = replace(doc, blocks=(title, left, short, right))
    structure: DocumentStructure = analyze_boundaries(doc)
    config: RunConfig = _budget(16, target=12, small=6, overlap=0)
    links: tuple[BlockRelation, ...] = tuple(
        BlockRelation(
            short.block_id, block.block_id, RelationKind.EXPLANATION, False, "test"
        )
        for block in (left, right)
    )
    merged: tuple[ChunkCandidate, ...] = build_candidates(
        doc, structure, DocumentRelations(links, ()), config, _words
    )
    assert [candidate.text for candidate in merged] == [
        f"{left.text}\n\n{short.text}",
        right.text,
    ]

    # A required reference across an unrelated paragraph creates no local merge.
    distant = BlockRelation(
        right.block_id, left.block_id, RelationKind.EXPLANATION, True, "test"
    )
    separate: tuple[ChunkCandidate, ...] = build_candidates(
        doc, structure, DocumentRelations((distant,), ()), config, _words
    )
    assert [candidate.text for candidate in separate] == [
        left.text,
        short.text,
        right.text,
    ]


@mark.parametrize("extra_paragraph", [False, True])
def test_optional_subsection_merge_requires_both_complete_subsections(
    sample: dict[str, DocumentBlocks],
    extra_paragraph: bool,
) -> None:
    """Require both bodies and headings to fit in a sibling merge."""
    doc: DocumentBlocks = sample["tgju-rag-007"]
    title, parent, first, left, extra, second, right = (
        doc.blocks[index - 1] for index in (1, 12, 21, 25, 26, 27, 28)
    )
    middle: tuple[Block, ...] = (extra,) if extra_paragraph else ()
    doc = replace(doc, blocks=(title, parent, first, left, *middle, second, right))
    candidates: tuple[ChunkCandidate, ...] = build_candidates(
        doc, analyze_boundaries(doc), DocumentRelations((), ()), load_config(), _words
    )
    if extra_paragraph:
        assert [candidate.text for candidate in candidates] == [
            left.text,
            extra.text,
            right.text,
        ]
    else:
        (candidate,) = candidates
        assert candidate.text == f"{left.text}\n\n{right.text}"
        assert candidate.embedding_text.index(
            first.text
        ) < candidate.embedding_text.index(left.text)
        assert candidate.embedding_text.index(
            second.text, candidate.embedding_text.index(left.text)
        ) < (candidate.embedding_text.index(right.text))


@mark.parametrize(("limit", "repeated_sentences"), [(7, 0), (11, 1), (15, 2)])
def test_sentence_split_preserves_offsets_and_fits_overlap(
    sample: dict[str, DocumentBlocks],
    limit: int,
    repeated_sentences: int,
) -> None:
    """Reconstruct a split paragraph and check eligible sentence suffixes."""
    doc: DocumentBlocks = sample["estjt-rag-040"]
    title, original = doc.blocks[:2]
    text: str = " ".join(f"این جمله شماره {number}." for number in range(1, 5))
    block: Block = replace(original, text=text)
    doc = replace(doc, blocks=(replace(title, text="عنوان"), block))
    config: RunConfig = _budget(
        limit, target=limit, small=1, overlap=8 if limit > 8 else 4
    )
    candidates: tuple[ChunkCandidate, ...] = build_candidates(
        doc, analyze_boundaries(doc), DocumentRelations((), ()), config, _words
    )
    assert len(candidates) > 1
    assert "".join(candidate.text for candidate in candidates) == text
    next_start: int = 0
    for index, candidate in enumerate(candidates):
        (span,) = _body(candidate)
        assert span.start == next_start
        next_start = span.end
        assert not candidate.review_reasons
        assert candidate.token_count == _words(
            candidate.embedding_text, add_special_tokens=True
        )
        assert candidate.token_count <= limit
        if index == 0:
            assert candidate.continuation is None
            continue
        link = candidate.continuation
        assert link is not None and link.previous_candidate == index
        assert link.overlap_tokens == repeated_sentences * 4
        if repeated_sentences:
            (overlap,) = (span for span in candidate.spans if span.role == "overlap")
            assert candidates[index - 1].text.endswith(overlap.text)
            assert overlap.end == span.start
        else:
            assert link.reason and "fits alongside" in link.reason


@mark.parametrize("fits", [True, False])
def test_large_table_stays_whole_or_goes_to_review(
    sample: dict[str, DocumentBlocks],
    fits: bool,
) -> None:
    """Keep a table whole at either side of the budget threshold."""
    doc: DocumentBlocks = sample["tgju-rag-007"]
    structure: DocumentStructure = analyze_boundaries(doc)
    analysis: DocumentRelations = analyze_relations(doc, structure)
    title, heading, intro, assumptions, table, result = (
        doc.blocks[index - 1] for index in (1, 33, 34, 35, 36, 37)
    )
    doc = replace(doc, blocks=(title, heading, intro, assumptions, table, result))
    ids: set[str] = {block.block_id for block in doc.blocks}
    analysis = DocumentRelations(
        tuple(
            link
            for link in analysis.relations
            if {link.source_block_id, link.target_block_id} <= ids
        ),
        (),
    )
    limit: int = _words(
        f"{title.text}\n\n{heading.text}\n\n{table.text}", add_special_tokens=True
    )
    limit -= not fits
    candidates: tuple[ChunkCandidate, ...] = build_candidates(
        doc,
        analyze_boundaries(doc),
        analysis,
        _budget(limit, target=limit, small=1, overlap=0),
        _words,
    )
    (table_candidate,) = (
        candidate for candidate in candidates if candidate.text == table.text
    )
    (span,) = _body(table_candidate)
    assert (span.block, span.start, span.end) == (table, 0, len(table.text))
    assert table_candidate.continuation is not None
    if fits:
        assert (
            table_candidate.token_count == limit and not table_candidate.review_reasons
        )
    else:
        assert table_candidate.token_count > limit
        assert "table with its headings" in table_candidate.review_reasons[0]


def test_split_list_repeats_its_introduction_as_context(
    sample: dict[str, DocumentBlocks],
) -> None:
    """Keep list markers and repeat required context outside the overlap budget."""
    doc: DocumentBlocks = sample["estjt-rag-005"]
    title, heading, intro, first, second = (
        doc.blocks[index - 1] for index in (1, 11, 17, 18, 19)
    )
    intro = replace(intro, text="این فهرست معرفی است.")
    first = replace(first, text="مدرک اول لازم است.")
    second = replace(second, text="مدرک دوم لازم است.")
    doc = replace(
        doc,
        blocks=(
            replace(title, text="فرم"),
            replace(heading, text="مدارک"),
            intro,
            first,
            second,
        ),
    )
    relations: tuple[BlockRelation, ...] = tuple(
        BlockRelation(
            item.block_id, intro.block_id, RelationKind.LIST_INTRODUCTION, True, "test"
        )
        for item in (first, second)
    )
    initial, continuation = build_candidates(
        doc,
        analyze_boundaries(doc),
        DocumentRelations(relations, ()),
        _budget(13, target=13, small=1, overlap=5),
        _words,
    )
    assert initial.text.endswith(f"1. {first.text}")
    assert continuation.text == f"2. {second.text}"
    assert [
        (span.block, span.role) for span in continuation.spans if span.block is intro
    ] == [(intro, "context")]
    assert continuation.continuation is not None
    assert continuation.continuation.overlap_tokens == 0
    assert continuation.token_count == 13


def test_single_oversized_sentence_is_not_truncated(
    sample: dict[str, DocumentBlocks],
) -> None:
    """Send an indivisible long sentence to review with its full source span."""
    doc: DocumentBlocks = sample["estjt-rag-040"]
    title, original = doc.blocks[:2]
    block: Block = replace(original, text="قیمت استعلام شده به صورت فرضی محاسبه می‌شود.")
    doc = replace(doc, blocks=(replace(title, text="عنوان"), block))
    (candidate,) = build_candidates(
        doc,
        analyze_boundaries(doc),
        DocumentRelations((), ()),
        _budget(7, target=7, small=1, overlap=4),
        _words,
    )
    assert _body(candidate) == (SourceSpan.whole(block),)
    assert candidate.text == block.text
    assert "sentence" in candidate.review_reasons[0]


def test_dependent_paragraph_tries_a_sentence_cut_before_dropping_overlap(
    sample: dict[str, DocumentBlocks],
) -> None:
    """Reserve overlap even when the next whole paragraph fits by itself."""
    doc: DocumentBlocks = sample["estjt-rag-040"]
    title, first, second = doc.blocks[:3]
    first = replace(first, text="این جمله اول است.")
    second = replace(second, text="این جمله دوم است. این جمله سوم است.")
    doc = replace(doc, blocks=(replace(title, text="عنوان"), first, second))
    link = BlockRelation(
        second.block_id, first.block_id, RelationKind.CONTINUATION, True, "test"
    )
    initial, middle, final = build_candidates(
        doc,
        analyze_boundaries(doc),
        DocumentRelations((link,), ()),
        _budget(11, target=11, small=1, overlap=4),
        _words,
    )
    assert initial.text == first.text
    assert middle.text + final.text == second.text
    assert middle.continuation is not None and middle.continuation.overlap_tokens == 4
    assert final.continuation is not None and final.continuation.overlap_tokens == 4


def test_sentence_boundaries_protect_numbers_and_identifiers() -> None:
    """Treat decimals, dates, codes and a parenthetical statement as indivisible."""
    first: str = "وزن ۴.۶۰۸ گرم، تاریخ ۱۴۰۵.۰۴.۰۳ و کد ST-4.20/00 ثبت شد. "
    second: str = "۱. وزن ۳. ۱۴ گرم است (عدد فرضی. از ترازو بخوانید). "
    third: str = "فروشنده گفت «از ترازو بخوانید.» و نمونه را ثبت کرد. "
    last: str = "مبلغ چقدر است؟"
    assert sentence_ends(first + second + third + last) == (
        len(first),
        len(first + second),
        len(first + second + third),
        len(first + second + third + last),
    )
