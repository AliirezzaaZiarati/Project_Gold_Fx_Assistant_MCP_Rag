#!/usr/bin/env python3
# src/ingestion/cleaning/prepare.py — Keep source coordinates before Markdown parsing.
from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from re import compile, fullmatch, match, sub
from typing import Final, TypedDict

from yaml import safe_load

from src.ingestion.crawlers.common import sha256_text

from .normalize import format_math, normalize_text, protected_values

IMAGE: Final = compile(r"<!--\s*image:\s*([\w.-]+)\s*-->")
NUMBERED: Final = compile(r"^(\d{1,4})[.)-](?!\d)\s*(.+)")
LINK: Final = compile(r"!?\[([^\]]*)\]\(https?://[^)]+\)")
BYLINE: Final = compile(r"منبع\s*:\s*(.+)")
LABEL: Final = compile(r"^(?:#{1,6} |[-*+] |\d+\. )")
FIELDS: Final = (
    "source_id",
    "source_uri",
    "canonical_url",
    "retrieved_at",
    "content_hash",
    "source_type",
    "publisher",
    "language",
)
Meta = dict[str, str | None]
ReviewRow = tuple[int, int] | tuple[int, int, str]


class Review(TypedDict, total=False):
    """Describe reviewed spans for one specific OCR revision."""

    content_hash: str
    pages: dict[str, list[ReviewRow]]
    replace: dict[str, str]


@dataclass(slots=True)
class Source:
    """Keep immutable input lines separate from the prepared document."""

    name: str
    meta: Meta
    lines: list[str]
    first: int
    images: dict[int, str]
    attribution: str = ""


@dataclass(slots=True)
class Block:
    """Track inclusive, one-based source lines across Markdown repairs."""

    text: str
    start: int
    end: int
    image: str = ""
    duplicates: list[tuple[int, int]] = field(default_factory=list)
    similar_to: int | None = None

    @property
    def content(self) -> str:
        """Return text excluding the heading or list prefix."""
        return LABEL.sub("", self.text, count=1)


def read_source(name: str, raw: str, registered: Mapping[str, str]) -> Source:
    """Validate permissions, identity and the crawler's body checksum."""
    parts: list[str] = raw.split("---\n", 2)
    if len(parts) != 3 or parts[0] or not parts[2].strip():
        raise ValueError("Missing YAML header or empty Markdown")
    _, front, body = parts
    meta: Meta = safe_load(front)
    if not isinstance(meta, dict) or not all(meta.get(key) for key in FIELDS):
        raise ValueError("Missing required source metadata")
    if (
        registered.get("purpose") != "rag"
        or registered.get("permission_status") != "approved"
        or meta.get("permission_status") != "approved"
    ):
        raise ValueError("Not registered and approved for RAG")
    if (
        meta["source_id"] != name
        or meta["source_uri"] != registered.get("url")
        or meta["source_type"] != registered.get("content_type")
    ):
        raise ValueError("Metadata does not match the source register")
    datetime.fromisoformat(str(meta["retrieved_at"]))
    if sha256_text(body.strip() + "\n") != meta["content_hash"]:
        raise ValueError("Body differs from the crawler content_hash")
    lines: list[str] = raw.splitlines()
    first: int = front.count("\n") + 3
    images: dict[int, str] = {
        n: found[1]
        for n, line in enumerate(lines, 1)
        if n >= first and (found := IMAGE.fullmatch(line.strip()))
    }
    if meta.get("ocr_status") not in {"done", "not_needed"}:
        raise ValueError("OCR pending or invalid")
    if meta.get("ocr_status") == "done" and not images:
        raise ValueError("Missing OCR page boundaries")
    return Source(name, meta, lines, first, images)


def load_reviews() -> dict[str, Review]:
    """Load only the corrections verified against the source scans."""
    path: Path = Path(__file__).with_name("reviewed_ocr.yaml")
    return safe_load(path.read_text(encoding="utf-8"))


def _reviewed_blocks(source: Source, review: Review) -> Iterator[Block]:
    # The reviewed lines use the original 17-line YAML header. Header updates
    # may shift the body, but the body itself must match the reviewed hash.
    if review["content_hash"] != source.meta["content_hash"]:
        raise ValueError("OCR revision changed. Review the new scan before reuse")
    offset: int = source.first - 18
    if tuple(review["pages"]) != tuple(source.images.values()):
        raise ValueError("Page sequence differs from reviewed scan")
    for number in range(source.first, min(source.images)):
        line: str = source.lines[number - 1].strip()
        if line:
            yield Block(line, number, number)
    for image, rows in review["pages"].items():
        for row in rows:
            start: int = row[0] + offset
            end: int = row[1] + offset
            page: str = next(
                (img for n, img in reversed(source.images.items()) if n < start), ""
            )
            if page != image or end > len(source.lines) or start > end:
                raise ValueError(f"Bad review span at {start}")
            value: str = " ".join(source.lines[start - 1 : end])
            if len(row) == 3:
                value = row[2]
            else:
                for wrong, right in review.get("replace", {}).items():
                    value = value.replace(wrong, right)
            yield Block(value, start, end, image)


