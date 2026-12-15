"""Layout changes and how they are written into a translated file (D-139).

A change names its container and what to set there, in points unless said otherwise:
``rect`` [x, y, w, h] to move or resize a slide shape, ``height`` for a Word text box or an Excel
row, ``margins`` [left, top, right, bottom], ``line_spacing`` as a share of single spacing,
``scale`` with ``base`` (the size Office measured, for runs that inherit theirs) for the font,
``rule`` "atLeast" for a Word table row, and for Excel ``width`` (in characters), ``wrap`` and
``shrink``. Wording changes are proposals on their lines, not layout. The same changes are written
into the measuring copy, the review's pictures and the export, in the order they were made, so a
later change to the same thing wins.
"""

from __future__ import annotations

import io
import re
from copy import copy
from dataclasses import asdict, dataclass, field
from typing import Any

EMU_PER_POINT = 12700
LAYOUT_KINDS = ("spacing", "box", "font")


@dataclass
class Change:
    container: str
    fmt: str
    kind: str  # spacing, box, font, wording
    where: dict[str, Any]
    values: dict[str, Any] = field(default_factory=dict)
    before: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    segment_id: int | None = None  # wording: the line, with values["target"]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Change:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


def _emu(points: float) -> int:
    return int(round(float(points) * EMU_PER_POINT))


def _half(size: float) -> float:
    """Font sizes in half points, as Office keeps them."""
    return max(1.0, round(float(size) * 2) / 2)


def apply(fmt: str, data: bytes, changes: list[Change], profile: dict[str, Any] | None = None) -> bytes:
    """``data`` with the layout ``changes`` written in. Changes of other kinds are skipped."""
    layout = [c for c in changes if c.kind in LAYOUT_KINDS]
    if not layout:
        return data
    if fmt == "pptx":
        return _pptx(data, layout)
    if fmt == "docx":
        return _docx(data, layout)
    if fmt == "xlsx":
        return _xlsx(data, layout)
    return data


# ----------------------------------------------------------------------------- PowerPoint


def _shape(slide: Any, shape_id: int) -> Any:
    from ..preview import _flat

    return next((s for s in _flat(slide.shapes) if int(s.shape_id) == int(shape_id)), None)


def _frames(shape: Any) -> list[Any]:
    """The shape's text frame, or each cell's for a table: (frame, margin holder) pairs."""
    if getattr(shape, "has_table", False) and shape.has_table:
        return [(cell.text_frame, cell) for row in shape.table.rows for cell in row.cells]
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        return [(shape.text_frame, shape.text_frame)]
    return []


def _pptx(data: bytes, changes: list[Change]) -> bytes:
    from pptx import Presentation
    from pptx.util import Emu, Pt

    prs = Presentation(io.BytesIO(data))
    for change in changes:
        where, values = change.where, change.values
        number = int(where.get("slide") or 0)
        if not 1 <= number <= len(prs.slides):
            continue
        shape = _shape(prs.slides[number - 1], int(where["shape"]))
        if shape is None:
            continue
        if "rect" in values:
            x, y, w, h = values["rect"]
            shape.left, shape.top, shape.width, shape.height = (Emu(_emu(v)) for v in (x, y, w, h))
        for frame, holder in _frames(shape):
            if "margins" in values:
                left, top, right, bottom = values["margins"]
                holder.margin_left, holder.margin_top = Emu(_emu(left)), Emu(_emu(top))
                holder.margin_right, holder.margin_bottom = Emu(_emu(right)), Emu(_emu(bottom))
            for paragraph in frame.paragraphs:
                if "line_spacing" in values:
                    paragraph.line_spacing = float(values["line_spacing"])
                if "scale" in values:
                    base = values.get("base")
                    for run in paragraph.runs:
                        size = run.font.size.pt if run.font.size is not None else base
                        if size:
                            run.font.size = Pt(_half(size * float(values["scale"])))
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


# ----------------------------------------------------------------------------- Word

WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
VML = "urn:schemas-microsoft-com:vml"


