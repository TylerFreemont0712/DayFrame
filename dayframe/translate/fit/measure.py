"""What Office measured, read into containers with their problems (D-139).

Office answers in points (integrations/officefit.py). Each format's lines are grouped by what
they have to fit in: a slide shape or table (by slide and shape id), a Word text box, table cell
or the document's pages (through bookmarks put round each translated paragraph in the measuring
copy), an Excel cell (by sheet, row and column). A container has a problem when its text needs
more room than it has; a shape that grows with its text, and a table, have room down to the
slide's edge or the next shape below them that they did not already touch.
"""

from __future__ import annotations

import io
from collections import defaultdict
from typing import Any

from .model import NOTICES, PROBLEMS, Container, Limits, font_scale, overlaps

EMU_PER_POINT = 12700
MARK = "dfK"


def _pt(value: float) -> str:
    return "%g pt" % round(float(value), 1)


def _percent(scale: float) -> str:
    return "%d%%" % round(scale * 100)


# ----------------------------------------------------------------------------- PowerPoint


def stored_rects(data: bytes) -> dict[tuple[int, int], tuple[float, float, float, float]]:
    """(slide, shape id) → the shape's rectangle as saved in the file, in points. Group members
    are left out: their offsets are inside the group."""
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    out = {}
    for number, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if shape.left is None or shape.width is None:
                continue
            out[(number, int(shape.shape_id))] = tuple(
                int(v) / EMU_PER_POINT for v in (shape.left, shape.top, shape.width, shape.height)
            )
    return out


def _room_below(rect, others, slide_h, gap):
    """How tall a shape at ``rect`` can become before it reaches the slide's edge or a shape
    below it that it did not already touch, and which of the two stops it."""
    x, y, w, h = rect
    limit, by = slide_h - gap, "slide"
    for other in others:
        ox, oy, ow, oh = other
        if overlaps(rect, other) or oy < y + h - 1:
            continue
        if min(x + w, ox + ow) - max(x, ox) > 2 and oy - gap < limit:
            limit, by = oy - gap, "shape"
    return max(h, limit - y), by


