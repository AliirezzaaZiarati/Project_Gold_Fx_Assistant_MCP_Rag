"""Recover document structure from verified Docling items without rewriting evidence."""
from __future__ import annotations

from collections.abc import Iterator
from re import compile, fullmatch, search

from docling_core.types.doc import (
    DocItemLabel,
    ListItem,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)

from .relations import FORMULA_HEADING

NUMBERED_ITEM = compile(r"(?<!\S)(\d{1,3})[.)]\s+")


def _looks_like_heading(text: str) -> bool:
    """Require a short label, excluding sentences, contact fields and formulas."""
    return (
        len(text.split()) <= 10
        and any(char.isalpha() for char in text)
        and not search(r"[.؟?!،؛:=…]|\d{5,}", text)
        and not search(r"(?:^|\s)(?:است|هستند|نیست|بود|شد|دارد|دارند|ن?می‌\S+)$", text)
    )


def needs_layout_recovery(table: TableItem, *, only_table: bool) -> bool:
    """Keep normal tables, including standalone prose cells in larger documents."""
    if table.data.num_cols != 1 or table.data.num_rows < 2:
        return False
    grid = table.data.grid
    if grid[0][0].text.strip():
        return False
    return only_table or len(grid) > 2 or _looks_like_heading(grid[1][0].text)


def table_row_lines(
    item: TableItem, source_lines: tuple[int, int], location: str
) -> tuple[int, ...]:
    """Validate row provenance before either projecting a list or keeping a table."""
    meta = item.meta.get_custom_part() if item.meta is not None else {}
    rows = meta.get("goldfx__row_lines")
    if (
        not isinstance(rows, list)
        or len(rows) != item.data.num_rows
        or any(
            type(line) is not int or not source_lines[0] <= line <= source_lines[1]
            for line in rows
        )
        or sorted(set(rows)) != rows
    ):
        raise ValueError(f"Invalid table row locations for {location}")
    return tuple(rows)


def _cell_parts(text: str) -> Iterator[tuple[int, str, str | None]]:
    """Split an embedded list only when its markers form a complete 1..n run."""
    markers = list(NUMBERED_ITEM.finditer(text))
    if len(markers) < 2 or any(
        int(marker[1]) != index for index, marker in enumerate(markers, 1)
    ):
        yield 0, text, None
        return

    intro = text[:markers[0].start()].rstrip()
    if intro:
        yield 0, intro, None
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        value = text[marker.end():end].rstrip()
        if not value:
            raise ValueError("Empty numbered item inside a layout table")
        yield marker.end(), value, marker[0].strip()


def layout_items(
    table: TableItem, source_lines: tuple[int, int], linearized: str, *, only_table: bool
) -> Iterator[TextItem]:
    """Read an unlabelled single column as rows, retaining the original table ref."""
    if table.meta is None:
        raise ValueError(f"{table.self_ref}: missing table metadata")
    rows = table_row_lines(table, source_lines, table.self_ref)
    cells = [row[0].text for row in table.data.grid]
    cursor = 0
    for index, cell in enumerate(cells[1:], 1):
        if not cell:
            continue
        # Adjacent Markdown tables can become one grid with an empty heading
        # and a second alignment rule embedded among the content rows.
        if (
            1 < index < len(cells) - 1
            and not cells[index - 1]
            and fullmatch(r":?-{3,}:?", cell)
        ):
            continue
        offset = linearized.find(cell, cursor)
        if offset < 0:
            raise ValueError(f"{table.self_ref}: cannot locate row {rows[index]}")
        cursor = offset + len(cell)
        # A document wrapped in a single cell can contain a title and checklist.
        if only_table and len(cells) == 2:
            parts = _cell_parts(cell)
        else:
            parts = iter([(0, cell, "-")])
        for start, text, marker in parts:
            meta = table.meta.model_copy(deep=True)
            meta.set_custom_field("goldfx", "lines", [rows[index], rows[index]])
            meta.set_custom_field("goldfx", "table_offset", offset + start)
            if "=" in text:
                meta.set_custom_field("goldfx", "content_kind", "formula")
            if marker is None:
                yield TextItem(
                    self_ref=table.self_ref, label=DocItemLabel.TEXT,
                    text=text, orig=text, meta=meta,
                )
            else:
                yield ListItem(
                    self_ref=table.self_ref, text=text, orig=text, meta=meta,
                    marker=marker, enumerated=marker != "-",
                )
    if not cursor:
        raise ValueError(f"{table.self_ref}: layout table has no content")


def recover_sections(items: list[TextItem | TableItem], root: str) -> None:
    """Recover a titleless prefix. Leave malformed or later missing paths to validation."""
    path = root
    for index, item in enumerate(items):
        if item.meta is None or item.meta.get_custom_part().get("goldfx__section_path") != []:
            break
        meta = item.meta.model_copy(deep=True)
        first_line = index == 0 and len(items) > 1
        between_lists = (
            0 < index < len(items) - 1
            and isinstance(items[index - 1], ListItem)
            and isinstance(items[index + 1], ListItem)
        )
        if (
            isinstance(item, TextItem)
            and item.label == DocItemLabel.TEXT
            and (first_line or between_lists)
            and _looks_like_heading(item.text)
        ):
            path = item.text
            items[index] = SectionHeaderItem(
                self_ref=item.self_ref, text=item.text, orig=item.orig, level=1, meta=meta
            )
        else:
            items[index] = item.model_copy(update={"meta": meta})
        meta.set_custom_field("goldfx", "section_path", [path])


def recover_formula_headings(items: list[TextItem | TableItem]) -> None:
    """Recover a numbered formula label immediately followed by its equation."""
    scope_keys = ("goldfx__section_path", "goldfx__page", "goldfx__image")
    formula_scope: tuple[object, ...] | None = None
    formula_title: str = ""
    for index, item in enumerate(items):
        fields = item.meta.get_custom_part()
        path = fields.get("goldfx__section_path")
        scope = tuple(fields.get(key) for key in scope_keys)
        if scope != formula_scope or isinstance(item, (TitleItem, SectionHeaderItem)):
            formula_scope = None
        if not isinstance(path, list) or not path:
            continue

        promoted = False
        if (
            isinstance(item, TextItem)
            and item.label is DocItemLabel.TEXT
            and fields.get("goldfx__content_kind") != "formula"
            and FORMULA_HEADING.fullmatch(item.text) is not None
            and index + 1 < len(items)
        ):
            following = items[index + 1].meta.get_custom_part()
            if (
                following.get("goldfx__content_kind") == "formula"
                and tuple(following.get(key) for key in scope_keys) == scope
            ):
                formula_title = item.text
                formula_scope = scope
                promoted = True

        if formula_scope is not None:
            meta = item.meta.model_copy(deep=True)
            meta.set_custom_field("goldfx", "section_path", [*path, formula_title])
            if promoted:
                items[index] = SectionHeaderItem(
                    self_ref=item.self_ref, text=item.text, orig=item.orig,
                    level=len(path), meta=meta,
                )
            else:
                items[index] = item.model_copy(update={"meta": meta})
