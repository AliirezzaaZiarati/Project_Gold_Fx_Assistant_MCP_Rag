#!/usr/bin/env python3
# src/ingestion/cleaning/normalize.py — Normalize Persian without changing evidence.
from __future__ import annotations

# ruff: noqa: RUF001
# Persian letters, Arabic digits and mathematical symbols are intentional here.
from collections import Counter
from html import unescape
from re import Match, compile, findall, sub
from typing import Final
from unicodedata import normalize

# Adapted from the review normalizer v2.1. Apply to individual text runs only.
# Keep hamza, ZWNJ, minus signs, digit precision and the original decimal marks.
ZWNJ: Final = "\u200c"
LETTERS: Final = str.maketrans("يىكڪھہ", "ییککهه")
DIGITS: Final = str.maketrans("0123456789٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹۰۱۲۳۴۵۶۷۸۹")
FA: Final = r"[ء-غف-يپچژگکی]"
INVISIBLE: Final = compile(
    r"[\u00ad\u200d-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]"
)
MARKS: Final = compile(r"[\u0640\u064b-\u0652\u0670]")
# Preserve compound identifiers verbatim. Dates are distinct from ratios.
TOKEN: Final = compile(
    r"(?P<code>(?<![A-Za-z0-9])[A-Za-z]+[-_/][A-Za-z0-9]+(?:[-_/][A-Za-z0-9]+)*)"
    r"|(?P<date>\d{4}/\d{1,2}/\d{1,2}(?!\d))"
    r"|(?P<number>\d+(?:[.,٬٫]\d+)*)"
)
SPELLING: Final[dict[str, str]] = {
    "میباشد": "می‌باشد",
    "میشود": "می‌شود",
    "میباشند": "می‌باشند",
    "میشوند": "می‌شوند",
    "میزنید": "می‌زنید",
    "فرمولهای": "فرمول‌های",
    "کارگاههای": "کارگاه‌های",
    "آبشده": "آب‌شده",
    "سرمایهگذاری": "سرمایه‌گذاری",
    "درایران": "در ایران",
    "بعدمظنه": "بعد مظنه",
    "عیارکه": "عیار که",
    "بسیارمهم": "بسیار مهم",
    "طلارا": "طلا را",
    "باعیار": "با عیار",
    "درفرمول": "در فرمول",
    "ازفروشنده": "از فروشنده",
    "کننند": "کنند",
    "برسرزبان": "بر سر زبان",
    "بهارآزادی": "بهار آزادی",
}
WORDS: Final = compile(r"\b(?:" + "|".join(SPELLING) + r")\b")
MATH_TOKENS: Final = compile(TOKEN.pattern + r"|(?P<op>[*×/÷+=])")
PROTECTED_WORDS: Final = compile(
    r"تومان|ریال|دلار|مثقال|گرم|عیار|درصد|٪|%|اونس|"
    r"\b(?:نه|فقط|ممنوع|بدون|عدم|نمی|نیست\w*|ندارد|نباید|غیرمجاز)\b"
)
OPERATORS: Final = compile(r"[×÷*=+−/()]")
EQUIVALENT: Final = str.maketrans("*/", "×÷")


def _restore(token: Match[str]) -> str:
    value: str = token.group()
    return value if token.lastgroup == "code" else value.translate(DIGITS)


def protected_values(text: str) -> tuple[str, ...]:
    """Snapshot exact IDs and ordered digit strings without float conversion."""
    return tuple(_restore(m) for m in TOKEN.finditer(text))


def _normalize_words(text: str) -> str:
    text = WORDS.sub(lambda m: SPELLING[m.group()], text)
    text = sub(r"\bقیت(?= طلا\b)", "قیمت", text)
    text = sub(r"\bانس(?= (?:طلا|جهانی)\b)", "اونس", text)
    text = sub(r"\bآب شده\b", "آب‌شده", text)
    text = sub(r"\bطلا فروشی\b", "طلافروشی", text)
    text = sub(r"\bبدست (?=آور)", "به دست ", text)
    text = sub(r"\bمغازه دار\b", "مغازه‌دار", text)
    text = sub(rf"(?<={FA}) (ها|های|هایی)\b", ZWNJ + r"\1", text)
    text = sub(rf"\b(ن?می) (?={FA})", r"\1" + ZWNJ, text)
    return sub(rf"\b({FA}+ه) (اند|اید|ایم)\b", r"\1" + ZWNJ + r"\2", text)


def normalize_text(text: str) -> str:
    """Normalize one Persian text run or query, preserving codes and precision."""
    text = unescape(text).replace(r"\u200c", ZWNJ).replace(r"\u200C", ZWNJ)
    text = normalize("NFKC", text).translate(LETTERS)
    text = INVISIBLE.sub("", MARKS.sub("", text)).replace("\u200b", " ")
    text = sub(r"\u200c+", ZWNJ, text)
    text = sub(r"(?<!\w)\u200c|\u200c(?!\w)", "", text)
    text = " ".join(text.split())
    text = TOKEN.sub(_restore, text)
    text = sub(rf"(?<=\d)(?={FA})|(?<={FA})(?=\d)", " ", text)
    text = sub(r"\s+([،؛؟!:])", r"\1", text)
    text = sub(r"([،؛؟!:])(?=[^\s\d:])", r"\1 ", text)
    text = sub(r"\( +", "(", text).replace(" )", ")")
    text = sub(rf"(?<={FA}|\d)(?=\()|(?<=\))(?={FA})", " ", text)
    text = sub(r" +\.(?= |$)", ".", text)
    return _normalize_words(text.strip())


def format_math(text: str) -> str:
    """Format operators only in a recognized equation, leaving dates and IDs intact."""
    if "=" not in text:
        return text
    # Match the entire date/code before looking for a division sign inside it.
    return " ".join(MATH_TOKENS.sub(_format_operator, text).split())


def _format_operator(token: Match[str]) -> str:
    if token.lastgroup == "op":
        return f" {token.group().translate(EQUIVALENT)} "
    return token.group()


def check_evidence(before: str, after: str) -> None:
    """Reject lost numbers, dimensions, operators, units and negations."""
    if not after or normalize_text(after) != after:
        raise ValueError("Empty or non-idempotent normalized text")
    if protected_values(before) != protected_values(after):
        raise ValueError("Changed protected numbers, dates or identifiers")
    if OPERATORS.findall(before.translate(EQUIVALENT)) != OPERATORS.findall(
        after.translate(EQUIVALENT)
    ):
        raise ValueError("Changed operators or parentheses")
    original: str = MARKS.sub("", before.translate(LETTERS))
    original = sub(r"\bانس(?= (?:طلا|جهانی)\b)", "اونس", original)
    if Counter(PROTECTED_WORDS.findall(original)) != Counter(
        PROTECTED_WORDS.findall(after)
    ):
        raise ValueError("Changed units or qualifiers")
    if findall(r"\*{2,}|<!--|-->", after):
        raise ValueError("Unresolved markup")