def pptx_containers(
    answer: dict[str, Any],
    segments: list[dict[str, Any]],
    limits: Limits,
    stored: dict[tuple[int, int], tuple[float, float, float, float]] | None = None,
) -> list[Container]:
    by_shape: dict[tuple[int, int], list[int]] = defaultdict(list)
    for seg in segments:
        loc = seg["locator"]
        if loc.get("notes") or loc.get("slide") is None or loc.get("shape") is None:
            continue
        by_shape[(int(loc["slide"]), int(loc["shape"]))].append(int(seg["id"]))
    slide_w, slide_h = (float(v) for v in answer["size"])
    tol, out = limits.tolerance, []
    for slide in answer.get("slides") or ():
        number = int(slide["number"])
        shapes = slide.get("shapes") or []
        drawn = {int(s["id"]): tuple(float(v) for v in s["rect"]) for s in shapes if s.get("kind") != "empty"}
        for shape in shapes:
            sid = int(shape["id"])
            segs = by_shape.get((number, sid))
            if not segs or shape.get("kind") not in ("text", "table"):
                continue
            rect = tuple(float(v) for v in shape["rect"])
            others = [r for k, r in drawn.items() if k != sid]
            where = {"slide": number, "shape": sid}
            key = "S%d.sh%d" % (number, sid)
            # What the ladder needs to move or grow it: the other shapes, and whether it is a
            # shape of the slide itself (a group's members are placed inside the group).
            place = {
                "slide": [slide_w, slide_h],
                "others": others,
                "top": stored is None or (number, sid) in stored,
            }
            if shape["kind"] == "table":
                saved = (stored or {}).get((number, sid), rect)
                avail, by = _room_below(saved, others, slide_h, limits.gap)
                c = Container(
                    key, "pptx", "table", where, segs, rect=saved, room=(saved[2], avail), need=(rect[2], rect[3]),
                    extra={"cells": shape.get("cells") or [], **place},
                )  # fmt: skip
                sizes = [cell.get("size") for cell in c.extra["cells"] if cell.get("size")]
                c.size = max(sizes) if sizes else None
                if rect[3] > avail + tol:
                    c.problem = "off-slide" if by == "slide" else "covers"
                    c.scale = font_scale(avail, rect[3])
                    c.note = "The table grows to %s; it has %s before %s." % (
                        _pt(rect[3]), _pt(avail), "the slide's edge" if by == "slide" else "the next shape",
                    )  # fmt: skip
                out.append(c)
                continue
            frame = shape.get("frame") or {}
            ml, mt, mr, mb = (float(v) for v in frame.get("margins") or (0, 0, 0, 0))
            need_w, need_h = (float(v) for v in frame.get("need") or (0, 0))
            autosize = int(frame.get("autosize") or 0)
            wrap = int(frame.get("wrap") or 0) != 0
            kind = {1: "grow", 2: "shrink"}.get(autosize, "box")
            room = (rect[2] - ml - mr, rect[3] - mt - mb)
            c = Container(
                key, "pptx", kind, where, segs, rect=rect, room=room, need=(need_w, need_h),
                size=frame.get("size"), lines=int(frame.get("lines") or 0), margins=(ml, mt, mr, mb),
                spacing=frame.get("spacing"), wrap=wrap, extra=dict(place),
            )  # fmt: skip
            scale = font_scale(room[1], need_h, wrap)
            if not wrap and need_w > room[0]:
                scale = min(scale, font_scale(room[0], need_w, False))
            if kind == "grow":
                avail, by = _room_below(rect, others, slide_h, limits.gap)
                c.room = (room[0], avail - mt - mb)
                if need_h + mt + mb > avail + tol:
                    c.problem = "off-slide" if by == "slide" else "covers"
                    c.scale = font_scale(avail - mt - mb, need_h, wrap)
                    c.note = "It grows to %s; there is %s before %s." % (
                        _pt(need_h + mt + mb), _pt(avail), "the slide's edge" if by == "slide" else "the next shape",
                    )  # fmt: skip
            elif kind == "shrink":
                c.scale = scale
                if scale < limits.font_floor:
                    c.problem = "shrink"
                    c.note = "PowerPoint would shrink it to %s (%s lines at full size)." % (
                        _percent(scale),
                        c.lines,
                    )
            elif need_h > room[1] + tol or (not wrap and need_w > room[0] + tol):
                c.problem, c.scale = "overflow", scale
                c.note = "It needs %s and has %s (%d lines)." % (_pt(need_h), _pt(room[1]), c.lines)
            out.append(c)
    return out


# ----------------------------------------------------------------------------- Word


def _w(name: str) -> str:
    from ..formats import ooxml

    return "{%s}%s" % (ooxml.W, name)


def mark_docx(data: bytes, profile: dict[str, Any], segments: list[dict[str, Any]]) -> tuple[bytes, dict]:
    """``data`` with a bookmark round every paragraph that holds one of ``segments``, so Word
    can say where each one landed. Returns the marked copy and {bookmark: {"key", "container",
    "segments"}}. An older layout (LocForge's first) is not marked; only its pages are counted."""
    from ..formats import docxfmt

    if int(profile.get("layout_version") or docxfmt.LAYOUT_VERSION) != docxfmt.LAYOUT_VERSION:
        return data, {}
    wanted: dict[tuple[str, int], list[int]] = defaultdict(list)
    for seg in segments:
        loc = seg["locator"]
        if "part" in loc and "p" in loc:
            wanted[(str(loc["part"]), int(loc["p"]))].append(int(seg["id"]))
    doc = docxfmt._open(data)
    parts = docxfmt._parts(doc)
    marks: dict[str, dict[str, Any]] = {}
    for para in docxfmt._paragraphs(doc, parts):
        ids = wanted.get((para.part, para.index))
        if not ids:
            continue
        number = len(marks) + 1
        name = "%s%d" % (MARK, number)
        start = para.element.makeelement(
            _w("bookmarkStart"), {_w("id"): str(900000 + number), _w("name"): name}
        )
        end = para.element.makeelement(_w("bookmarkEnd"), {_w("id"): str(900000 + number)})
        ppr = para.element.find(_w("pPr"))
        para.element.insert(0 if ppr is None else list(para.element).index(ppr) + 1, start)
        para.element.append(end)
        marks[name] = {"key": para.key, "container": _container_key(para.key), "segments": ids}
    for part in parts:
        part.save()
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue(), marks


