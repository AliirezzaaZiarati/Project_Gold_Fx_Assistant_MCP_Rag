"""Verify layout recovery across Docling conversion, chunk input and citations."""
from __future__ import annotations

from hashlib import sha256

from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter
from docling_core.types.doc import DoclingDocument, ListItem, SectionHeaderItem, TableItem
from pytest import fixture, raises

from src.ingestion.chunk_documents import Block, _extract_blocks
from src.ingestion.chunking.config import load_config
from src.ingestion.clean_sources import NORMALIZATION_VERSION
from src.ingestion.cleaning.pipeline import clean_document
from src.ingestion.cleaning.prepare import Source


@fixture(scope="module")
def converter() -> DocumentConverter:
    return DocumentConverter(allowed_formats=[InputFormat.MD])


def _read(converter: DocumentConverter, body: str) -> tuple[DoclingDocument, tuple[Block, ...]]:
    source = Source("unseen-document", {}, body.splitlines(), 1, {})
    data = clean_document(source, None, converter, NORMALIZATION_VERSION, lambda _: None)
    document = DoclingDocument.model_validate_json(data)
    blocks = _extract_blocks(document, sha256(data.encode()).hexdigest(), load_config().contract)
    return document, blocks


def test_adjacent_layout_tables_keep_only_real_rows(converter: DocumentConverter) -> None:
    doc, blocks = _read(
        converter,
        "# فرم‌ها\n\n|  |\n| --- |\n| **فرم تمدید** |\n|  |\n| --- |\n| فرم صدور |",
    )
    assert [b.text for b in blocks[1:]] == ["فرم تمدید", "فرم صدور"]
    assert [b.source_lines for b in blocks[1:]] == [(5, 5), (8, 8)]
    assert all(isinstance(b.element, ListItem) for b in blocks[1:])
    assert len({b.block_id for b in blocks}) == len(blocks)
    # A bad line map must still be rejected when a table becomes a list.
    doc.tables[0].meta.set_custom_field("goldfx", "row_lines", [3, 5])
    with raises(ValueError, match="Invalid table row locations"):
        _extract_blocks(doc, "0" * 64, load_config().contract)


def test_title_and_second_list_have_independent_paths(converter: DocumentConverter) -> None:
    _, blocks = _read(
        converter,
        "**مدارک فروشنده**\n\n1. کارت ملی\n\n**مدارک خریدار**\n\n1. شناسنامه",
    )
    assert isinstance(blocks[0].element, SectionHeaderItem)
    assert isinstance(blocks[2].element, SectionHeaderItem)
    assert blocks[1].section_index != blocks[3].section_index
    assert blocks[1].section_path == ("مدارک فروشنده",)
    assert blocks[3].section_path == ("مدارک خریدار",)
    assert blocks[2].source_lines == (5, 5)


def test_table_only_checklist_retains_exact_cell_spans(converter: DocumentConverter) -> None:
    doc, blocks = _read(
        converter,
        "| |\n| --- |\n| **مدارک صدور کارت** 1. عکس 4×3 2. پرداخت 15.000.000 ریال |",
    )
    assert len(blocks) == 3
    assert isinstance(blocks[0].element, SectionHeaderItem)
    assert [b.element.marker for b in blocks[1:]] == ["۱.", "۲."]
    assert blocks[1].text == "عکس ۴×۳"
    assert blocks[2].text == "پرداخت ۱۵.۰۰۰.۰۰۰ ریال"
    table = doc.tables[0]
    original = table.meta.get_custom_part()["goldfx__linearized"]
    for block in blocks:
        span = block.as_source_element()
        assert span.element_ref == table.self_ref
        assert span.source_lines == (3, 3)
        assert original[span.start_char:span.end_char] == block.text
    part = blocks[-1].as_source_element(start_char=2, end_char=6)
    assert original[part.start_char:part.end_char] == blocks[-1].text[2:6]


def test_body_sentence_and_real_tables_keep_their_roles(converter: DocumentConverter) -> None:
    _, blocks = _read(
        converter,
        "این مدرک لازم است.\n\n1. تصویر مدرک\n\n"
        "|  |\n| --- |\n| این توضیح یک جمله است. |\n\n"
        "| نوع | تعداد |\n| --- | --- |\n| کارت | ۲ |",
    )
    assert not isinstance(blocks[0].element, SectionHeaderItem)
    assert all(isinstance(b.element, TableItem) for b in blocks[-2:])
    assert "تعداد" in blocks[-1].text
    assert "۲" in blocks[-1].text


def test_numbered_formula_labels_have_their_own_sections(converter: DocumentConverter) -> None:
    doc, blocks = _read(
        converter,
        "# محاسبه\n\n**فرمول 1: نخست**\n\nالف = ۲\n\n"
        "**فرمول 2. دوم**\n\nب = ۳\n\nبرای محاسبه از فرمول ۱ استفاده کنید.\n\n"
        "## بخش مستقل\n\nمثال عددی",
    )
    assert [b.source_lines[0] for b in blocks if isinstance(b.element, SectionHeaderItem)] == [
        3, 7, 13
    ]
    assert blocks[2].section_path == ("محاسبه", "فرمول ۱: نخست")
    assert blocks[4].section_path == blocks[5].section_path == ("محاسبه", "فرمول ۲. دوم")
    assert blocks[7].section_path == ("محاسبه", "بخش مستقل")
    assert blocks[1].element.self_ref == doc.texts[1].self_ref
    assert blocks[1].text == doc.texts[1].text
    assert not isinstance(doc.texts[1], SectionHeaderItem)
