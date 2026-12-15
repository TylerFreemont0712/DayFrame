"""GNU gettext catalogues (.po, .pot).

Each entry is a segment keyed by its ``msgid`` (``msgctxt::msgid`` when it has a context).
Translator comments, extracted comments and source references go into the notes. Existing
``msgstr`` values are imported as targets (unless they are empty or the entry is fuzzy).
Plural entries give one segment per form (``…[0]``, ``…[1]``). Export rewrites only the
``msgstr`` lines and drops the ``fuzzy`` flag of entries it fills; everything else is kept.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Final

from ..errors import ValidationError
from ..formats.base import ExtractedSegment, ExtractResult, FormatProfile, encode_like
from ..text.encoding import decode_bytes

_KEYWORD: Final = re.compile(r"^(msgctxt|msgid_plural|msgid|msgstr(?:\[(\d+)\])?)\s+(\".*\")\s*$")
_CONT: Final = re.compile(r"^\s*(\".*\")\s*$")
_ESCAPES: Final = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "v": "\v",
}


def _unquote(token: str) -> str:
    body = token[1:-1]
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), body)


def _quote(text: str) -> str:
    out = text.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t").replace("\r", "\\r")
    return '"' + out.replace("\n", "\\n") + '"'


@dataclass
class _Entry:
    start: int  # first line (comments included)
    end: int  # one past the last line
    comments: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    obsolete: bool = False
    fields: dict[str, str] = field(default_factory=dict)
    #: line ranges [first, last) of each msgstr / msgstr[n] field
    spans: dict[str, tuple[int, int]] = field(default_factory=dict)


def _entries(lines: list[str]) -> list[_Entry]:
    entries: list[_Entry] = []
    cur: _Entry | None = None
    field_name: str | None = None
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.strip()
        if not line:
            if cur is not None and cur.fields:
                cur.end = i
                entries.append(cur)
                cur = None
            field_name = None
            i += 1
            continue
        if cur is None:
            cur = _Entry(i, i)
        if line.startswith("#~"):
            cur.obsolete = True
        elif line.startswith("#,"):
            cur.flags.update(f.strip() for f in line[2:].split(","))
        elif line.startswith("#"):
            cur.comments.append(line)
        else:
            m = _KEYWORD.match(line)
            if m:
                field_name = m.group(1)
                if field_name in cur.fields and field_name == "msgid":
                    raise ValidationError(f"line {i + 1}: msgid without a blank line before it")
                cur.fields[field_name] = _unquote(m.group(3))
                if field_name.startswith("msgstr"):
                    cur.spans[field_name] = (i, i + 1)
            else:
                cm = _CONT.match(line)
                if cm is None or field_name is None:
                    raise ValidationError(f"line {i + 1}: cannot read {raw!r}")
                cur.fields[field_name] += _unquote(cm.group(1))
                if field_name in cur.spans:
                    cur.spans[field_name] = (cur.spans[field_name][0], i + 1)
        i += 1
    if cur is not None and cur.fields:
        cur.end = len(lines)
        entries.append(cur)
    return entries


def _key(text: str) -> str:
    """The msgid as a key, shortened (with a hash) when very long."""
    if len(text) <= 200:
        return text
    return text[:180] + "#" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def _notes(entry: _Entry) -> str | None:
    parts = []
    for c in entry.comments:
        if c.startswith("#."):
            parts.append(c[2:].strip())
        elif c.startswith("#:"):
            parts.append("ref: " + c[2:].strip())
        elif c.startswith("#|"):
            continue
        else:
            parts.append(c[1:].strip())
    return "\n".join(p for p in parts if p) or None


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    decoded = decode_bytes(data)
    lines = decoded.text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    segments: list[ExtractedSegment] = []
    for entry in _entries(lines):
        msgid = entry.fields.get("msgid")
        if entry.obsolete or not msgid:
            continue  # the header entry, and obsolete ones
        ctx = entry.fields.get("msgctxt")
        key = _key(f"{ctx}::{msgid}" if ctx is not None else msgid)
        fuzzy = "fuzzy" in entry.flags
        notes = _notes(entry)
        if "msgid_plural" in entry.fields:
            forms = sorted((n for n in entry.fields if n.startswith("msgstr[")), key=lambda n: int(n[7:-1]))
            for name in forms or ["msgstr[0]", "msgstr[1]"]:
                n = int(name[7:-1])
                source = msgid if n == 0 else entry.fields["msgid_plural"]
                target = entry.fields.get(name) or None
                segments.append(
                    ExtractedSegment(
                        key=f"{key}[{n}]",
                        source=source,
                        locator={"entry": msgid, "ctx": ctx, "form": n},
                        target=None if fuzzy else target,
                        notes=notes,
                    )
                )
            continue
        target = entry.fields.get("msgstr") or None
        segments.append(
            ExtractedSegment(
                key=key,
                source=msgid,
                locator={"entry": msgid, "ctx": ctx},
                target=None if fuzzy else target,
                notes=notes,
            )
        )
    resolved = profile.to_dict()
    resolved.update({"format": "po", "source_lang": source_lang})
    return ExtractResult("po", segments, resolved, decoded.encoding, [])


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    decoded = decode_bytes(data)
    bom = decoded.text.startswith("\ufeff")
    newline = "\r\n" if "\r\n" in decoded.text else "\n"
    lines = decoded.text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    wanted: dict[tuple[str, str | None, int | None], str] = {}
    for loc, text in targets:
        form = loc.get("form")
        wanted[(str(loc["entry"]), loc.get("ctx"), int(form) if form is not None else None)] = text
    edits: list[tuple[int, int, list[str]]] = []
    for entry in _entries(lines):
        msgid = entry.fields.get("msgid")
        if entry.obsolete or not msgid:
            continue
        ctx = entry.fields.get("msgctxt")
        filled = False
        for name, (first, last) in sorted(entry.spans.items()):
            form = int(name[7:-1]) if name.startswith("msgstr[") else None
            new = wanted.get((msgid, ctx, form))
            if new is None:
                continue
            edits.append((first, last, [f"{name} {_quote(new)}"]))
            filled = True
        if filled and "fuzzy" in entry.flags:
            for i in range(entry.start, entry.end):
                if lines[i].strip().startswith("#,"):
                    flags = [
                        f.strip()
                        for f in lines[i].strip()[2:].split(",")
                        if f.strip() and f.strip() != "fuzzy"
                    ]
                    edits.append((i, i + 1, [f"#, {', '.join(flags)}"] if flags else []))
    for first, last, replacement in sorted(edits, reverse=True):
        lines[first:last] = replacement
    text = newline.join(lines)
    return encode_like(data, ("\ufeff" if bom else "") + text, decoded.encoding)
