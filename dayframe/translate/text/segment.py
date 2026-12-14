"""Deterministic paragraph and sentence segmentation for prose.

Structured files (xlsx, csv, json…) are never split: one string ID = one segment.
These functions are for prose documents (docx, txt, md).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

SEGMENTER_VERSION: Final = "2"  # 2: inline tags (<g1>…</g1>, <x2/>) at boundaries

JA_TERMINATORS: Final = frozenset("。！？!?")
JA_BRACKETS: Final[dict[str, str]] = {
    "「": "」",
    "『": "』",
    "（": "）",
    "(": ")",
    "【": "】",
    "〔": "〕",
    "〈": "〉",
    "《": "》",
    "［": "］",
    "｛": "｝",
    "“": "”",
}
_JA_CLOSERS: Final = frozenset(JA_BRACKETS.values()) | frozenset("\"'’")

EN_ABBREVIATIONS: Final = frozenset(
    {
        "mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "etc", "e.g", "i.e",
        "lv", "vol", "ch", "approx", "mt", "fig", "inc", "ltd", "prof", "gen",
        "capt", "lt", "sgt", "col",
    }
)  # fmt: skip
_EN_BOUNDARY_RE: Final = re.compile(
    r"""(?P<term>[.!?…]+)(?P<close>(?:["'’”)\]]|</g\d+>)*)(?P<space>\s+)"""
    r"""(?=(?:<g\d+>|<x\d+/>)*["'‘“(\[]?[A-Z0-9぀-ヿ一-鿿])"""
)
_CLOSE_TAG_RE: Final = re.compile(r"</g\d+>")
_WORD_BEFORE_RE: Final = re.compile(r"([A-Za-z][A-Za-z.]*)$")
_BLANK_LINE_RE: Final = re.compile(r"\n[ \t　]*\n")


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _trimmed(text: str, start: int, end: int) -> Span | None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return Span(start, end, text[start:end]) if end > start else None


def split_paragraphs(text: str, *, single_newline: bool = False) -> list[Span]:
    """Paragraphs separated by blank lines (or by every newline if ``single_newline``)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n") if "\r" in text else text
    breaks = (
        [(m.start(), m.end()) for m in re.finditer(r"\n", text)]
        if single_newline
        else [(m.start(), m.end()) for m in _BLANK_LINE_RE.finditer(text)]
    )
    spans: list[Span] = []
    cursor = 0
    for b_start, b_end in breaks:
        span = _trimmed(text, cursor, b_start)
        if span:
            spans.append(span)
        cursor = b_end
    tail = _trimmed(text, cursor, len(text))
    if tail:
        spans.append(tail)
    return spans


def _split_ja(text: str) -> list[Span]:
    spans: list[Span] = []
    stack: list[str] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in JA_BRACKETS:
            stack.append(JA_BRACKETS[ch])
        elif stack and ch in stack:
            while stack and stack.pop() != ch:
                pass
        elif ch in JA_TERMINATORS and not stack:
            j = i + 1
            while j < n and text[j] in JA_TERMINATORS:
                j += 1
            while j < n:
                if text[j] in _JA_CLOSERS:
                    j += 1
                    continue
                tag = _CLOSE_TAG_RE.match(text, j)  # an inline tag closing after the 。
                if tag is None:
                    break
                j = tag.end()
            span = _trimmed(text, start, j)
            if span:
                spans.append(span)
            start = j
            i = j
            continue
        i += 1
    tail = _trimmed(text, start, n)
    if tail:
        spans.append(tail)
    return spans


def _split_en(text: str, abbreviations: frozenset[str]) -> list[Span]:
    spans: list[Span] = []
    start = 0
    for m in _EN_BOUNDARY_RE.finditer(text):
        term = m.group("term")
        if "..." in term or "…" in term:
            continue  # ellipses rarely end a sentence in game dialogue
        if term == ".":
            before = _WORD_BEFORE_RE.search(text, start, m.start())
            if before:
                word = before.group(1)
                if word.lower().rstrip(".") in abbreviations:
                    continue
                if len(word) == 1 and word.isupper():
                    continue  # initials: "J. R. Smith"
        end = m.end("close")
        span = _trimmed(text, start, end)
        if span:
            spans.append(span)
        start = m.end("space")
    tail = _trimmed(text, start, len(text))
    if tail:
        spans.append(tail)
    return spans


def split_sentences(
    text: str,
    lang: Literal["ja", "en"],
    *,
    extra_abbreviations: Iterable[str] = (),
) -> list[Span]:
    """Split one paragraph into sentences; offsets refer to ``text``."""
    if lang == "ja":
        return _split_ja(text)
    if lang == "en":
        abbreviations = EN_ABBREVIATIONS | {a.lower().rstrip(".") for a in extra_abbreviations}
        return _split_en(text, abbreviations)
    raise ValueError(f"unsupported language: {lang!r}")


def segment_prose(
    text: str,
    lang: Literal["ja", "en"],
    *,
    single_newline: bool = False,
    extra_abbreviations: Iterable[str] = (),
) -> list[Span]:
    """Paragraphs, then sentences, with offsets into the (newline-normalized) text."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n") if "\r" in text else text
    result: list[Span] = []
    for para in split_paragraphs(normalized, single_newline=single_newline):
        for sent in split_sentences(para.text, lang, extra_abbreviations=extra_abbreviations):
            start = para.start + sent.start
            result.append(Span(start, start + len(sent.text), sent.text))
    return result
