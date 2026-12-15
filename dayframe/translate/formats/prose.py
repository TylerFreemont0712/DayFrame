"""Prose documents as blocks, split into sentence segments, and rebuilt on export.

Every document reader (docx, pptx, pdf, html, odf, ocr) turns its file into **blocks**:
a paragraph, heading, list item, table cell, caption or speaker note, each with a ``ref``
saying where it lives in the file. :func:`segments_from_blocks` splits each block into
sentences (or keeps it whole) and records the character span of each segment in its
locator, so :func:`rebuild` can put translated sentences back into the block text, with
the spacing the target language wants, whatever was or was not translated.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from ..formats.base import ExtractedSegment
from ..formats.jsonfmt import _translatable
from ..text.segment import SEGMENTER_VERSION, Span, split_sentences

Segmentation = Literal["auto", "paragraph", "sentence"]
#: Block kinds and the context class each one gives its segments (config.CONTEXT_CLASSES).
KIND_CLASS: Final[dict[str, str]] = {
    "heading": "heading",
    "title": "heading",
    "body": "body",
    "list_item": "list_item",
    "table_cell": "table_cell",
    "caption": "caption",
    "notes": "speaker_notes",
    "footnote": "body",
    "header": "body",
    "footer": "body",
    "button": "ui_button",
    "label": "ui_label",
    "dialogue": "dialogue",
    # storyboards and scripts read by OCR
    "narration": "narration",
    "action": "body",
    "note": "body",
    "picture_text": "caption",
    "sfx": "other",
}
_WS: Final = re.compile(r"[ \t\r\n\f\v]+")
_G_TAG: Final = re.compile(r"<(/?)g\d+>")
_ANY_TAG: Final = re.compile(r"</?g\d+>|<x\d+/>")


@dataclass(frozen=True, slots=True)
class Block:
    """One piece of running text in a document."""

    key: str
    text: str
    ref: dict[str, Any]
    kind: str = "body"
    #: False when the text carries inline tags (``<g1>…</g1>``) a sentence split could cut.
    splittable: bool = True
    notes: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def collapse_ws(text: str) -> str:
    """Runs of ASCII whitespace become one space (HTML/XML text), ends trimmed."""
    return _WS.sub(" ", text).strip()


def _open_tags(text: str) -> int:
    """How many ``<gN>`` tags are still open at the end of ``text``."""
    depth = 0
    for m in _G_TAG.finditer(text):
        depth += -1 if m.group(1) else 1
    return depth


def plain(text: str) -> str:
    """``text`` without inline tags."""
    return _ANY_TAG.sub("", text)


def sentence_spans(text: str, lang: str, *, split: bool) -> list[Span]:
    """The segments of one block: its sentences, or the whole (trimmed) text.

    A sentence boundary inside an inline tag pair (bold text running over two sentences)
    is not used, so every segment carries whole ``<gN>…</gN>`` pairs."""
    stripped_start = len(text) - len(text.lstrip())
    stripped_end = len(text.rstrip())
    if stripped_end <= stripped_start:
        return []
    whole = Span(stripped_start, stripped_end, text[stripped_start:stripped_end])
    if not split or lang not in ("ja", "en"):
        return [whole]
    spans = split_sentences(text, lang)  # type: ignore[arg-type]
    if not spans:
        return [whole]
    if "<g" not in text:
        return spans
    merged: list[Span] = []
    for span in spans:
        if merged and _open_tags(text[: merged[-1].end]) > 0:
            prev = merged.pop()
            span = Span(prev.start, span.end, text[prev.start : span.end])
        merged.append(span)
    return merged


def segments_from_blocks(
    blocks: Iterable[Block], source_lang: str, segmentation: Segmentation
) -> list[ExtractedSegment]:
    """Sentence (or paragraph) segments for ``blocks``, in order, keys unique."""
    split = segmentation != "paragraph"
    out: list[ExtractedSegment] = []
    used: set[str] = set()
    for block in blocks:
        spans = [
            s
            for s in sentence_spans(block.text, source_lang, split=split and block.splittable)
            if _translatable(plain(s.text), source_lang)
        ]
        for n, span in enumerate(spans, start=1):
            key = block.key if len(spans) == 1 else f"{block.key}.{n}"
            base, i = key, 1
            while key in used:
                i += 1
                key = f"{base}~{i}"
            used.add(key)
            locator = {**block.ref, "start": span.start, "end": span.end}
            out.append(
                ExtractedSegment(
                    key=key,
                    source=span.text,
                    locator=locator,
                    context_class=KIND_CLASS.get(block.kind),
                    notes=block.notes,
                    speaker=block.extra.get("speaker"),
                )
            )
    return out


def resolve_segmentation(profile_value: str | None) -> Segmentation:
    if profile_value in ("paragraph", "sentence"):
        return profile_value  # type: ignore[return-value]
    return "sentence"


def profile_extras(segmentation: Segmentation) -> dict[str, Any]:
    return {"segmentation": segmentation, "segmenter": SEGMENTER_VERSION}


# -------------------------------------------------------------------------------- rebuild
def rebuild(text: str, replacements: Sequence[tuple[int, int, str]], target_lang: str) -> str:
    """``text`` with each ``(start, end, new)`` span replaced, spaced for ``target_lang``.

    English sentences need a space between them where the Japanese source had none
    ("文1。文2。" → "One. Two."); Japanese drops the spaces an English source had between
    two translated sentences ("One. Two." → "一。二。"). Line breaks are always kept."""
    if not replacements:
        return text
    reps = sorted(replacements, key=lambda r: (r[0], r[1]))
    out: list[str] = []
    cursor = 0
    prev_end: int | None = None

    def last_char() -> str:
        for piece in reversed(out):
            if piece:
                return piece[-1]
        return ""

    for start, end, new in reps:
        if start < cursor:  # overlapping spans: keep the first
            continue
        gap = text[cursor:start]
        adjacent = prev_end is not None and prev_end == cursor
        if target_lang == "ja":
            if adjacent and gap and not gap.strip(" \t　"):
                gap = ""  # spaces between two translated sentences
        elif not gap:
            if last_char() and not last_char().isspace():
                gap = " "
        elif gap.strip():  # untranslated text between translated sentences
            if adjacent and not gap[0].isspace():
                gap = " " + gap
            if not gap[-1].isspace():
                gap += " "
        out.append(gap)
        out.append(new)
        cursor = end
        prev_end = end
    tail = text[cursor:]
    if (
        target_lang == "en"
        and tail.strip()
        and not tail[0].isspace()
        and last_char()
        and not last_char().isspace()
    ):
        tail = " " + tail
    out.append(tail)
    return "".join(out)


def group_targets(
    targets: Iterable[tuple[Mapping[str, Any], str]], block_fields: Sequence[str]
) -> dict[tuple[Any, ...], list[tuple[int, int, str]]]:
    """Targets grouped by block: ``{block ref values: [(start, end, text), …]}``."""
    grouped: dict[tuple[Any, ...], list[tuple[int, int, str]]] = {}
    for locator, text in targets:
        ref = tuple(_freeze(locator.get(f)) for f in block_fields)
        if "start" in locator and "end" in locator:
            grouped.setdefault(ref, []).append((int(locator["start"]), int(locator["end"]), text))
        else:  # a whole-block locator from an older import
            grouped.setdefault(ref, []).append((-1, -1, text))
    return grouped


def _freeze(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    return value


def apply_block(text: str, reps: Sequence[tuple[int, int, str]], target_lang: str) -> str:
    """The new text of one block (whole-block targets replace everything)."""
    whole = [r for r in reps if r[0] < 0]
    if whole:
        return whole[-1][2]
    return rebuild(text, reps, target_lang)


def target_lang_of(profile: Mapping[str, Any]) -> str:
    source = str(profile.get("source_lang") or "ja")
    return "en" if source == "ja" else "ja"


__all__ = [
    "KIND_CLASS",
    "Block",
    "Segmentation",
    "apply_block",
    "collapse_ws",
    "group_targets",
    "plain",
    "profile_extras",
    "rebuild",
    "resolve_segmentation",
    "segments_from_blocks",
    "sentence_spans",
    "target_lang_of",
]
