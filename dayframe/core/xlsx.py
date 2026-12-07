"""A small .xlsx writer for DayFrame's reports, so exporting needs no extra package.

It writes what the weekly sheet needs and nothing more: several worksheets of text and
numbers, bold cells, durations shown as hours and minutes, column widths and a frozen
header row. Strings are stored inline, which every spreadsheet program reads.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

MAX_SHEET_NAME = 31
FORBIDDEN_IN_NAMES = set("[]:*?/\\")
MS_PER_DAY = 86_400_000
# Cell styles, by their position in styles.xml.
PLAIN, BOLD, DURATION, WRAP = 0, 1, 2, 3


class Bold(str):
    """A text cell in bold."""


class Duration:
    """Milliseconds shown as [h]:mm; stored as a fraction of a day, as spreadsheets expect."""

    def __init__(self, milliseconds):
        self.milliseconds = max(0, milliseconds)

    @property
    def days(self):
        return self.milliseconds / MS_PER_DAY


def column_name(index):
    """0 -> A, 25 -> Z, 26 -> AA."""
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def _clean(text):
    # XML 1.0 refuses most control characters; tabs and line breaks are kept.
    return "".join(c for c in text if c in "\t\n\r" or ord(c) >= 32)


def sheet_names(names):
    """Valid, distinct worksheet names in order."""
    result = []
    for name in names:
        name = "".join("_" if c in FORBIDDEN_IN_NAMES else c for c in _clean(str(name))).strip("'")
        name = (name or "Sheet")[:MAX_SHEET_NAME]
        base, number = name, 2
        while name.casefold() in (x.casefold() for x in result):
            suffix = " (%d)" % number
            name = base[: MAX_SHEET_NAME - len(suffix)] + suffix
            number += 1
        result.append(name)
    return result


def _cell(reference, value):
    if value is None or value == "":
        return ""
    if isinstance(value, Duration):
        return '<c r="%s" s="%d"><v>%r</v></c>' % (reference, DURATION, value.days)
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return '<c r="%s"><v>%r</v></c>' % (reference, value)
    text = _clean(str(value))
    style = BOLD if isinstance(value, Bold) else WRAP if "\n" in text else PLAIN
    return '<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (
        reference,
        ' s="%d"' % style if style else "",
        escape(text),
    )


def _sheet(rows, widths, freeze):
    parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>']
    parts.append('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">')
    if freeze:
        parts.append(
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
            'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        )
    if widths:
        parts.append("<cols>")
        for index, width in enumerate(widths, 1):
            parts.append('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (index, index, width))
        parts.append("</cols>")
    parts.append("<sheetData>")
    for number, values in enumerate(rows, 1):
        cells = "".join(_cell(column_name(i) + str(number), v) for i, v in enumerate(values))
        parts.append('<row r="%d">%s</row>' % (number, cells))
    parts.append("</sheetData></worksheet>")
    return "".join(parts)


STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="[h]:mm"/></numFmts>'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="4">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
    '<alignment wrapText="1" vertical="top"/></xf>'
    "</cellXfs>"
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>"
)


def write(path, sheets, freeze_from=1):
    """Write sheets [(name, rows, widths), ...] to path; sheets from index freeze_from on get a
    frozen header row. The file is written next to its destination and then moved there, so a
    failure never leaves half a workbook behind."""
    path = Path(path)
    names = sheet_names(name for name, _, _ in sheets)
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    ]
    workbook = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
    ]
    relations = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    ]
    for index, name in enumerate(names, 1):
        content_types.append(
            '<Override PartName="/xl/worksheets/sheet%d.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            % index
        )
        workbook.append(
            '<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name, {'"': "&quot;"}), index, index)
        )
        relations.append(
            '<Relationship Id="rId%d" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet%d.xml"/>' % (index, index)
        )
    relations.append(
        '<Relationship Id="rId%d" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/></Relationships>' % (len(names) + 1)
    )
    content_types.append("</Types>")
    workbook.append("</sheets></workbook>")
    root_relations = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    temporary = path.with_name("." + path.name + ".partial")
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "".join(content_types))
            archive.writestr("_rels/.rels", root_relations)
            archive.writestr("xl/workbook.xml", "".join(workbook))
            archive.writestr("xl/_rels/workbook.xml.rels", "".join(relations))
            archive.writestr("xl/styles.xml", STYLES)
            for index, (_, rows, widths) in enumerate(sheets, 1):
                archive.writestr(
                    "xl/worksheets/sheet%d.xml" % index, _sheet(rows, widths, index - 1 >= freeze_from)
                )
        os.replace(temporary, path)
    except PermissionError as exc:
        raise ValueError("Close " + path.name + " in your spreadsheet program and try again.") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return path
