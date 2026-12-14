"""Match-form normalization for glossary / TM lookups.

Raw text is never modified; these functions build a separate *match form*. Each
function is applied to a fixed point, so ``f(f(x)) == f(x)`` holds by construction.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from ..text.unicode_ranges import CharClass, classify_codepoint

NORMALIZER_VERSION: Final = "1"

IDEOGRAPHIC_SPACE: Final = "　"
WAVE_DASH: Final = "〜"  # 〜 canonical form in Japanese match forms
PROLONGED_SOUND_MARK: Final = "ー"  # ー

#: Characters unified to 〜. U+FF5E becomes "~" under NFKC, so "~" is included.
_WAVE_FAMILY: Final = frozenset("〜～~∼⁓")
#: Dash-like characters that become ー when they directly follow kana.
_DASH_FAMILY: Final = frozenset("-‐‑‒–—―−ｰ")
_KANA_FOR_DASH: Final = frozenset({CharClass.HIRAGANA, CharClass.KATAKANA})

_SINGLE_QUOTES: Final = dict.fromkeys(map(ord, "‘’‚‛′＇"), "'")
_DOUBLE_QUOTES: Final = dict.fromkeys(map(ord, "“”„‟″＂"), '"')
_EN_DASHES: Final = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_WHITESPACE_RE: Final = re.compile(r"\s+")
_POSSESSIVE_RE: Final = re.compile(r"(?<=\w)'s\b")
_HYPHEN_BETWEEN_LETTERS_RE: Final = re.compile(r"(?<=[^\W\d_])-(?=[^\W\d_])")

_MAX_PASSES: Final = 4


@dataclass(frozen=True, slots=True)
class NormalizeOptions:
    """Per-project / per-term normalization switches (part of the project config)."""

    fold_kana: bool = False
    keep_ideographic_space: bool = False
    strip_possessive: bool = False
    unify_hyphen_space: bool = False


DEFAULT_OPTIONS: Final = NormalizeOptions()


def _fixed_point(fn: Callable[[str], str], text: str) -> str:
    current = text
    for _ in range(_MAX_PASSES):
        nxt = fn(current)
        if nxt == current:
            return nxt
        current = nxt
    return current


def _collapse_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip(" ")


def fold_kana(text: str) -> str:
    """Hiragana → katakana (ぁ–ゖ and ゝゞ), leaving everything else alone."""
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if 0x3041 <= cp <= 0x3096 or cp in (0x309D, 0x309E):
            out.append(chr(cp + 0x60))
        else:
            out.append(ch)
    return "".join(out)


def _ja_pass(text: str, opts: NormalizeOptions) -> str:
    if opts.keep_ideographic_space:
        parts = text.split(IDEOGRAPHIC_SPACE)
        return IDEOGRAPHIC_SPACE.join(
            _ja_pass(part, NormalizeOptions(fold_kana=opts.fold_kana)) for part in parts
        )
    text = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    prev_class: CharClass | None = None
    for ch in text:
        if ch in _WAVE_FAMILY:
            ch = WAVE_DASH
        elif ch in _DASH_FAMILY and prev_class in _KANA_FOR_DASH:
            ch = PROLONGED_SOUND_MARK
        out.append(ch)
        prev_class = classify_codepoint(ord(ch))
    result = _collapse_whitespace("".join(out))
    if opts.fold_kana:
        result = fold_kana(result)
    return result


def _en_pass(text: str, opts: NormalizeOptions) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.casefold()
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_SINGLE_QUOTES).translate(_DOUBLE_QUOTES).translate(_EN_DASHES)
    if opts.strip_possessive:
        text = _POSSESSIVE_RE.sub("", text)
    if opts.unify_hyphen_space:
        text = _HYPHEN_BETWEEN_LETTERS_RE.sub(" ", text)
    return _collapse_whitespace(text)


def match_form_ja(text: str, opts: NormalizeOptions = DEFAULT_OPTIONS) -> str:
    """Japanese match form: NFKC, wave-dash + long-vowel unification, whitespace."""
    return _fixed_point(lambda t: _ja_pass(t, opts), text)


def match_form_en(text: str, opts: NormalizeOptions = DEFAULT_OPTIONS) -> str:
    """English match form: NFKC + casefold, quote/dash unification, whitespace."""
    return _fixed_point(lambda t: _en_pass(t, opts), text)


def match_form(text: str, lang: Literal["ja", "en"], opts: NormalizeOptions = DEFAULT_OPTIONS) -> str:
    if lang == "ja":
        return match_form_ja(text, opts)
    if lang == "en":
        return match_form_en(text, opts)
    raise ValueError(f"unsupported language: {lang!r}")


# ---------------------------------------------------------------------------- offsets

#: Characters that belong to the cluster of the character before them.
_HALFWIDTH_VOICED = frozenset("ﾞﾟ")

Offsets = list[tuple[int, int]]


def _clusters(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        j = i + 1
        while j < n and (unicodedata.category(text[j]).startswith("M") or text[j] in _HALFWIDTH_VOICED):
            j += 1
        spans.append((i, j))
        i = j
    return spans


def match_form_with_offsets(
    text: str, lang: Literal["ja", "en"], opts: NormalizeOptions = DEFAULT_OPTIONS
) -> tuple[str, Offsets]:
    """Match form plus, for every output character, the ``(start, end)`` span of the raw
    text it came from. Used to map glossary hits found in the match form back onto the
    original text. Agrees with :func:`match_form` except for exotic cross-cluster
    compositions."""
    if lang not in ("ja", "en"):
        raise ValueError(f"unsupported language: {lang!r}")
    out: list[str] = []
    offs: Offsets = []
    prev_class: CharClass | None = None
    pending_space: list[int] | None = None
    keep_ideo = lang == "ja" and opts.keep_ideographic_space
    for start, end in _clusters(text):
        chunk = text[start:end]
        if chunk.isspace() and not (keep_ideo and chunk == IDEOGRAPHIC_SPACE):
            if pending_space is None:
                pending_space = [start, end]
            else:
                pending_space[1] = end
            continue
        if keep_ideo and chunk == IDEOGRAPHIC_SPACE:
            norm = chunk
        elif lang == "ja":
            norm = unicodedata.normalize("NFKC", chunk)
        else:
            norm = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", chunk).casefold())
            norm = norm.translate(_SINGLE_QUOTES).translate(_DOUBLE_QUOTES).translate(_EN_DASHES)
        if pending_space is not None:
            if out:
                out.append(" ")
                offs.append((pending_space[0], pending_space[1]))
            pending_space = None
        for ch in norm:
            if ch.isspace() and not (keep_ideo and ch == IDEOGRAPHIC_SPACE):
                if out and out[-1] != " ":
                    out.append(" ")
                    offs.append((start, end))
                continue
            if lang == "ja":
                if ch in _WAVE_FAMILY:
                    ch = WAVE_DASH
                elif ch in _DASH_FAMILY and prev_class in _KANA_FOR_DASH:
                    ch = PROLONGED_SOUND_MARK
                if opts.fold_kana:
                    ch = fold_kana(ch)
            out.append(ch)
            offs.append((start, end))
            prev_class = classify_codepoint(ord(ch))
    while out and out[-1] == " ":
        out.pop()
        offs.pop()
    if lang == "en" and (opts.strip_possessive or opts.unify_hyphen_space):
        out, offs = _en_options_with_offsets(out, offs, opts)
    return "".join(out), offs


def _en_options_with_offsets(
    chars: list[str], offs: Offsets, opts: NormalizeOptions
) -> tuple[list[str], Offsets]:
    text = "".join(chars)
    drop: set[int] = set()
    if opts.strip_possessive:
        for m in _POSSESSIVE_RE.finditer(text):
            drop.update(range(m.start(), m.end()))
    if opts.unify_hyphen_space:
        for m in _HYPHEN_BETWEEN_LETTERS_RE.finditer(text):
            chars[m.start()] = " "
    kept = [(c, o) for i, (c, o) in enumerate(zip(chars, offs, strict=True)) if i not in drop]
    # Collapse spaces that the removals may have made adjacent.
    out: list[str] = []
    out_offs: Offsets = []
    for c, o in kept:
        if c == " " and (not out or out[-1] == " "):
            continue
        out.append(c)
        out_offs.append(o)
    while out and out[-1] == " ":
        out.pop()
        out_offs.pop()
    return out, out_offs


def raw_span(offsets: Offsets, start: int, end: int) -> tuple[int, int]:
    """Map a ``[start, end)`` span of a match form back to the raw text."""
    if not 0 <= start < end <= len(offsets):
        raise ValueError("span outside the match form")
    return offsets[start][0], offsets[end - 1][1]
