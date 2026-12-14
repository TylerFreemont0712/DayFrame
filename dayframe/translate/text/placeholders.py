"""Placeholder and markup protection.

Protected spans (``{0}``, ``%s``, ``<color=#F00>``, ``[PLAYER]``, ``\\n``, game control
codes, existing Private Use Area glyphs) are replaced with sentinels from the Unicode
Private Use Area (U+E000 + n) so that matching and rules never touch them. They are
restored afterwards and verified between source and target.

Overlaps between profiles are resolved deterministically: leftmost match first, then
the longest, then the profile listed first.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Any, Final

from ..errors import PlaceholderError, ValidationError

PUA_FIRST: Final = 0xE000
PUA_LAST: Final = 0xF8FF
MAX_PLACEHOLDERS: Final = PUA_LAST - PUA_FIRST + 1


class TagKind(StrEnum):
    STANDALONE = "standalone"
    OPEN = "open"
    CLOSE = "close"


@dataclass(frozen=True, slots=True)
class PlaceholderProfile:
    name: str
    pattern: str
    flags: int = 0

    @property
    def regex(self) -> re.Pattern[str]:
        return _compile(self.pattern, self.flags)


@lru_cache(maxsize=256)
def _compile(pattern: str, flags: int) -> re.Pattern[str]:
    return re.compile(pattern, flags)


BUILTIN_PROFILES: Final[dict[str, PlaceholderProfile]] = {
    p.name: p
    for p in (
        PlaceholderProfile(
            "printf",
            r"%%|%(?:\d+\$)?[-+0#]*(?:\d+|\*)?(?:\.(?:\d+|\*))?"
            r"(?:hh|h|ll|l|L|z|j|t)?[diouxXeEfFgGaAcspn@]",
        ),
        PlaceholderProfile("brace", r"\{\{|\}\}|\{[A-Za-z0-9_.:#\-]*\}"),
        PlaceholderProfile("angle_tag", r"</?[A-Za-z][\w:.\-]*(?:\s+[^<>]*?|=[^<>]*?)?\s*/?>"),
        PlaceholderProfile("square_tag", r"\[[A-Z][A-Z0-9_]*(?::[^\[\]\r\n]*)?\]"),
        PlaceholderProfile("escape", r"\\[nrt]"),
        PlaceholderProfile("control_code_rpgmaker", r"\\[A-Za-z]+\[[^\]\r\n]*\]|\\[{}$.|!><^\\]"),
        PlaceholderProfile("ruby_brace", r"\{[^{}|\r\n]+\|[^{}|\r\n]+\}"),
        PlaceholderProfile("newline", r"\r\n|\n|\r"),
    )
}

DEFAULT_ENABLED: Final = ("printf", "brace", "angle_tag", "square_tag", "escape")

#: Always active, lowest priority: game icon glyphs already stored in the PUA.
PUA_GLYPH_PROFILE: Final = PlaceholderProfile("pua_glyph", "[\ue000-\uf8ff]")

#: Angle tags that never take a closing tag.
DEFAULT_VOID_TAGS: Final = frozenset({"br", "hr", "img", "sprite", "page", "space", "pos", "wait", "icon"})

_TAG_NAME_RE: Final = re.compile(r"^</?\s*([A-Za-z][\w:.\-]*)")


@dataclass(frozen=True, slots=True)
class Placeholder:
    index: int
    sentinel: str
    original: str
    profile: str
    kind: TagKind
    tag_name: str | None
    start: int
    end: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ProtectedText:
    original: str
    text: str
    placeholders: tuple[Placeholder, ...]

    def restore(self, text: str | None = None) -> str:
        return restore(self.text if text is None else text, self.placeholders)

    def to_dict(self) -> dict[str, Any]:
        return {
            "original": self.original,
            "text": self.text,
            "placeholders": [p.to_dict() for p in self.placeholders],
        }


@dataclass(frozen=True, slots=True)
class PlaceholderIssue:
    kind: str  # missing | extra | order_changed | broken_nesting | unknown_sentinel
    placeholder: str
    profile: str | None
    count: int = 1
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_profiles() -> list[PlaceholderProfile]:
    return [BUILTIN_PROFILES[name] for name in DEFAULT_ENABLED]


def profiles_from_config(
    enabled: Sequence[str], custom: Sequence[tuple[str, str]] = ()
) -> list[PlaceholderProfile]:
    """Build the ordered profile list: custom profiles first, then enabled built-ins."""
    profiles: list[PlaceholderProfile] = []
    seen: set[str] = set()
    for name, pattern in custom:
        if name in seen or name in BUILTIN_PROFILES or name == PUA_GLYPH_PROFILE.name:
            raise ValidationError(f"duplicate or reserved placeholder profile name: {name!r}")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValidationError(f"invalid regex for placeholder profile {name!r}: {exc}") from exc
        profiles.append(PlaceholderProfile(name, pattern))
        seen.add(name)
    for name in enabled:
        if name not in BUILTIN_PROFILES:
            raise ValidationError(f"unknown placeholder profile: {name!r}")
        if name in seen:
            raise ValidationError(f"placeholder profile listed twice: {name!r}")
        profiles.append(BUILTIN_PROFILES[name])
        seen.add(name)
    return profiles


def _tag_info(original: str, profile: str, void_tags: frozenset[str]) -> tuple[TagKind, str | None]:
    if profile != "angle_tag":
        return TagKind.STANDALONE, None
    m = _TAG_NAME_RE.match(original)
    name = m.group(1).lower() if m else None
    if original.startswith("</"):
        return TagKind.CLOSE, name
    if original.endswith("/>") or (name is not None and name in void_tags):
        return TagKind.STANDALONE, name
    return TagKind.OPEN, name


def _find_spans(text: str, profiles: Sequence[PlaceholderProfile]) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, int, int, str]] = []
    for order, profile in enumerate([*profiles, PUA_GLYPH_PROFILE]):
        for m in profile.regex.finditer(text):
            if m.end() > m.start():
                found.append((m.start(), -(m.end() - m.start()), order, m.end(), profile.name))
    found.sort()
    chosen: list[tuple[int, int, str]] = []
    last_end = 0
    for start, _neg_len, _order, end, name in found:
        if start >= last_end:
            chosen.append((start, end, name))
            last_end = end
    return chosen


def extract(
    text: str,
    profiles: Sequence[PlaceholderProfile] | None = None,
    *,
    void_tags: frozenset[str] = DEFAULT_VOID_TAGS,
) -> list[Placeholder]:
    """All protected spans in ``text``, in order, each with its would-be sentinel."""
    profiles = default_profiles() if profiles is None else profiles
    spans = _find_spans(text, profiles)
    if len(spans) > MAX_PLACEHOLDERS:
        raise PlaceholderError(
            f"{len(spans)} placeholders in one segment exceeds the limit of {MAX_PLACEHOLDERS}"
        )
    result: list[Placeholder] = []
    for i, (start, end, name) in enumerate(spans):
        original = text[start:end]
        kind, tag = _tag_info(original, name, void_tags)
        result.append(Placeholder(i, chr(PUA_FIRST + i), original, name, kind, tag, start, end))
    return result


def protect(
    text: str,
    profiles: Sequence[PlaceholderProfile] | None = None,
    *,
    void_tags: frozenset[str] = DEFAULT_VOID_TAGS,
) -> ProtectedText:
    """Replace every protected span with a PUA sentinel."""
    placeholders = extract(text, profiles, void_tags=void_tags)
    parts: list[str] = []
    cursor = 0
    for ph in placeholders:
        parts.append(text[cursor : ph.start])
        parts.append(ph.sentinel)
        cursor = ph.end
    parts.append(text[cursor:])
    return ProtectedText(text, "".join(parts), tuple(placeholders))


def unknown_sentinels(text: str, placeholders: Iterable[Placeholder]) -> list[tuple[int, str]]:
    known = {p.sentinel for p in placeholders}
    return [(i, ch) for i, ch in enumerate(text) if PUA_FIRST <= ord(ch) <= PUA_LAST and ch not in known]


def restore(text: str, placeholders: Iterable[Placeholder], *, strict: bool = True) -> str:
    """Swap sentinels back to their original spans."""
    placeholders = tuple(placeholders)
    if strict:
        unknown = unknown_sentinels(text, placeholders)
        if unknown:
            listing = ", ".join(f"U+{ord(ch):04X}@{i}" for i, ch in unknown[:5])
            raise PlaceholderError(f"unknown placeholder sentinel(s) in text: {listing}")
    mapping = {p.sentinel: p.original for p in placeholders}
    return "".join(mapping.get(ch, ch) for ch in text)


def nesting_issues(placeholders: Sequence[Placeholder]) -> list[tuple[str, str]]:
    """(issue, tag) pairs for close-without-open, mismatched closes and unclosed opens."""
    issues: list[tuple[str, str]] = []
    stack: list[str] = []
    for ph in placeholders:
        if ph.tag_name is None:
            continue
        if ph.kind == TagKind.OPEN:
            stack.append(ph.tag_name)
        elif ph.kind == TagKind.CLOSE:
            if ph.tag_name in stack:
                while stack:
                    top = stack.pop()
                    if top == ph.tag_name:
                        break
                    issues.append(("crossed", top))
            else:
                issues.append(("close_without_open", ph.tag_name))
    issues.extend(("unclosed", tag) for tag in stack)
    return issues


def verify(
    source: str,
    target: str,
    profiles: Sequence[PlaceholderProfile] | None = None,
    *,
    check_order: bool = False,
    void_tags: frozenset[str] = DEFAULT_VOID_TAGS,
) -> list[PlaceholderIssue]:
    """Compare placeholders between a raw source and a raw target."""
    src = extract(source, profiles, void_tags=void_tags)
    tgt = extract(target, profiles, void_tags=void_tags)
    src_count = Counter((p.profile, p.original) for p in src)
    tgt_count = Counter((p.profile, p.original) for p in tgt)
    issues: list[PlaceholderIssue] = []
    for (profile, original), n in sorted((src_count - tgt_count).items()):
        issues.append(PlaceholderIssue("missing", original, profile, n))
    for (profile, original), n in sorted((tgt_count - src_count).items()):
        issues.append(PlaceholderIssue("extra", original, profile, n))
    if check_order and not issues and [p.original for p in src] != [p.original for p in tgt]:
        issues.append(PlaceholderIssue("order_changed", "", None, detail="placeholders were reordered"))
    new_nesting = Counter(nesting_issues(tgt)) - Counter(nesting_issues(src))
    for (problem, tag), n in sorted(new_nesting.items()):
        issues.append(PlaceholderIssue("broken_nesting", tag, "angle_tag", n, detail=problem))
    return issues