def _paragraphs(source: Source) -> Iterator[Block]:
    # A raw OCR line end may be a wrap. Do not join separate fields, numbered
    # clauses or page boundaries, even when there is no intervening blank line.
    image: str = ""
    previous: Block | None = None
    for number, line in enumerate(source.lines[source.first - 1 :], source.first):
        text: str = line.strip()
        if (
            previous
            and image
            and text
            and number not in source.images
            and not match(r"^(?:#|[|*-]|\d+[-.)]|[الفبج]+-)", text)
            and not previous.text.endswith((".", "؟", ":", "؛"))
            and not previous.text.startswith("#")
        ):
            previous.text += " " + text
            previous.end = number
            continue
        if previous:
            yield previous
            previous = None
        if number in source.images:
            image = source.images[number]
        elif text:
            previous = Block(text, number, number, image)
    if previous:
        yield previous


def _article_repairs(name: str, text: str) -> str:
    if name == "estjt-rag-002":
        text = sub(r"^#{1,6} (?=\d+- )", "", text)
        return text.replace(")در صورت", "(در صورت").replace("4*3", "4\u00d73")
    if name != "tgju-rag-004":
        return text
    # Only the promotional asides in this article are removed.
    text = sub(r" \( قیمت های روزانه اونس جهانی .*?خواهم داد\)", "", text)
    text = sub(r"خوانندگان تاپیک .*?کننند\. ", "", text)
    if text.endswith(("یا (705)", "سکه تمام بهار آزادی")) and (
        text.count("(") == text.count(")") + 1
    ):
        text += ")"
    if fullmatch(r"فرمول (?:بسیارمهم )?\d+", text):
        text = "## " + text
    return text


def _repair(name: str, text: str) -> str:
    text = _article_repairs(name, text)
    # Adjacent bold spans produce four stars. A single star may mean multiply.
    text = sub(r"\*{2,}", "", text)
    text = sub(r"</?(?:b|em|strong|i|br|span)\b[^>]*>", " ", text)
    numbered = NUMBERED.match(text)
    if numbered:
        text = f"{int(numbered[1])}. {numbered[2]}"
    if text.startswith("* "):
        return "- " + format_math(text[2:].strip())
    return format_math(text.strip())


def prepare(source: Source, review: Review | None) -> list[Block]:
    """Reconstruct reviewed pages, remove furniture and keep block boundaries."""
    raw: Iterator[Block] = (
        _reviewed_blocks(source, review) if review else _paragraphs(source)
    )
    blocks: list[Block] = []
    for block in raw:
        if credit := BYLINE.fullmatch(block.text):
            source.attribution = credit[1]
            continue
        if block.text in {"انتهای پیام", "---"} or fullmatch(
            r"(?:https?://|www\.)\S+", block.text
        ):
            continue
        if block.image and match(r"^(نام کاربری|نام كاربرى|فکس|تلفن)\s*:", block.text):
            continue
        if (
            block.text.startswith("|")
            and blocks
            and blocks[-1].text.startswith("|")
            and blocks[-1].end + 1 == block.start
            and blocks[-1].image == block.image
        ):
            blocks[-1].text += "\n" + block.text
            blocks[-1].end = block.end
            continue
        blocks.append(block)
    for block in blocks:
        # Snapshot protected values before repair, including original item numbers.
        # The link destination is metadata, not visible source evidence.
        block.text = LINK.sub(r"\1", block.text)
        values: tuple[str, ...] = protected_values(block.text)
        if block.text.startswith("|"):
            block.text = sub(r"\*{2,}", "", block.text)
        else:
            block.text = _repair(source.name, block.text)
        if values != protected_values(block.text):
            raise ValueError(f"Changed protected span at line {block.start}")
    if not blocks or any(not b.content.strip() for b in blocks):
        raise ValueError("Missing or empty content after Markdown repair")
    if set(source.images.values()) != {b.image for b in blocks if b.image}:
        raise ValueError("Missing OCR page after repair")
    return blocks


def _similar_line(text: str, seen: dict[str, Block]) -> int | None:
    # Similar passages can differ by one decisive number or negation. Flag only.
    for candidate in reversed(seen):
        matcher: SequenceMatcher[str] = SequenceMatcher(
            None, text, candidate, autojunk=False
        )
        if matcher.quick_ratio() >= 0.92 and matcher.ratio() >= 0.92:
            return seen[candidate].start
    return None


def deduplicate(blocks: list[Block]) -> list[Block]:
    """Merge only repeated prose within one section and page, retaining locations."""
    seen: dict[str, Block] = {}
    kept: list[Block] = []
    page: str = ""
    for block in blocks:
        if block.image != page or block.text.startswith("#"):
            page = block.image
            seen.clear()
        if (
            block.text == block.content
            and len(block.text) > 40
            and not (block.text.startswith("|") or "=" in block.text)
        ):
            key: str = normalize_text(block.text)
            if key in seen:
                seen[key].duplicates.append((block.start, block.end))
                continue
            block.similar_to = _similar_line(key, seen)
            seen[key] = block
        kept.append(block)
    return kept