def _container_key(paragraph_key: str) -> str:
    """``TB1P2`` → ``TB1``; ``T2R1C3P1`` → ``T2R1C3``; a body paragraph → ``pages``."""
    prefix, _, key = paragraph_key.rpartition(".")
    head = prefix + "." if prefix else ""
    if key.startswith("TB") and "P" in key[2:]:
        return head + key[: key.rindex("P")]
    if key.startswith("T") and "C" in key and "P" in key:
        return head + key[: key.rindex("P")]
    return "pages"


def docx_containers(
    answer: dict[str, Any],
    marks: dict[str, dict[str, Any]],
    limits: Limits,
    original_pages: int | None = None,
) -> list[Container]:
    tol, out = limits.tolerance, []
    pages = {m.get("name"): int(m.get("page") or 0) for m in answer.get("marks") or ()}
    boxed: set[str] = set()
    for box in answer.get("boxes") or ():
        names = [n for n in box.get("marks") or () if n in marks]
        if not names:
            continue
        boxed.update(names)
        segs = [s for n in names for s in marks[n]["segments"]]
        rect = tuple(float(v) for v in box["rect"])
        ml, mt, mr, mb = (float(v) for v in box.get("margins") or (0, 0, 0, 0))
        room = (rect[2] - ml - mr, rect[3] - mt - mb)
        key = marks[names[0]]["container"]
        c = Container(
            key, "docx", "textbox", {"box": key, "name": box.get("name")}, segs, rect=rect, room=room,
            need=room, size=box.get("size"), margins=(ml, mt, mr, mb), extra={"page": pages.get(names[0], 0)},
        )  # fmt: skip
        if box.get("over"):
            need_h = float(box.get("need") or rect[3]) - mt - mb
            c.need = (room[0], need_h)
            c.problem, c.scale = "overflow", font_scale(room[1], need_h)
            c.note = "The text box needs %s and has %s." % (_pt(need_h), _pt(room[1]))
        out.append(c)
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for mark in answer.get("marks") or ():
        name = mark.get("name")
        if name in marks and mark.get("table") and int(mark.get("rule") or 0) == 2 and name not in boxed:
            rows[marks[name]["container"]].append(mark)
    for key, found in rows.items():
        width, height = (float(v) for v in found[0]["cell"])
        need = 0.0
        for mark in found:
            size = float(mark.get("size") or 11)
            line = float(mark.get("spacing") or 0) or size * 1.2
            need += int(mark.get("lines") or 1) * line
        segs = [s for m in found for s in marks[m["name"]]["segments"]]
        c = Container(
            key, "docx", "row", {"cell": key}, segs, room=(width, height), need=(width, need),
            size=found[0].get("size"), lines=sum(int(m.get("lines") or 1) for m in found),
            extra={"page": int(found[0].get("page") or 0)},
        )  # fmt: skip
        if need > height + tol:
            c.problem, c.scale = "cut", font_scale(height, need)
            c.note = "The row is fixed at %s; its text needs about %s." % (_pt(height), _pt(need))
        out.append(c)
    pages = int(answer.get("pages") or 0)
    if limits.keep_pages and original_pages and pages > original_pages:
        segs = [s for n, m in marks.items() if m["container"] == "pages" for s in m["segments"]]
        c = Container(
            "pages", "docx", "pages", {}, segs, room=(0, float(original_pages)), need=(0, float(pages)),
            problem="pages", note="It runs to %d pages; the original has %d." % (pages, original_pages),
        )  # fmt: skip
        out.append(c)
    return out