def _word_places(parts: list[Any]) -> dict[str, Any]:
    """Container key → element, numbered as the reader numbers them: ``TB2`` → the text box's
    w:txbxContent, ``T1R2C3`` → the table cell, with a part prefix outside the body."""
    from ..formats import ooxml

    places: dict[str, Any] = {}
    for part in parts:
        prefix = "" if part.kind == "body" else part.name.rsplit("/", 1)[-1].split(".")[0] + "."
        boxes = (b for b in part.root.iter("{%s}txbxContent" % ooxml.W) if not ooxml.in_fallback(b))
        for n, box in enumerate(boxes, start=1):
            places["%sTB%d" % (prefix, n)] = box
        tables = (t for t in part.root.iter("{%s}tbl" % ooxml.W) if not ooxml.in_fallback(t))
        for n, table in enumerate(tables, start=1):
            rows = [r for r in table if ooxml.local(r) == "tr"]
            for r, row in enumerate(rows, start=1):
                cells = [c for c in row if ooxml.local(c) == "tc"]
                for c, cell in enumerate(cells, start=1):
                    places["%sT%dR%dC%d" % (prefix, n, r, c)] = cell
    return places


def _set_child(parent: Any, tag: str, attrs: dict[str, str], first: bool = False) -> Any:
    found = parent.find(tag)
    if found is None:
        found = parent.makeelement(tag, {})
        if first:
            parent.insert(0, found)
        else:
            parent.append(found)
    for k, v in attrs.items():
        found.set(k, v)
    return found


# Schema order of the paragraph and run properties the fit writes, so Word reads the file.
P_ORDER = (
    "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs "
    "suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi "
    "adjustRightInd snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection "
    "textAlignment textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange"
).split()
R_ORDER = (
    "rStyle rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint noProof snapToGrid "
    "vanish webHidden color spacing w kern position sz szCs highlight u effect bdr shd fitText vertAlign rtl cs "
    "em lang eastAsianLayout specVanish oMath"
).split()


def _set_ordered(parent: Any, tag: str, attrs: dict[str, str], order: list[str]) -> Any:
    """Like _set_child, but a new child goes where the schema puts it."""
    from ..formats import ooxml

    found = parent.find(tag)
    if found is None:
        found = parent.makeelement(tag, {})
        rank = order.index(ooxml.local(found))
        later = next(
            (
                i
                for i, child in enumerate(parent)
                if ooxml.local(child) in order and order.index(ooxml.local(child)) > rank
            ),
            None,
        )
        if later is None:
            parent.append(found)
        else:
            parent.insert(later, found)
    for k, v in attrs.items():
        found.set(k, v)
    return found


def _word_runs(element: Any, values: dict[str, Any]) -> None:
    """Line spacing and font size of the paragraphs in a text box, cell or body. Both take the
    paragraphs off the page's line grid: in a document with one (as Japanese Word makes them)
    every line otherwise keeps the grid's height whatever its spacing or font."""
    from ..formats import ooxml

    w = "{%s}" % ooxml.W
    for p in element.iter(w + "p"):
        if ooxml.in_fallback(p):
            continue
        if "line_spacing" in values or "scale" in values:
            ppr = _set_child(p, w + "pPr", {}, first=True)
            _set_ordered(ppr, w + "snapToGrid", {w + "val": "0"}, P_ORDER)
        if "line_spacing" in values:
            _set_ordered(
                ppr,
                w + "spacing",
                {w + "line": str(round(240 * float(values["line_spacing"]))), w + "lineRule": "auto"},
                P_ORDER,
            )
        if "scale" in values:
            for r in p.iter(w + "r"):
                rpr = r.find(w + "rPr")
                sz = rpr.find(w + "sz") if rpr is not None else None
                size = float(sz.get(w + "val")) / 2 if sz is not None else values.get("base")
                if not size:
                    continue
                half = str(int(_half(size * float(values["scale"])) * 2))
                rpr = _set_child(r, w + "rPr", {}, first=True)
                _set_ordered(rpr, w + "sz", {w + "val": half}, R_ORDER)
                _set_ordered(rpr, w + "szCs", {w + "val": half}, R_ORDER)


