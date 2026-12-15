"""Where a line lands (D-135): a sketch of one line in its place in the original file, for the
editor's live preview. No Qt.

The sketch is a dict the view paints: a slide with its shapes, a Word paragraph in its column,
table cell or text box, an Excel cell with its column widths, a subtitle frame, or a game text
box. Font metrics belong to the view, so the view decides whether text overflows a slide shape,
a text box or a cell; what can be counted is checked here: a subtitle's lines and reading speed,
and a text box's columns and lines, broken the way a game or subtitle renderer breaks them, with
kinsoku shori.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any

from .pipeline.qa import KINSOKU_END, KINSOKU_START
from .text.length import char_width

EMU_PER_PT = 12700
TWIPS_PER_PT = 20
# Subtitle limits: characters per line (in half-width units: a Japanese character counts 2) and
# reading speed in characters a second, the usual guidance for Japanese and English subtitles.
SUBTITLE_LINES = 2
SUBTITLE_WIDTH = {"ja": 32, "en": 42}
SUBTITLE_SPEED = {"ja": 4.0, "en": 17.0}
# Font sizes PowerPoint and Word use when the file does not say (points).
SLIDE_SIZES = {"title": 40.0, "body": 24.0, "other": 18.0}
WORD_SIZE = 10.5
EXCEL_WIDTH = 8.43
# Inside a PowerPoint shape's edges by default: 0.1 inch left and right, 0.05 inch top and bottom.
SLIDE_INSET = (91440, 45720, 91440, 45720)

_LATIN_WORD = re.compile(r"\s+|[^\s]")


def width(text: str) -> int:
    """Half-width units: a Japanese character counts 2, a Latin letter 1."""
    return sum(char_width(ch) for ch in text)


# ------------------------------------------------------------------------------- breaking
def _tokens(text: str) -> list[str]:
    """Latin words with the spaces after them, and every wide character on its own: the places a
    renderer may break a line."""
    out: list[str] = []
    word = ""
    for ch in text:
        if ch.isspace():
            if word or out:
                word += ch
            continue
        if char_width(ch) == 2:
            if word:
                out.append(word)
                word = ""
            out.append(ch)
        elif word and word[-1].isspace():
            out.append(word)
            word = ch
        else:
            word += ch
    if word:
        out.append(word)
    return out


def wrap(text: str, columns: int) -> list[str]:
    """Lines of at most ``columns`` half-width units, broken at spaces in Latin text and between
    Japanese characters, with kinsoku shori: a closing mark or small kana never starts a line and
    an opening bracket never ends one (the character before moves down with it). The text's own
    line breaks are kept; a word longer than a line is cut."""
    columns = max(2, int(columns))
    lines: list[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for token in _tokens(paragraph):
            if not line or width((line + token).rstrip()) <= columns:
                line += token
                while width(line.rstrip()) > columns:  # one word wider than the line
                    cut = _fit(line, columns)
                    lines.append(line[:cut])
                    line = line[cut:]
                continue
            carry = ""
            if token[0] in KINSOKU_START and len(line.rstrip()) > 1:
                line, carry = line[:-1], line[-1]
            while len(line.rstrip()) > 1 and line.rstrip()[-1] in KINSOKU_END:
                stripped = line.rstrip()
                line, carry = stripped[:-1], stripped[-1] + carry
            lines.append(line.rstrip())
            line = carry + token
        lines.append(line.rstrip())
    return lines


# -------------------------------------------------------------------------------- box mode
BREAK_TOKENS = ("\n", "\\n", "<br>", "<br/>", "<br />")


def break_token(source: str) -> str:
    """The line break a game's text writes, taken from its source line: a real newline, a written
    \\n or <br>. A real newline when the source has none."""
    lowered = source.lower()
    return next((t for t in BREAK_TOKENS if t in lowered), "\n")


def box_lines(text: str, columns: int, brk: str = "\n") -> list[tuple[int, int, bool]]:
    """The lines a text box shows, as (start, end, hard) spans of ``text``. Hard lines end at one
    of the text's own breaks (``brk``); the others end where wrapping (with kinsoku) put them."""
    spans: list[tuple[int, int, bool]] = []
    base = 0
    paragraphs = _split_breaks(text, brk)
    for n, para in enumerate(paragraphs):
        lines = wrap(para, columns) if columns else [para.rstrip()]
        at = 0
        for k, line in enumerate(lines):
            found = para.find(line, at) if line else at
            start = found if found >= 0 else at
            spans.append(
                (base + start, base + start + len(line), k == len(lines) - 1 and n < len(paragraphs) - 1)
            )
            at = start + len(line)
        base += len(para) + len(brk)
    return spans