# ----------------------------------------------------------------------------- Excel


def xlsx_cells(data: bytes, profile: dict[str, Any], segments: list[dict[str, Any]]) -> dict:
    """(sheet, row, column), 1-based → the segments whose translation is written there, by
    the same rule as the writer (a sheet without a target column gets one after the last)."""
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
    try:
        added = {}
        for name, info in (profile.get("sheet_columns") or {}).items():
            if info.get("target_col") is None and name in book.sheetnames:
                added[name] = int(info.get("width") or book[name].max_column)
        cells: dict[tuple[str, int, int], list[int]] = defaultdict(list)
        for seg in segments:
            loc = seg["locator"]
            sheet = str(loc.get("sheet"))
            col = loc.get("col")
            if col is None:
                col = added.get(sheet)
            if sheet not in book.sheetnames or col is None or loc.get("row") is None:
                continue
            cells[(sheet, int(loc["row"]) + 1, int(col) + 1)].append(int(seg["id"]))
        return dict(cells)
    finally:
        book.close()


def cell_name(sheet: str, row: int, col: int) -> str:
    from ..formats.xlsxfmt import column_name

    return "%s!%s%d" % (sheet, column_name(col - 1), row)


def xlsx_containers(answer: dict[str, Any], cells: dict, limits: Limits) -> list[Container]:
    tol, out = limits.tolerance, []
    for cell in answer.get("cells") or ():
        where = (str(cell["sheet"]), int(cell["row"]), int(cell["col"]))
        segs = cells.get(where)
        if not segs:
            continue
        room = tuple(float(v) for v in cell["room"])
        one, wrapped = float(cell.get("one") or 0), float(cell.get("wrapped") or 0)
        wrap, shrink = bool(cell.get("wrap")), bool(cell.get("shrink"))
        c = Container(
            cell_name(*where), "xlsx", "cell", {"sheet": where[0], "row": where[1], "col": where[2]}, segs,
            room=room, need=(room[0], wrapped) if wrap else (one, room[1]), size=cell.get("size"), wrap=wrap,
            extra={"chars": cell.get("chars"), "width": cell.get("width"), "free": bool(cell.get("free")),
                   "shrink": shrink, "one": one, "wrapped": wrapped},
        )  # fmt: skip
        if wrap and wrapped > room[1] + tol:
            c.problem, c.scale = "cut", font_scale(room[1], wrapped)
            c.note = "The row is %s high; the wrapped text needs %s." % (_pt(room[1]), _pt(wrapped))
        elif not wrap and one > room[0] + tol:
            c.scale = font_scale(room[0], one, wrapped=False)
            if shrink:
                if c.scale < limits.font_floor:
                    c.problem = "shrink"
                    c.note = "Excel would shrink it to %s." % _percent(c.scale)
            elif c.extra["free"] and limits.spill_ok:
                c.problem = "spills"
                c.note = "It is %s wide in a %s cell and runs into the empty cell beside it." % (
                    _pt(one),
                    _pt(room[0]),
                )
            else:
                c.problem = "cut"
                c.note = "It is %s wide in a %s cell; the cell beside it is not empty." % (
                    _pt(one),
                    _pt(room[0]),
                )
        out.append(c)
    return out


def problems(containers: list[Container]) -> list[Container]:
    """The containers the fit run has to fix (notices are left out)."""
    return [c for c in containers if c.problem in PROBLEMS]


def notices(containers: list[Container]) -> list[Container]:
    return [c for c in containers if c.problem in NOTICES]
