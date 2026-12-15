"""CSV/TSV with byte-exact round trips.

A small RFC 4180 tokenizer records the raw span of every field, so export rewrites only the
target fields and leaves every other byte (quoting, line endings, BOM) as it was.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import ValidationError
from ..formats.base import (
    ExtractResult,
    FormatProfile,
    encode_like,
    map_columns,
    rows_to_segments,
)
from ..formats.tables import sniff_delimiter
from ..text.encoding import decode_bytes


@dataclass(frozen=True, slots=True)
class Field:
    start: int
    end: int
    value: str


@dataclass(frozen=True, slots=True)
class Record:
    fields: list[Field]
    end: int  # offset just before the line terminator (or end of text)


def tokenize(text: str, delimiter: str) -> list[Record]:
    records: list[Record] = []
    i, n = 0, len(text)
    while i < n:
        fields: list[Field] = []
        while True:
            start = i
            if i < n and text[i] == '"':
                i += 1
                parts: list[str] = []
                while True:
                    j = text.find('"', i)
                    if j < 0:
                        raise ValidationError("unterminated quoted field in CSV")
                    parts.append(text[i:j])
                    if j + 1 < n and text[j + 1] == '"':
                        parts.append('"')
                        i = j + 2
                        continue
                    i = j + 1
                    break
                value = "".join(parts)
                # Tolerate junk after a closing quote up to the delimiter.
                while i < n and text[i] not in (delimiter, "\r", "\n"):
                    value += text[i]
                    i += 1
            else:
                while i < n and text[i] not in (delimiter, "\r", "\n"):
                    i += 1
                value = text[start:i]
            fields.append(Field(start, i, value))
            if i < n and text[i] == delimiter:
                i += 1
                continue
            break
        end = i
        if i < n and text[i] == "\r":
            i += 1
        if i < n and text[i] == "\n":
            i += 1
        records.append(Record(fields, end))
    return records


def quote(value: str, delimiter: str) -> str:
    if any(ch in value for ch in (delimiter, '"', "\r", "\n")) or value != value.strip():
        return '"' + value.replace('"', '""') + '"'
    return value


def _decode(data: bytes) -> tuple[str, str, bool]:
    decoded = decode_bytes(data)
    return decoded.text, decoded.encoding, decoded.had_bom


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    text, encoding, had_bom = _decode(data)
    delimiter = sniff_delimiter(text, "." + filename.rsplit(".", 1)[-1])
    records = tokenize(text, delimiter)
    rows = [[f.value if f.value != "" else None for f in r.fields] for r in records]
    cmap = map_columns(rows, profile, source_lang)
    warnings: list[str] = []
    if cmap is None:
        return ExtractResult("csv", [], profile.to_dict(), encoding, ["no source-language column found"])
    segments = rows_to_segments(
        rows,
        cmap,
        sheet=None,
        key_prefix="row",
        used={},
        warnings=warnings,
        length_unit=profile.length_unit.value if profile.length_unit else None,
    )
    resolved = profile.to_dict()
    resolved.update(
        {
            "format": "csv",
            "header_row": cmap.header_row,
            "columns": cmap.describe(),
            "delimiter": delimiter,
            "had_bom": had_bom,
            "target_col": cmap.target,
        }
    )
    return ExtractResult("csv", segments, resolved, encoding, warnings)


def render(
    data: bytes,
    profile: dict[str, Any],
    targets: dict[int, tuple[int | None, str]],
) -> bytes:
    """``targets`` maps record index → (target column or None, text)."""
    text, encoding, _ = _decode(data)
    delimiter = profile.get("delimiter", ",")
    records = tokenize(text, delimiter)
    width = max((len(r.fields) for r in records), default=0)
    edits: list[tuple[int, int, str]] = []
    header_row = int(profile.get("header_row") or 0)
    lang_header = profile.get("target_header") or "Target"
    new_col = profile.get("target_col")
    if new_col is None:
        new_col = width
    for idx, record in enumerate(records):
        col = new_col
        value: str | None = None
        if idx in targets:
            value = targets[idx][1]
        elif header_row and idx == header_row - 1 and profile.get("target_col") is None:
            value = lang_header
        blank = len(record.fields) == 1 and record.fields[0].start == record.fields[0].end
        if value is None:
            if profile.get("target_col") is None and not blank and len(record.fields) < col + 1:
                edits.append((record.end, record.end, delimiter * (col + 1 - len(record.fields))))
            continue
        if col < len(record.fields):
            fld = record.fields[col]
            if fld.value == value:
                continue
            edits.append((fld.start, fld.end, quote(value, delimiter)))
        else:
            padding = delimiter * (col - len(record.fields) + 1)
            edits.append((record.end, record.end, padding + quote(value, delimiter)))
    out = text
    for start, end, new in sorted(edits, reverse=True):
        out = out[:start] + new + out[end:]
    return encode_like(data, out, encoding)
