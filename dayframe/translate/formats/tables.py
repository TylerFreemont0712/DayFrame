"""Reading tabular files (csv / tsv / xlsx) into plain string grids.

Shared by glossary import (§7.5) and document import (§16). Cell values are returned as
strings exactly as stored (numbers are formatted without a trailing ``.0``); empty cells
are ``None``.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import ValidationError
from ..text.encoding import decode_bytes

Cell = str | None


@dataclass(frozen=True, slots=True)
class Sheet:
    name: str
    rows: list[list[Cell]]

    @property
    def width(self) -> int:
        return max((len(r) for r in self.rows), default=0)


def cell_text(value: Any) -> Cell:
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value)
    return text if text != "" else None


def sniff_delimiter(text: str, suffix: str) -> str:
    if suffix.lower() == ".tsv":
        return "\t"
    first = text.split("\n", 1)[0]
    return "\t" if first.count("\t") > first.count(",") else ","


def read_csv_text(text: str, *, delimiter: str = ",", name: str = "csv") -> Sheet:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = [[c if c != "" else None for c in row] for row in reader]
    return Sheet(name, rows)


def read_csv_bytes(data: bytes, *, suffix: str = ".csv", name: str = "csv") -> tuple[Sheet, str]:
    decoded = decode_bytes(data)
    text = decoded.text
    return read_csv_text(text, delimiter=sniff_delimiter(text, suffix), name=name), decoded.encoding


def read_xlsx_bytes(data: bytes) -> list[Sheet]:
    import openpyxl

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many types for corrupt files
        raise ValidationError(f"cannot read xlsx: {exc}") from exc
    try:
        sheets: list[Sheet] = []
        for ws in wb.worksheets:
            rows = [[cell_text(v) for v in row] for row in ws.iter_rows(values_only=True)]
            while rows and all(c is None for c in rows[-1]):
                rows.pop()
            sheets.append(Sheet(ws.title, rows))
        return sheets
    finally:
        wb.close()


def read_table_file(path: Path) -> tuple[list[Sheet], str | None]:
    """All sheets of a csv/tsv/xlsx file, plus the detected text encoding (csv only)."""
    data = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return read_xlsx_bytes(data), None
    if suffix in (".csv", ".tsv", ".txt"):
        sheet, encoding = read_csv_bytes(data, suffix=suffix, name=path.stem)
        return [sheet], encoding
    raise ValidationError(f"unsupported table format: {suffix or path.name}")


_LETTERS = re.compile(r"^[A-Za-z]{1,3}$")


def column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def resolve_column(ref: str | int, headers: Sequence[Cell] | None) -> int:
    """A column given as a 0-based index, a letter (``C``) or a header name."""
    if isinstance(ref, int):
        if ref < 0:
            raise ValidationError(f"negative column index {ref}")
        return ref
    ref = ref.strip()
    if headers is not None:
        folded = [(h or "").strip().casefold() for h in headers]
        if ref.casefold() in folded:
            return folded.index(ref.casefold())
    if ref.isdigit():
        return int(ref)
    if _LETTERS.match(ref):
        idx = 0
        for ch in ref.upper():
            idx = idx * 26 + (ord(ch) - 64)
        return idx - 1
    raise ValidationError(f"unknown column {ref!r}")


def get_cell(row: Sequence[Cell], index: int) -> Cell:
    return row[index] if index < len(row) else None