def _split_breaks(text: str, brk: str) -> list[str]:
    if brk.startswith("<"):
        return re.split(re.escape(brk), text, flags=re.I)
    return text.split(brk)


def box_issues(
    text: str, spans: list[tuple[int, int, bool]], columns: int, rows: int
) -> list[dict[str, Any]]:
    """What does not fit: lines wider than the box, more lines than it holds, and lines that
    break kinsoku (start with a closing mark or small kana, or end with an opening bracket)."""
    issues = []
    for i, (start, end, _hard) in enumerate(spans):
        line = text[start:end].strip()
        used = width(line)
        if columns and used > columns:
            issues.append(
                {
                    "kind": "over",
                    "line": i,
                    "message": "Line %d is %d wide; the box holds %d." % (i + 1, used, columns),
                }
            )
        if line and line[0] in KINSOKU_START:
            issues.append(
                {"kind": "kinsoku", "line": i, "message": "Line %d starts with %s." % (i + 1, line[0])}
            )
        if line and line[-1] in KINSOKU_END:
            issues.append(
                {"kind": "kinsoku", "line": i, "message": "Line %d ends with %s." % (i + 1, line[-1])}
            )
    if rows and len(spans) > rows:
        issues.append(
            {"kind": "lines", "line": rows, "message": "%d lines; the box holds %d." % (len(spans), rows)}
        )
    return issues


def move_break(
    text: str, spans: list[tuple[int, int, bool]], index: int, position: int, brk: str = "\n"
) -> str:
    """``text`` with the break after line ``index`` moved so the next line starts at ``position``
    (a character offset). A break the text wrote is moved; a wrapped one becomes written."""
    start, end, hard = spans[index]
    if hard and text[end : end + len(brk)].lower() == brk.lower():
        joined = remove_breaks(text[:end] + brk + text[end + len(brk) :][:1], brk)
        filler = " " if joined.endswith(" " + text[end + len(brk) : end + len(brk) + 1]) else ""
        text = text[:end] + filler + text[end + len(brk) :]
        if position > end:
            position -= len(brk) - len(filler)
    elif not hard:
        # A wrapped break sat in the spaces after the line; those go with it.
        gap = len(text[end:]) - len(text[end:].lstrip(" "))
        if gap and position >= end + gap:
            text = text[:end] + " " + text[end + gap :]
            position -= gap - 1
    position = max(0, min(len(text), position))
    before, after = text[:position].rstrip(" "), text[position:].lstrip(" ")
    return before + brk + after


def remove_breaks(text: str, brk: str = "\n") -> str:
    """``text`` without its written breaks: Latin words keep a space between them."""
    parts = _split_breaks(text, brk)
    out = parts[0]
    for part in parts[1:]:
        wide = (out[-1:] and char_width(out[-1]) == 2) or (part[:1] and char_width(part[0]) == 2)
        out = out.rstrip(" ") + ("" if wide or not out or not part else " ") + part.lstrip(" ")
    return out


def _fit(text: str, columns: int) -> int:
    used = 0
    for i, ch in enumerate(text):
        used += char_width(ch)
        if used > columns:
            return max(1, i)
    return len(text)


