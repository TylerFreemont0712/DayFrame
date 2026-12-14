"""Character / hex inspector, script runs and script profiles."""

from __future__ import annotations

import unicodedata
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from ..text.unicode_ranges import (
    JAPANESE_CLASSES,
    KANA_CLASSES,
    PROLONGED_SOUND_MARK,
    CharClass,
    classify_codepoint,
    format_codepoint,
)

#: Voiced / semi-voiced marks that attach to whatever kana precedes them.
_KANA_ATTACHING_MARKS = frozenset("゙゚゛゜")


class Lang(StrEnum):
    JA = "ja"
    EN = "en"
    CJK = "cjk"  # kanji only: Japanese or Chinese, caller decides
    NONE = "none"  # no letters at all (numbers, punctuation, placeholders)


@dataclass(frozen=True, slots=True)
class CharInfo:
    index: int
    char: str
    codepoint: str
    utf8_hex: str
    cp932_hex: str | None
    name: str
    char_class: CharClass
    east_asian_width: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Run:
    char_class: CharClass
    start: int
    end: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ScriptProfile:
    counts: dict[str, int]
    japanese_chars: int
    kana_chars: int
    latin_letters: int
    language: Lang
    mixed: bool
    minority_share: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TextInspection:
    text: str
    chars: list[CharInfo] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)
    profile: ScriptProfile | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "chars": [c.to_dict() for c in self.chars],
            "runs": [r.to_dict() for r in self.runs],
            "profile": self.profile.to_dict() if self.profile else None,
        }


def _hex(data: bytes) -> str:
    return data.hex(" ").upper()


def char_info(ch: str, index: int = 0) -> CharInfo:
    try:
        cp932: str | None = _hex(ch.encode("cp932"))
    except UnicodeEncodeError:
        cp932 = None
    try:
        utf8 = _hex(ch.encode("utf-8"))
    except UnicodeEncodeError:  # lone surrogate
        utf8 = "invalid"
    name = unicodedata.name(ch, "") or f"<{unicodedata.category(ch)}>"
    return CharInfo(
        index=index,
        char=ch,
        codepoint=format_codepoint(ch),
        utf8_hex=utf8,
        cp932_hex=cp932,
        name=name,
        char_class=classify_codepoint(ord(ch)),
        east_asian_width=unicodedata.east_asian_width(ch),
    )


def inspect_chars(text: str) -> list[CharInfo]:
    return [char_info(ch, i) for i, ch in enumerate(text)]


def _run_class(ch: str, previous: CharClass | None) -> CharClass:
    """Class used for run building, applying the joiner rules."""
    cls = classify_codepoint(ord(ch))
    if previous is None:
        return cls
    if ch == PROLONGED_SOUND_MARK and previous == CharClass.HIRAGANA:
        return CharClass.HIRAGANA
    if ch in _KANA_ATTACHING_MARKS and previous in KANA_CLASSES:
        return previous
    return cls


def script_runs(text: str) -> list[Run]:
    """Merge consecutive characters of the same (joined) class into runs."""
    runs: list[Run] = []
    start = 0
    current: CharClass | None = None
    for i, ch in enumerate(text):
        cls = _run_class(ch, current)
        if current is None:
            current = cls
            start = i
        elif cls != current:
            runs.append(Run(current, start, i, text[start:i]))
            current = cls
            start = i
    if current is not None:
        runs.append(Run(current, start, len(text), text[start:]))
    return runs


def script_profile(text: str) -> ScriptProfile:
    counts: dict[CharClass, int] = {}
    for ch in text:
        cls = classify_codepoint(ord(ch))
        counts[cls] = counts.get(cls, 0) + 1
    japanese = sum(n for cls, n in counts.items() if cls in JAPANESE_CLASSES)
    kana = sum(n for cls, n in counts.items() if cls in KANA_CLASSES)
    latin = counts.get(CharClass.LATIN, 0)

    # A Japanese character carries roughly as much content as two Latin letters.
    ja_weight = japanese * 2
    total = ja_weight + latin
    if total == 0:
        language = Lang.NONE
    elif ja_weight >= latin:
        language = Lang.JA if kana > 0 or latin > 0 else Lang.CJK
    else:
        language = Lang.EN
    mixed = japanese > 0 and latin > 0
    minority_share = round(min(ja_weight, latin) / total, 4) if total else 0.0
    ordered = {cls.value: counts[cls] for cls in CharClass if cls in counts}
    return ScriptProfile(
        counts=ordered,
        japanese_chars=japanese,
        kana_chars=kana,
        latin_letters=latin,
        language=language,
        mixed=mixed,
        minority_share=minority_share,
    )


def inspect_text(text: str) -> TextInspection:
    """Full inspection: per-character hex table, script runs and profile."""
    return TextInspection(
        text=text,
        chars=inspect_chars(text),
        runs=script_runs(text),
        profile=script_profile(text),
    )
