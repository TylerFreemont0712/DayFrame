"""xlsx import/export. Export loads the original workbook and writes only target cells.

openpyxl rewrites the package on save, so the output is equivalent rather than
byte-identical: cell values, styles, merged cells and sheet order are kept; charts,
images and pivot tables that openpyxl cannot read are not (documented in the README).
"""

from __future__ import annotations

import io
from typing import Any

from ..errors import ValidationError
from ..formats.base import (
    ExtractedSegment,
    ExtractResult,
    FormatProfile,
    map_columns,
    rows_to_segments,
)
from ..formats.tables import column_letter, read_xlsx_bytes


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    sheets = read_xlsx_bytes(data)
    wanted = set(profile.sheets)
    if wanted:
        missing = wanted - {s.name for s in sheets}
        if missing:
            raise ValidationError(f"sheets not found: {sorted(missing)}")
    segments: list[ExtractedSegment] = []
    warnings: list[str] = []
    used: dict[str, int] = {}
    columns: dict[str, Any] = {}
    multi = len([s for s in sheets if not wanted or s.name in wanted]) > 1
    for sheet in sheets:
        if wanted and sheet.name not in wanted:
            continue
        cmap = map_columns(sheet.rows, profile, source_lang)
        if cmap is None:
            warnings.append(f"sheet {sheet.name!r}: no source-language column, skipped")
            continue
        columns[sheet.name] = {**cmap.describe(), "target_col": cmap.target, "width": sheet.width}
        prefix = f"{sheet.name}!" if multi else "row"
        segments.extend(
            rows_to_segments(
                sheet.rows,
                cmap,
                sheet=sheet.name,
                key_prefix=prefix,
                used=used,
                warnings=warnings,
                length_unit=profile.length_unit.value if profile.length_unit else None,
            )
        )
    resolved = profile.to_dict()
    resolved.update({"format": "xlsx", "sheet_columns": columns})
    return ExtractResult("xlsx", segments, resolved, None, warnings)


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    """``targets``: (locator, text) pairs. A sheet without a target column gets one."""
    import openpyxl

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data))
    except Exception as exc:
        raise ValidationError(f"cannot open the original workbook: {exc}") from exc
    sheet_columns: dict[str, Any] = profile.get("sheet_columns", {})
    new_cols: dict[str, int] = {}
    for sheet_name, info in sheet_columns.items():
        if info.get("target_col") is None and sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            col = int(info.get("width") or ws.max_column)
            new_cols[sheet_name] = col
            header_row = int(info.get("header_row") or 0)
            if header_row:
                ws.cell(row=header_row, column=col + 1).value = profile.get("target_header", "Target")
    for locator, text in targets:
        target_sheet = str(locator.get("sheet"))
        if target_sheet not in wb.sheetnames:
            continue
        ws = wb[target_sheet]
        target_col: int | None = locator.get("col")
        if target_col is None:
            target_col = new_cols.get(target_sheet)
        if target_col is None:
            continue
        ws.cell(row=int(locator["row"]) + 1, column=int(target_col) + 1).value = text
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def column_name(index: int) -> str:
    return column_letter(index)
