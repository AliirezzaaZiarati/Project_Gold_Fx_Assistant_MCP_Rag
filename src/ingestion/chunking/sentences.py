#!/usr/bin/env python3
# src/ingestion/chunking/sentences.py — Find safe sentence boundaries in source text.
from __future__ import annotations

from re import Match, Pattern, compile
from typing import Final

_OPEN: Final[str] = "([{«"
_CLOSE: Final[str] = ")]}»"
_EVENT: Final[Pattern[str]] = compile(
    r"""(?P<stop>[.!?؟…]+)[)\]}»”"']*(?:\s+|$)|[()\[\]{}«»]"""
)
_AFTER_NUMBER: Final[Pattern[str]] = compile(
    r"(?:\d|گرم\b|کیلوگرم\b|میلی\u200c?گرم\b|تومان\b|ریال\b|درصد\b|[%٪])"
)
_PREFIX: Final[Pattern[str]] = compile(r"(?:\d+|الف|ب|ج|د|هـ|ه)")
_ABBREVIATION: Final[Pattern[str]] = compile(r"\b(?:[A-Za-z]|Dr|Mr|Ms|No|Fig)$")


def _protected_period(text: str, match: Match[str], start: int) -> bool:
    if match["stop"] != ".":
        return False
    left: str = text[start : match.start()].rstrip()
    # Dots inside compact decimals, dates and codes never match _EVENT.
    # Also protect spaced values, numbered clauses and abbreviated identifiers.
    return (
        bool(left and left[-1].isdecimal() and _AFTER_NUMBER.match(text, match.end()))
        or _PREFIX.fullmatch(left.lstrip()) is not None
        or (match.end() < len(text) and _ABBREVIATION.search(left) is not None)
    )


def sentence_ends(text: str) -> tuple[int, ...]:
    """Return end offsets of punctuated sentences, including intervening spaces."""
    ends: list[int] = []
    depth: int = 0
    for event in _EVENT.finditer(text):
        match event[0]:
            case symbol if symbol in _OPEN:
                depth += 1
            case symbol if symbol in _CLOSE:
                depth = max(0, depth - 1)
            case ending:
                inside: bool = depth > 0
                depth = max(0, depth - sum(symbol in _CLOSE for symbol in ending))
                start: int = ends[-1] if ends else 0
                # Punctuation inside a quotation or aside can precede more of
                # the same outer sentence, even when the closing mark follows it.
                at_end: bool = event.end() == len(text)
                if (
                    depth == 0
                    and (not inside or at_end)
                    and not _protected_period(text, event, start)
                ):
                    ends.append(event.end())
    return tuple(ends)
