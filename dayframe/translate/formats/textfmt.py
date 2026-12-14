"""Plain text and Markdown: one segment per line or per paragraph.

Markdown block prefixes (``#``, ``-``, ``1.``, ``>``) and fenced code blocks are kept out of
the translatable text. Export replaces only the text between the prefix and the trailing
whitespace, so untouched lines are byte-identical.
"""

from __future__ import annotations

import re
from typing import Any, Final

from ..formats.base import ExtractedSegment, ExtractResult, FormatProfile, encode_like
from ..formats.jsonfmt import _translatable
from ..text.encoding import decode_bytes

_MD_PREFIX: Final = re.compile(r"^(\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s*)*)")
_FENCE: Final = re.compile(r"^\s*(```|~~~)")


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _body(line: str, markdown: bool) -> tuple[int, int]:
    content = line.rstrip("\r\n")
    end = len(content.rstrip())
    start = len(content) - len(content.lstrip())
    if markdown:
        m = _MD_PREFIX.match(content)
        if m:
            start = max(start, m.end())
    return start, max(start, end)


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    decoded = decode_bytes(data)
    markdown = (profile.format or "").lower() == "md" or filename.lower().endswith((".md", ".markdown"))
    lines = _lines(decoded.text)
    segments: list[ExtractedSegment] = []
    in_fence = False
    if profile.text_split == "paragraph":
        para: list[int] = []
        groups: list[list[int]] = []
        for i, line in enumerate(lines):
            if markdown and _FENCE.match(line):
                in_fence = not in_fence
                if para:
                    groups.append(para)
                    para = []
                continue
            if in_fence:
                continue
            if line.strip():
                para.append(i)
            elif para:
                groups.append(para)
                para = []
        if para:
            groups.append(para)
        for n, group in enumerate(groups, start=1):
            first = _body(lines[group[0]], markdown)[0]
            parts = [lines[group[0]].rstrip("\r\n")[first:].rstrip()]
            parts += [lines[i].strip() for i in group[1:]]
            source = "\n".join(parts)
            if _translatable(source, source_lang):
                segments.append(
                    ExtractedSegment(key=f"P{n}", source=source, locator={"lines": group, "start": first})
                )
    else:
        for i, line in enumerate(lines):
            if markdown and _FENCE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            start, end = _body(line, markdown)
            source = line[start:end]
            if _translatable(source, source_lang):
                segments.append(
                    ExtractedSegment(
                        key=f"L{i + 1}", source=source, locator={"line": i, "start": start, "end": end}
                    )
                )
    resolved = profile.to_dict()
    resolved.update({"format": "md" if markdown else "txt"})
    return ExtractResult("md" if markdown else "txt", segments, resolved, decoded.encoding, [])


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    decoded = decode_bytes(data)
    lines = _lines(decoded.text)
    for locator, text in sorted(targets, key=lambda t: -int(t[0].get("line", t[0].get("lines", [0])[0]))):
        if "line" in locator:
            i = int(locator["line"])
            line = lines[i]
            lines[i] = line[: int(locator["start"])] + text + line[int(locator["end"]) :]
        else:
            group = [int(x) for x in locator["lines"]]
            first = lines[group[0]]
            ending = first[len(first.rstrip("\r\n")) :] or "\n"
            prefix = first[: int(locator["start"])]
            new_lines = text.split("\n")
            replacement = [prefix + new_lines[0] + ending] + [ln + ending for ln in new_lines[1:]]
            last_ending = lines[group[-1]][len(lines[group[-1]].rstrip("\r\n")) :]
            replacement[-1] = replacement[-1].rstrip("\r\n") + last_ending
            lines[group[0] : group[-1] + 1] = replacement
    return encode_like(data, "".join(lines), decoded.encoding)
