"""Length measurement in the units game UIs actually limit by."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from ..text.placeholders import PlaceholderProfile, extract


class LengthUnit(StrEnum):
    CHARS = "chars"
    WIDTH = "width"  # half-width units: full-width = 2, half-width = 1
    BYTES_CP932 = "bytes:cp932"
    BYTES_UTF8 = "bytes:utf8"


@dataclass(frozen=True, slots=True)
class LengthCheck:
    value: int
    limit: int
    unit: LengthUnit
    ok: bool
    over_by: int
    over_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def char_width(ch: str, *, ambiguous_width: int = 1) -> int:
    """Display width of one character in half-width units."""
    category = unicodedata.category(ch)
    if category in ("Mn", "Me", "Cf", "Cc"):
        return 0
    eaw = unicodedata.east_asian_width(ch)
    if eaw in ("F", "W"):
        return 2
    if eaw == "A":
        return ambiguous_width
    return 1


def strip_markup(text: str, profiles: Sequence[PlaceholderProfile]) -> str:
    """Remove protected spans (tags, codes) so only displayed text is measured.

    PUA glyphs are kept: they are visible icons, not markup.
    """
    parts: list[str] = []
    cursor = 0
    for ph in extract(text, profiles):
        if ph.profile == "pua_glyph":
            continue
        parts.append(text[cursor : ph.start])
        cursor = ph.end
    parts.append(text[cursor:])
    return "".join(parts)


def measure(
    text: str,
    unit: LengthUnit | str,
    *,
    ambiguous_width: int = 1,
    markup_profiles: Sequence[PlaceholderProfile] | None = None,
) -> int:
    unit = LengthUnit(unit)
    if markup_profiles is not None:
        text = strip_markup(text, markup_profiles)
    if unit == LengthUnit.CHARS:
        return len(text)
    if unit == LengthUnit.WIDTH:
        return sum(char_width(ch, ambiguous_width=ambiguous_width) for ch in text)
    if unit == LengthUnit.BYTES_CP932:
        return len(text.encode("cp932", errors="replace"))
    if unit == LengthUnit.BYTES_UTF8:
        return len(text.encode("utf-8", errors="surrogatepass"))
    raise ValueError(f"unsupported length unit: {unit!r}")  # pragma: no cover


def check_length(
    text: str,
    limit: int,
    unit: LengthUnit | str,
    *,
    ambiguous_width: int = 1,
    markup_profiles: Sequence[PlaceholderProfile] | None = None,
) -> LengthCheck:
    if limit < 0:
        raise ValueError("length limit must be non-negative")
    unit = LengthUnit(unit)
    value = measure(text, unit, ambiguous_width=ambiguous_width, markup_profiles=markup_profiles)
    over_by = max(0, value - limit)
    over_ratio = round(over_by / limit, 4) if limit else (1.0 if over_by else 0.0)
    return LengthCheck(value, limit, unit, over_by == 0, over_by, over_ratio)
