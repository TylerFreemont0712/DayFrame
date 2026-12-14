"""Subtitles: SubRip (.srt) and WebVTT (.vtt).

One cue is one segment (its lines joined with ``\\n``); the timing goes in the notes, so the
translator sees how long the line is on screen. Export writes the translated text into the
same cues and keeps numbering, timing, cue settings, styles and comments as they were.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

from ..formats.base import ExtractedSegment, ExtractResult, FormatProfile, encode_like
from ..formats.jsonfmt import _translatable
from ..text.encoding import decode_bytes

_TIMING: Final = re.compile(
    r"^\s*(?P<start>(?:\d+:)?\d{1,2}:\d{2}[,.]\d{1,3})\s*-->\s*"
    r"(?P<end>(?:\d+:)?\d{1,2}:\d{2}[,.]\d{1,3})(?P<settings>.*)$"
)


@dataclass
class _Cue:
    index: int  # 1-based position in the file
    ident: str | None
    timing_line: int  # line number of the timing line
    text_lines: tuple[int, int]  # [first, last) line numbers of the text
    start: str
    end: str
    text: str


def _seconds(stamp: str) -> float:
    parts = stamp.replace(",", ".").split(":")
    value = 0.0
    for p in parts:
        value = value * 60 + float(p)
    return value


def _cues(lines: list[str]) -> list[_Cue]:
    cues: list[_Cue] = []
    i = 0
    n = len(lines)
    while i < n:
        m = _TIMING.match(lines[i])
        if m is None:
            i += 1
            continue
        ident = (
            lines[i - 1].strip()
            if i > 0 and lines[i - 1].strip() and not _TIMING.match(lines[i - 1])
            else None
        )
        j = i + 1
        while j < n and lines[j].strip():
            j += 1
        text = "\n".join(lines[i + 1 : j])
        cues.append(_Cue(len(cues) + 1, ident, i, (i + 1, j), m.group("start"), m.group("end"), text))
        i = j
    return cues


def _split(text: str) -> tuple[list[str], str]:
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n").split("\n"), newline


def cue_times(data: bytes) -> dict[int, tuple[float, float]]:
    """Each cue's (start, end) in seconds by its 1-based position, for the editor's preview."""
    lines, _nl = _split(decode_bytes(data).text.lstrip("\ufeff"))
    return {cue.index: (_seconds(cue.start), _seconds(cue.end)) for cue in _cues(lines)}


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    decoded = decode_bytes(data)
    lines, _nl = _split(decoded.text.lstrip("﻿"))
    fmt = (
        "vtt"
        if filename.lower().endswith(".vtt")
        or lines[:1] == ["WEBVTT"]
        or (lines and lines[0].startswith("WEBVTT"))
        else "srt"
    )
    segments: list[ExtractedSegment] = []
    used: set[str] = set()
    for cue in _cues(lines):
        if not _translatable(cue.text, source_lang):
            continue
        key = cue.ident if cue.ident and fmt == "vtt" and not cue.ident.isdigit() else f"cue{cue.index}"
        base, k = key, 1
        while key in used:
            k += 1
            key = f"{base}~{k}"
        used.add(key)
        duration = _seconds(cue.end) - _seconds(cue.start)
        segments.append(
            ExtractedSegment(
                key=key,
                source=cue.text,
                locator={"cue": cue.index},
                notes=f"{cue.start} → {cue.end} ({duration:.1f} s)",
                context_class="dialogue",
            )
        )
    resolved = profile.to_dict()
    resolved.update({"format": fmt, "source_lang": source_lang})
    return ExtractResult(fmt, segments, resolved, decoded.encoding, [])  # type: ignore[arg-type]


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    decoded = decode_bytes(data)
    bom = decoded.text.startswith("﻿")
    lines, newline = _split(decoded.text.lstrip("﻿"))
    by_cue = {int(loc["cue"]): text for loc, text in targets if "cue" in loc}
    out: list[str] = []
    cursor = 0
    for cue in _cues(lines):
        new = by_cue.get(cue.index)
        if new is None:
            continue
        first, last = cue.text_lines
        out.extend(lines[cursor:first])
        # A blank line would end the cue: keep the text's lines together.
        out.extend(line for line in new.replace("\r\n", "\n").split("\n") if line.strip())
        cursor = last
    out.extend(lines[cursor:])
    text = newline.join(out)
    return encode_like(data, ("﻿" if bom else "") + text, decoded.encoding)
