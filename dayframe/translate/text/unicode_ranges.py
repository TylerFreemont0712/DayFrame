"""Character classification by code point.

Every character is mapped to a :class:`CharClass` using fixed, versioned code point
ranges. Overrides are checked first, then ranges in table order, then generic
Unicode categories. The mapping is pure and deterministic.
"""

from __future__ import annotations

import unicodedata
from enum import StrEnum
from functools import lru_cache
from typing import Final

CLASSIFIER_VERSION: Final = "1"


class CharClass(StrEnum):
    HIRAGANA = "HIRAGANA"
    KATAKANA = "KATAKANA"
    KATAKANA_HALF = "KATAKANA_HALF"
    KANJI = "KANJI"
    CJK_PUNCT = "CJK_PUNCT"
    FULLWIDTH = "FULLWIDTH"
    PUA = "PUA"
    LATIN = "LATIN"
    DIGIT = "DIGIT"
    SPACE = "SPACE"
    PUNCT = "PUNCT"
    OTHER = "OTHER"


#: Single code points whose block placement is misleading for our purposes.
OVERRIDES: Final[dict[int, CharClass]] = {
    0x3000: CharClass.SPACE,  # IDEOGRAPHIC SPACE (inside the CJK punctuation block)
    0x3005: CharClass.KANJI,  # 々 IDEOGRAPHIC ITERATION MARK
    0x3006: CharClass.KANJI,  # 〆 IDEOGRAPHIC CLOSING MARK
    0x3007: CharClass.KANJI,  # 〇 IDEOGRAPHIC NUMBER ZERO
}

#: (first, last, class) — inclusive ranges, checked in order.
RANGES: Final[tuple[tuple[int, int, CharClass], ...]] = (
    (0x3040, 0x309F, CharClass.HIRAGANA),
    (0x30A0, 0x30FF, CharClass.KATAKANA),
    (0x31F0, 0x31FF, CharClass.KATAKANA),  # Katakana Phonetic Extensions
    (0xFF65, 0xFF9F, CharClass.KATAKANA_HALF),
    (0x4E00, 0x9FFF, CharClass.KANJI),  # CJK Unified Ideographs
    (0x3400, 0x4DBF, CharClass.KANJI),  # Extension A
    (0xF900, 0xFAFF, CharClass.KANJI),  # Compatibility Ideographs
    (0x20000, 0x323AF, CharClass.KANJI),  # Extensions B–H (planes 2–3)
    (0x3000, 0x303F, CharClass.CJK_PUNCT),
    (0xFF61, 0xFF64, CharClass.CJK_PUNCT),  # half-width ｡｢｣､
    (0xFF01, 0xFF5E, CharClass.FULLWIDTH),
    (0xFFE0, 0xFFE6, CharClass.FULLWIDTH),  # ￠￡￢￣￤￥￦
    (0xE000, 0xF8FF, CharClass.PUA),
)

_LATIN_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x0041, 0x005A),
    (0x0061, 0x007A),
    (0x00C0, 0x00D6),
    (0x00D8, 0x00F6),
    (0x00F8, 0x024F),
    (0x1E00, 0x1EFF),
)

#: Classes that count as Japanese script.
JAPANESE_CLASSES: Final = frozenset(
    {CharClass.HIRAGANA, CharClass.KATAKANA, CharClass.KATAKANA_HALF, CharClass.KANJI}
)
KANA_CLASSES: Final = frozenset({CharClass.HIRAGANA, CharClass.KATAKANA, CharClass.KATAKANA_HALF})

PROLONGED_SOUND_MARK: Final = "ー"  # ー
HALFWIDTH_PROLONGED_SOUND_MARK: Final = "ｰ"  # ｰ


@lru_cache(maxsize=65536)
def classify_codepoint(cp: int) -> CharClass:
    """Return the class of a single code point."""
    override = OVERRIDES.get(cp)
    if override is not None:
        return override
    for first, last, cls in RANGES:
        if first <= cp <= last:
            return cls
    if 0x30 <= cp <= 0x39:
        return CharClass.DIGIT
    for first, last in _LATIN_RANGES:
        if first <= cp <= last:
            return CharClass.LATIN
    ch = chr(cp)
    if ch.isspace():
        return CharClass.SPACE
    category = unicodedata.category(ch)
    if category[0] in ("P", "S"):
        return CharClass.PUNCT
    if category == "Nd":
        return CharClass.DIGIT
    return CharClass.OTHER


def classify(ch: str) -> CharClass:
    """Return the class of a one-character string."""
    if len(ch) != 1:
        raise ValueError(f"classify() expects exactly one character, got {len(ch)}")
    return classify_codepoint(ord(ch))


def is_japanese(ch: str) -> bool:
    return classify(ch) in JAPANESE_CLASSES


def is_kana(ch: str) -> bool:
    return classify(ch) in KANA_CLASSES


def contains_japanese(text: str) -> bool:
    return any(classify_codepoint(ord(ch)) in JAPANESE_CLASSES for ch in text)


def format_codepoint(ch: str) -> str:
    """``'炎'`` → ``'U+708E'``."""
    return f"U+{ord(ch):04X}"