def _word_box(txbx: Any, values: dict[str, Any]) -> None:
    """The drawing round a text box: its height and inner margins, in the DrawingML shape and
    the old VML copy kept for older readers."""
    from ..formats import ooxml

    shape = next((a for a in txbx.iterancestors() if ooxml.local(a) == "wsp"), None)
    holder = next((a for a in txbx.iterancestors() if ooxml.local(a) in ("anchor", "inline")), None)
    if "height" in values:
        cy = str(_emu(values["height"]))
        if holder is not None:
            extent = holder.find("{%s}extent" % WP)
            if extent is not None:
                extent.set("cy", cy)
        if shape is not None:
            for ext in shape.iter("{%s}ext" % ooxml.A):
                if ext.get("cy") is not None:
                    ext.set("cy", cy)
    if "margins" in values and shape is not None:
        body = shape.find("{%s}bodyPr" % WPS)
        if body is not None:
            for name, value in zip(("lIns", "tIns", "rIns", "bIns"), values["margins"]):
                body.set(name, str(_emu(value)))
    alternate = next((a for a in txbx.iterancestors() if ooxml.local(a) == "AlternateContent"), None)
    if alternate is None:
        return
    for vml in alternate.iter("{%s}shape" % VML, "{%s}rect" % VML):
        style = vml.get("style") or ""
        if "height" in values:
            style = re.sub(r"height:[^;]*", "height:%gpt" % round(float(values["height"]), 2), style)
            vml.set("style", style)
        textbox = vml.find("{%s}textbox" % VML)
        if "margins" in values and textbox is not None:
            left, top, right, bottom = values["margins"]
            textbox.set("inset", "%gpt,%gpt,%gpt,%gpt" % (left, top, right, bottom))


def _docx(data: bytes, changes: list[Change]) -> bytes:
    from ..formats import docxfmt, ooxml

    doc = docxfmt._open(data)
    parts = docxfmt._parts(doc)
    places = _word_places(parts)
    paragraphs = None
    w = "{%s}" % ooxml.W
    for change in changes:
        values = change.values
        if change.container == "pages":
            if paragraphs is None:
                paragraphs = {(p.part, p.index): p.element for p in docxfmt._paragraphs(doc, parts)}
            for part, index in values.get("paragraphs") or ():
                p = paragraphs.get((part, int(index)))
                if p is None:
                    continue
                _word_runs(p, values)
                if "after" in values:
                    ppr = _set_child(p, w + "pPr", {}, first=True)
                    _set_child(ppr, w + "spacing", {w + "after": str(round(float(values["after"]) * 20))})
            continue
        place = places.get(change.container)
        if place is None:
            continue
        if ooxml.local(place) == "txbxContent":
            _word_box(place, values)
        elif values.get("rule"):
            row = place.getparent()
            trpr = _set_child(row, w + "trPr", {}, first=True)
            height = trpr.find(w + "trHeight")
            if height is not None:
                height.set(w + "hRule", str(values["rule"]))
        _word_runs(place, values)
    for part in parts:
        part.save()
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ----------------------------------------------------------------------------- Excel


def _xlsx(data: bytes, changes: list[Change]) -> bytes:
    import openpyxl
    from openpyxl.utils import get_column_letter

    book = openpyxl.load_workbook(io.BytesIO(data))
    for change in changes:
        where, values = change.where, change.values
        if where.get("sheet") not in book.sheetnames:
            continue
        sheet = book[where["sheet"]]
        row, col = int(where["row"]), int(where["col"])
        cell = sheet.cell(row=row, column=col)
        if "width" in values:
            sheet.column_dimensions[get_column_letter(col)].width = float(values["width"])
        if "height" in values:
            sheet.row_dimensions[row].height = float(values["height"])
        if "wrap" in values or "shrink" in values:
            align = copy(cell.alignment)
            align.wrap_text = bool(values.get("wrap", align.wrap_text))
            align.shrink_to_fit = bool(values.get("shrink", align.shrink_to_fit)) and not align.wrap_text
            cell.alignment = align
        if "scale" in values:
            size = cell.font.size or values.get("base")
            if size:
                font = copy(cell.font)
                font.size = _half(float(size) * float(values["scale"]))
                cell.font = font
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