# -------------------------------------------------------------------------------- sketches
def sketch(
    content: bytes | None,
    profile: dict[str, Any],
    segment: dict[str, Any],
    text: str,
    *,
    around: tuple[list[str], list[str]] = ([], []),
    others: dict[str, str] | None = None,
    box: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The sketch of ``segment`` showing ``text``: {"kind", "label", "notes", "over", ...}.

    ``around`` holds the texts of the lines before and after it, ``others`` the text to show for
    other lines by key (their translation, else their source), and ``box`` a game text box's
    {"columns", "lines"}. Over is set when counting already shows the text does not fit; the view
    adds what it measures."""
    others = others or {}
    fmt = str(profile.get("format") or "")
    locator = segment.get("locator") or {}
    if content:
        try:
            if fmt == "pptx" and "slide" in locator and not locator.get("notes"):
                return slide(content, segment, text, others)
            if fmt == "docx" and "p" in locator:
                return page(content, segment, text, around)
            if fmt == "xlsx" and "sheet" in locator:
                return cell(content, profile, segment, text)
            if fmt in ("srt", "vtt") and "cue" in locator:
                return subtitle(content, segment, text)
        except Exception:  # noqa: BLE001 - a file the sketch cannot read still gets the plain one
            pass
    if box or segment.get("max_length"):
        return text_box(segment, text, box)
    return {"kind": "text", "label": "", "notes": [], "over": False, "text": text, "around": around}


def slide(content: bytes, segment: dict[str, Any], text: str, others: dict[str, str]) -> dict[str, Any]:
    """The slide with each shape's box and text; the line's shape is current."""
    from pptx import Presentation

    loc = segment["locator"]
    prs = Presentation(io.BytesIO(content))
    number = int(loc["slide"])
    page = prs.slides[number - 1]
    boxes: list[dict[str, Any]] = []
    for shape in _flat(page.shapes):
        if shape.left is None or shape.width is None:
            continue
        sid = int(shape.shape_id)
        current = sid == int(loc["shape"])
        role = _role(shape)
        base = {
            "x": int(shape.left), "y": int(shape.top), "w": int(shape.width), "h": int(shape.height),
            "role": role, "current": False,
        }  # fmt: skip
        if getattr(shape, "has_table", False) and shape.has_table:
            boxes.extend(_table_cells(shape, number, sid, loc, text, others, base))
            continue
        if not (getattr(shape, "has_text_frame", False) and shape.has_text_frame):
            boxes.append({**base, "role": "picture", "lines": []})
            continue
        lines = []
        for k, p in enumerate(shape.text_frame.paragraphs, start=1):
            key = "S%d.sh%d.p%d" % (number, sid, k)
            here = current and k == int(loc["para"]) and "row" not in loc
            lines.append(text if here else others.get(key, _plain(p)))
        body = shape.text_frame._txBody.find(_a("bodyPr"))
        boxes.append(
            {
                **base, "current": current and "row" not in loc, "lines": lines,
                "size": _slide_size(shape, role), "fit": _fit_mode(body, shape), "wrap": _wraps(body),
                "inset": _inset(body),
            }
        )  # fmt: skip
    notes = []
    if not any(b["current"] for b in boxes):
        notes.append("The line's shape is not on the slide as stored.")
    current = next((b for b in boxes if b["current"]), None)
    if current and current.get("fit") == "shrink":
        notes.append("PowerPoint shrinks this shape's text to fit; the sketch shows it at full size.")
    return {
        "kind": "slide", "label": "Slide %d of %d" % (number, len(prs.slides)), "notes": notes, "over": False,
        "width": int(prs.slide_width), "height": int(prs.slide_height), "boxes": boxes,
    }  # fmt: skip


def _flat(shapes: Any) -> list[Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    out = []
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            out.extend(_flat(shape.shapes))
        else:
            out.append(shape)
    return out


def _role(shape: Any) -> str:
    try:
        kind = str(shape.placeholder_format.type) if shape.is_placeholder else ""
    except ValueError:
        kind = ""
    if "TITLE" in kind:
        return "title"
    return "body" if shape.is_placeholder else "other"


def _a(name: str) -> str:
    return "{http://schemas.openxmlformats.org/drawingml/2006/main}" + name


def _plain(paragraph: Any) -> str:
    return "".join(r.text for r in paragraph.runs) or paragraph.text


def _slide_size(shape: Any, role: str) -> float:
    for p in shape.text_frame.paragraphs:
        for r in p.runs:
            if r.font.size is not None:
                return r.font.size.pt
    return SLIDE_SIZES[role]


def _fit_mode(body: Any, shape: Any) -> str:
    if body is not None:
        if body.find(_a("normAutofit")) is not None:
            return "shrink"
        if body.find(_a("spAutoFit")) is not None:
            return "grow"
        if body.find(_a("noAutofit")) is not None:
            return "none"
    # Office's own slide masters shrink placeholder text that does not fit.
    return "shrink" if shape.is_placeholder else "none"


def _wraps(body: Any) -> bool:
    return body is None or body.get("wrap") != "none"


def _inset(body: Any) -> tuple[int, int, int, int]:
    if body is None:
        return SLIDE_INSET
    names = ("lIns", "tIns", "rIns", "bIns")
    return tuple(int(body.get(n, d)) for n, d in zip(names, SLIDE_INSET, strict=True))  # type: ignore[return-value]


def _table_cells(shape, number, sid, loc, text, others, base) -> list[dict[str, Any]]:
    table = shape.table
    widths = [int(c.width) for c in table.columns]
    heights = [int(r.height) for r in table.rows]
    boxes = []
    y = base["y"]
    for r, row in enumerate(table.rows, start=1):
        x = base["x"]
        for c, cell_ in enumerate(row.cells, start=1):
            here = sid == int(loc["shape"]) and loc.get("row") == r and loc.get("col") == c
            lines = []
            for k, p in enumerate(cell_.text_frame.paragraphs, start=1):
                key = "S%d.sh%d.R%dC%d.p%d" % (number, sid, r, c, k)
                lines.append(text if here and k == int(loc["para"]) else others.get(key, _plain(p)))
            size = next(
                (ru.font.size.pt for p in cell_.text_frame.paragraphs for ru in p.runs if ru.font.size), 18.0
            )
            boxes.append(
                {
                    "x": x, "y": y, "w": widths[c - 1], "h": heights[r - 1], "role": "cell", "current": here,
                    "lines": lines, "size": size, "fit": "grow", "wrap": True, "inset": SLIDE_INSET,
                }
            )  # fmt: skip
            x += widths[c - 1]
        y += heights[r - 1]
    return boxes


def page(content: bytes, segment: dict[str, Any], text: str, around) -> dict[str, Any]:
    """A Word paragraph in its column: the page's text width, a table cell's or a text box's."""
    from lxml import etree

    from .formats import ooxml

    w = "{%s}" % ooxml.W
    loc = segment["locator"]
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = etree.fromstring(archive.read(loc.get("part") or "word/document.xml"))
        body = etree.fromstring(archive.read("word/document.xml")) if loc.get("part") else root
        default = _word_default_size(archive)
    paragraphs = [p for p in root.iter(w + "p") if not ooxml.in_fallback(p)]
    para = paragraphs[int(loc["p"]) - 1]
    sections = list(body.iter(w + "sectPr"))
    column = 451.0  # A4 with Word's default margins, in points
    if sections:
        size, margins = sections[-1].find(w + "pgSz"), sections[-1].find(w + "pgMar")
        if size is not None and margins is not None:
            column = (
                int(size.get(w + "w"))
                - int(margins.get(w + "left", 1440))
                - int(margins.get(w + "right", 1440))
            ) / TWIPS_PER_PT
    label, height = "Page column, %.1f cm wide" % (column / 28.35), None
    container = para.getparent()
    if container is not None and ooxml.local(container) == "tc":
        tcw = container.find(w + "tcPr/" + w + "tcW")
        if tcw is not None and tcw.get(w + "type") in (None, "dxa") and tcw.get(w + "w"):
            column = int(tcw.get(w + "w")) / TWIPS_PER_PT - 10.8  # Word's default cell margins
            label = "Table cell, %.1f cm wide" % (column / 28.35)
        else:
            label = "Table cell"
    else:
        extent = _box_extent(para)
        if extent:
            column, height = extent[0] / EMU_PER_PT - 14.4, extent[1] / EMU_PER_PT - 7.2
            label = "Text box, %.1f × %.1f cm" % (extent[0] / 360000, extent[1] / 360000)
    sizes = [int(s.get(w + "val")) / 2 for s in para.iter(w + "sz") if s.get(w + "val", "").isdigit()]
    kind = segment.get("context_class") or "body"
    size = sizes[0] if sizes else (default * 1.5 if kind == "heading" else default)
    before, after = around
    return {
        "kind": "page", "label": label, "notes": [], "over": False, "width_pt": max(36.0, column),
        "height_pt": height, "size": size, "role": kind, "text": text, "before": list(before)[-2:],
        "after": list(after)[:2],
    }  # fmt: skip


def _word_default_size(archive: zipfile.ZipFile) -> float:
    try:
        styles = archive.read("word/styles.xml").decode("utf-8", "replace")
    except KeyError:
        return WORD_SIZE
    found = re.search(r"<w:docDefaults>.*?<w:sz w:val=\"(\d+)\"", styles, re.S)
    return int(found.group(1)) / 2 if found else WORD_SIZE


def _box_extent(para: Any) -> tuple[int, int] | None:
    from .formats import ooxml

    node = para.getparent()
    while node is not None and ooxml.local(node) not in ("anchor", "inline"):
        node = node.getparent()
    if node is None:
        return None
    for child in node:
        if ooxml.local(child) == "extent":
            return int(child.get("cx", 0)), int(child.get("cy", 0))
    return None


def cell(content: bytes, profile: dict[str, Any], segment: dict[str, Any], text: str) -> dict[str, Any]:
    """An Excel row around the line: the key or label cell, the source cell and the translation's
    cell, with their column widths."""
    import openpyxl
    from openpyxl.utils import get_column_letter

    loc = segment["locator"]
    book = openpyxl.load_workbook(io.BytesIO(content))
    sheet = book[str(loc["sheet"])]
    row = int(loc["row"]) + 1
    source_col = int(loc.get("source_col") or 0) + 1
    target_col = loc.get("col")
    default = sheet.sheet_format.defaultColWidth or EXCEL_WIDTH

    def column(index: int, shown: str, current: bool = False, name: str = "") -> dict[str, Any]:
        letter = get_column_letter(index)
        dim = sheet.column_dimensions.get(letter)
        found = sheet.cell(row=row, column=index)
        return {
            "name": name or "%s%d" % (letter, row), "width": (dim.width if dim and dim.width else default),
            "text": shown, "current": current, "wrap": bool(found.alignment.wrap_text),
            "size": float(found.font.sz or 11),
        }  # fmt: skip

    columns = []
    if source_col > 1:
        left = sheet.cell(row=row, column=source_col - 1).value
        columns.append(column(source_col - 1, "" if left is None else str(left)))
    source = column(source_col, str(sheet.cell(row=row, column=source_col).value or ""))
    columns.append(source)
    notes = []
    if target_col is None:
        columns.append({**source, "name": "Translation", "text": text, "current": True})
        notes.append("The translation goes in a new column; the sketch gives it the source column's width.")
    else:
        columns.append(column(int(target_col) + 1, text, True))
    height = sheet.row_dimensions[row].height if row in sheet.row_dimensions else None
    return {
        "kind": "cell", "label": "%s · row %d" % (sheet.title, row), "notes": notes, "over": False,
        "columns": columns, "height_pt": height,
    }  # fmt: skip


def subtitle(content: bytes, segment: dict[str, Any], text: str) -> dict[str, Any]:
    """A subtitle frame: the cue's lines as a player shows them, its length and reading speed."""
    from .formats.subtitles import cue_times

    index = int(segment["locator"]["cue"])
    start, end = cue_times(content).get(index, (0.0, 0.0))
    lang = "ja" if (segment.get("target_lang") or "en") == "ja" else "en"
    limit = SUBTITLE_WIDTH[lang]
    lines = text.split("\n") if "\n" in text else wrap(text, limit)
    duration = max(0.0, end - start)
    counted = len(re.sub(r"\s", "", text))
    speed = counted / duration if duration else 0.0
    notes = []
    if len(lines) > SUBTITLE_LINES:
        notes.append("%d lines; subtitles show at most %d." % (len(lines), SUBTITLE_LINES))
    wide = [ln for ln in lines if width(ln) > limit]
    if wide:
        notes.append("A line is wider than %d %s." % (limit // (2 if lang == "ja" else 1), "characters"))
    if speed > SUBTITLE_SPEED[lang]:
        notes.append(
            "%.1f characters a second; about %g is comfortable to read." % (speed, SUBTITLE_SPEED[lang])
        )
    return {
        "kind": "subtitle", "label": "Cue %d · %s → %s (%.1f s)" % (index, _stamp(start), _stamp(end), duration),
        "notes": notes, "over": bool(notes), "lines": lines, "speed": speed, "limit": limit,
    }  # fmt: skip


def _stamp(seconds: float) -> str:
    minutes, rest = divmod(seconds, 60)
    return "%d:%04.1f" % (minutes, rest)


def text_box(segment: dict[str, Any], text: str, box: dict[str, int] | None) -> dict[str, Any]:
    """A game's text box: columns × lines with kinsoku line breaking, or the line's length limit."""
    from .text.length import measure

    limit, unit = segment.get("max_length"), segment.get("length_unit") or "chars"
    notes = []
    if box and box.get("columns"):
        columns, rows = int(box["columns"]), int(box.get("lines") or 0)
        lines = wrap(text, columns)
        over = bool(rows) and len(lines) > rows
        if over:
            notes.append("%d lines; the box holds %d." % (len(lines), rows))
        label = "Text box, %d columns × %s" % (columns, "%d lines" % rows if rows else "any lines")
    else:
        columns, rows, lines, over = 0, 0, text.split("\n"), False
        label = "Length limit"
    if limit:
        used = measure(text, unit)
        if used > int(limit):
            over = True
            notes.append("%d of %d %s." % (used, int(limit), "half-width units" if unit == "width" else unit))
        label += " · %d of %d" % (used, int(limit))
    return {
        "kind": "box", "label": label, "notes": notes, "over": over, "lines": lines, "columns": columns,
        "rows": rows,
    }  # fmt: skip
