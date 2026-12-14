"""PDF documents with a text layer.

pdfminer.six gives the text lines and where they sit on the page; this module rebuilds the
document from them, deterministically:

* **Paragraphs** — consecutive lines of the same size and indent, at the document's usual
  line spacing, are one paragraph. A short last line ending a sentence, a first-line indent,
  a list marker or a change of size or weight starts a new one. Lines are joined without a
  space in Japanese and with one in English (``ex-`` / ``ample`` hyphenation is undone).
* **Headings** — lines clearly larger than the body text (or short bold lines).
* **Lists** — ``・ • ● - 1. (1) ① a)`` markers are taken off the text and kept for export.
* **Tables** — rows of cells sharing a top edge, with columns that line up, two rows or more.
  Two wide columns running down the page are read as text columns instead, left first.
* **Headers and footers** — text in the top or bottom margin that repeats on half the
  pages or more is translated once; page numbers are dropped.

A PDF cannot be edited reliably, so the export is a **Word document** with the same
headings, lists, tables, page breaks, header and footer. Scanned PDFs (no text layer) go to
the OCR reader (:mod:`dayframe.translate.formats.ocrfmt`).
"""

from __future__ import annotations

import functools
import io
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from ..errors import ValidationError
from ..formats.base import ExtractResult, FormatProfile
from ..formats.prose import (
    Block,
    apply_block,
    profile_extras,
    resolve_segmentation,
    segments_from_blocks,
    target_lang_of,
)
from ..text.unicode_ranges import contains_japanese

READER_VERSION: Final = "1"
_LIGATURES: Final = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}
_JP_CHAR: Final = re.compile(r"[　-ヿ㐀-鿿豈-﫿＀-￯]")
_JP_GAP: Final = re.compile(
    r"(?<=[　-ヿ㐀-鿿豈-﫿＀-￯])"
    r"[ \t]+(?=[　-ヿ㐀-鿿豈-﫿＀-￯])"
)
_CID: Final = re.compile(r"\(cid:\d+\)")
_PAGE_NUMBER: Final = re.compile(
    r"^\s*(?:[-–—]\s*)?(?:page\s+|p\.\s*)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?(?:\s*[-–—])?\s*$"
    r"|^\s*\d{1,4}\s*(?:ページ|頁)\s*$|^\s*(?:[ivxlc]{1,6})\s*$",
    re.IGNORECASE,
)
_BULLET: Final = r"[・•●○◦■□▪▫◆◇‣∙](?:\s*)|[-–*](?:\s+)"
_NUMBER: Final = (
    r"(?:\d{1,3}[.．)）](?!\d)|[(（]\d{1,3}[)）]|[①-⑳]|[a-zA-Z][.)](?=\s)"
    r"|[一二三四五六七八九十]{1,3}[、．.])\s*"
)
_MARKER: Final = re.compile(rf"^(?P<m>{_BULLET}|{_NUMBER})(?=\S)")
_TERMINAL: Final = tuple("。．.!?！？:：")
_BOLD: Final = re.compile(r"bold|black|heavy|semibold|demi|W[6-9](?![0-9])|-B$", re.IGNORECASE)


@dataclass
class _Line:
    page: int
    x0: float
    x1: float
    y0: float
    y1: float
    text: str
    size: float
    bold: bool


@dataclass
class _Para:
    page: int
    lines: list[_Line]
    kind: str = "body"
    level: int = 0
    marker: str | None = None
    text: str = ""


@dataclass
class _Table:
    page: int
    rows: list[list[list[_Line]]]  # rows → cells → lines
    cols: int


@dataclass
class _Doc:
    items: list[_Para | _Table]
    headers: list[_Para]
    footers: list[_Para]
    pages: int
    chars: int
    unreadable: int
    blocks: list[Block] = field(default_factory=list)


# ------------------------------------------------------------------------------- lines
def clean_text(text: str) -> str:
    """Undo PDF text quirks: ligatures, soft hyphens, spaces between Japanese characters."""
    text = "".join(_LIGATURES.get(ch, ch) for ch in text)
    text = _JP_GAP.sub("", text)
    return text.replace("­", "")


def split_marker(text: str) -> tuple[str | None, str]:
    """A leading list marker (``・``, ``1.``, ``(1)``…) and the rest of the text."""
    m = _MARKER.match(text)
    if m is None:
        return None, text
    return m.group("m").strip(), text[m.end() :]


def _chars_to_lines(page_no: int, chars: list[Any]) -> list[_Line]:
    """One pdfminer line, split where a gap wider than ~1.6 characters separates text
    (table cells or columns that pdfminer joined)."""
    from pdfminer.layout import LTChar

    out: list[_Line] = []
    piece: list[Any] = []

    def flush() -> None:
        glyphs = [c for c in piece if isinstance(c, LTChar)]
        if glyphs:
            text = clean_text("".join(c.get_text() for c in piece).replace("\n", ""))
            sizes = Counter(round(c.size * 2) / 2 for c in glyphs)
            size = max(sizes, key=lambda s: (sizes[s], s))
            bold = sum(1 for c in glyphs if _BOLD.search(c.fontname or "")) > len(glyphs) / 2
            if text.strip():
                out.append(
                    _Line(
                        page_no,
                        min(c.x0 for c in glyphs),
                        max(c.x1 for c in glyphs),
                        min(c.y0 for c in glyphs),
                        max(c.y1 for c in glyphs),
                        text.strip(),
                        size,
                        bold,
                    )
                )
        piece.clear()

    last: Any = None
    for c in chars:
        if isinstance(c, LTChar):
            if last is not None and c.x0 - last.x1 > 1.6 * max(c.size, last.size):
                flush()
            last = c
        piece.append(c)
    flush()
    return out


def _page_lines(page_no: int, layout: Any) -> list[_Line]:
    from pdfminer.layout import LTTextLine

    lines: list[_Line] = []

    def walk(el: Any) -> None:
        if isinstance(el, LTTextLine):
            lines.extend(_chars_to_lines(page_no, list(el)))
            return
        if hasattr(el, "__iter__"):
            for child in el:
                walk(child)

    walk(layout)
    return lines


def _read_pdf(data: bytes) -> tuple[list[list[_Line]], list[tuple[float, float]]]:
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams
    from pdfminer.pdfparser import PDFSyntaxError

    pages: list[list[_Line]] = []
    sizes: list[tuple[float, float]] = []
    try:
        for n, layout in enumerate(
            extract_pages(io.BytesIO(data), laparams=LAParams(all_texts=True)), start=1
        ):
            pages.append(_page_lines(n, layout))
            sizes.append((float(layout.width), float(layout.height)))
    except PDFSyntaxError as exc:
        raise ValidationError(f"cannot read PDF: {exc}") from exc
    except Exception as exc:  # encrypted, damaged…
        raise ValidationError(f"cannot read PDF: {type(exc).__name__}: {exc}") from exc
    return pages, sizes


#: A page is "mostly pictures" when images cover this share of it and it holds fewer
#: characters than PICTURE_PAGE_CHARS: a scanned storyboard with a typed header, a slide
#: exported as an image. Text inside the pictures is only reachable by OCR.
PICTURE_PAGE_COVER: Final = 0.3
PICTURE_PAGE_CHARS: Final = 200


def picture_pages(data: bytes) -> list[int]:
    """1-based numbers of the pages that are mostly pictures with little text."""
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTChar, LTImage

    found: list[int] = []
    try:
        layouts = list(extract_pages(io.BytesIO(data)))
    except Exception:  # the text reader reports a damaged file itself
        return []
    for n, layout in enumerate(layouts, start=1):
        width, height = float(layout.width), float(layout.height)
        covered = 0.0
        chars = 0
        stack: list[Any] = [layout]
        while stack:
            el = stack.pop()
            if isinstance(el, LTChar):
                chars += 1 if el.get_text().strip() else 0
            elif isinstance(el, LTImage):
                x0, y0 = max(el.x0, 0.0), max(el.y0, 0.0)
                x1, y1 = min(el.x1, width), min(el.y1, height)
                covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
            elif hasattr(el, "__iter__"):
                stack.extend(el)
        if covered / max(1.0, width * height) >= PICTURE_PAGE_COVER and chars < PICTURE_PAGE_CHARS:
            found.append(n)
    return found


# ----------------------------------------------------------------------------- margins
def _norm(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text)).strip().casefold()


def _split_margins(
    pages: list[list[_Line]], sizes: list[tuple[float, float]]
) -> tuple[list[list[_Line]], list[_Line], list[_Line]]:
    """Body lines per page, and the running header / footer lines (first occurrence)."""
    zone: dict[int, str] = {}
    for page_lines, (_w, h) in zip(pages, sizes, strict=True):
        for line in page_lines:
            if line.y0 >= h * 0.915:
                zone[id(line)] = "header"
            elif line.y1 <= h * 0.085:
                zone[id(line)] = "footer"
    counts: Counter[tuple[str, str]] = Counter()
    for page_lines in pages:
        seen = {(zone[id(ln)], _norm(ln.text)) for ln in page_lines if id(ln) in zone}
        counts.update(seen)
    need = max(2, math.ceil(len(pages) / 2))
    body: list[list[_Line]] = []
    headers: list[_Line] = []
    footers: list[_Line] = []
    kept: set[tuple[str, str]] = set()
    for page_lines in pages:
        rest: list[_Line] = []
        for line in page_lines:
            where = zone.get(id(line))
            if where is None:
                rest.append(line)
                continue
            if _PAGE_NUMBER.match(line.text):
                continue
            key = (where, _norm(line.text))
            if counts[key] >= need:
                if key not in kept:
                    kept.add(key)
                    (headers if where == "header" else footers).append(line)
                continue
            rest.append(line)
        body.append(rest)
    return body, headers, footers


# ---------------------------------------------------------------------- rows and tables
def _rows(lines: Sequence[_Line]) -> list[list[_Line]]:
    ordered = sorted(lines, key=lambda ln: (-ln.y1, ln.x0))
    rows: list[list[_Line]] = []
    for line in ordered:
        if rows and abs(rows[-1][0].y1 - line.y1) <= 0.4 * max(line.size, rows[-1][0].size):
            rows[-1].append(line)
        else:
            rows.append([line])
    for row in rows:
        row.sort(key=lambda ln: ln.x0)
    return rows


def _overlaps(a: tuple[float, float], b: tuple[float, float], slack: float) -> bool:
    return a[0] <= b[1] + slack and b[0] <= a[1] + slack


def _find_column(line: _Line, cols: Sequence[tuple[float, float]], slack: float) -> int | None:
    hits = [i for i, c in enumerate(cols) if _overlaps((line.x0, line.x1), c, slack)]
    return hits[0] if len(hits) == 1 else None


def _layout_page(lines: Sequence[_Line], page_width: float) -> list[_Line | _Table | list[_Line]]:
    """The page as lines in reading order, tables, and text columns (lists of lines)."""
    rows = _rows(lines)
    out: list[_Line | _Table | list[_Line]] = []
    i = 0
    while i < len(rows):
        row = rows[i]
        if len(row) >= 2:
            cols = [(ln.x0, ln.x1) for ln in row]
            table: list[list[list[_Line]]] = [[[ln] for ln in row]]
            full_rows = 1
            j = i + 1
            while j < len(rows):
                nxt = rows[j]
                slack = nxt[0].size
                prev_bottom = min(ln.y0 for cell in table[-1] for ln in cell)
                if len(nxt) == len(cols) and all(
                    _overlaps((ln.x0, ln.x1), c, slack) for ln, c in zip(nxt, cols, strict=True)
                ):
                    table.append([[ln] for ln in nxt])
                    cols = [(min(c[0], ln.x0), max(c[1], ln.x1)) for c, ln in zip(cols, nxt, strict=True)]
                    full_rows += 1
                    j += 1
                    continue
                gap = prev_bottom - max(ln.y1 for ln in nxt)
                homes = [_find_column(ln, cols, slack) for ln in nxt]
                if (
                    len(nxt) < len(cols)
                    and None not in homes
                    and len(set(homes)) == len(homes)
                    and gap <= 1.2 * nxt[0].size
                ):
                    for ln, home in zip(nxt, homes, strict=True):  # a cell's next line
                        assert home is not None
                        table[-1][home].append(ln)
                    j += 1
                    continue
                break
            if full_rows >= 2:
                widths = [c[1] - c[0] for c in cols]
                if len(table) >= 4 and len(cols) == 2 and min(widths) >= 0.3 * page_width:
                    for col in range(len(cols)):  # two text columns, not a table
                        out.append([ln for r in table for ln in r[col]])
                else:
                    out.append(_Table(row[0].page, table, len(cols)))
                i = j
                continue
        out.extend(row)
        i += 1
    return out


# -------------------------------------------------------------------------- paragraphs
def _pitches(stream: Iterable[_Line]) -> dict[float, float]:
    """The usual line pitch for each text size (rounded), from consecutive lines."""
    seen: dict[float, Counter[float]] = {}
    prev: _Line | None = None
    for line in stream:
        if (
            prev is not None
            and prev.size == line.size
            and prev.page == line.page
            and abs(prev.x0 - line.x0) < 3 * line.size
        ):
            pitch = round((prev.y1 - line.y1) * 2) / 2
            if 0 < pitch < 3 * line.size:
                seen.setdefault(line.size, Counter())[pitch] += 1
        prev = line
    return {size: max(c, key=lambda p: (c[p], -p)) for size, c in seen.items()}


def _joins(prev: str, nxt: str) -> str:
    if prev.endswith("-") and len(prev) >= 2 and prev[-2].isalpha() and nxt[:1].islower():
        return prev[:-1] + nxt
    if _JP_CHAR.match(prev[-1:]) or _JP_CHAR.match(nxt[:1]):
        return prev + nxt
    return prev + " " + nxt


def _paragraphs(
    stream: Sequence[_Line], pitches: dict[float, float], right_edges: dict[int, tuple[float, float]]
) -> list[_Para]:
    paras: list[_Para] = []
    cur: _Para | None = None

    def continues(para: _Para, line: _Line) -> bool:
        last = para.lines[-1]
        if line.page != last.page or abs(line.size - last.size) > 0.1 * last.size or line.bold != last.bold:
            return False
        if _MARKER.match(line.text) or line.text.startswith("　"):
            return False
        pitch = last.y1 - line.y1
        normal = pitches.get(line.size, 1.6 * line.size)
        if pitch <= 0 or pitch > normal * 1.25 + 0.5:
            return False
        anchor = para.lines[1].x0 if len(para.lines) >= 2 else para.lines[0].x0
        reach = 0.8 * line.size if len(para.lines) >= 2 else 3 * line.size
        if abs(line.x0 - anchor) > reach:
            return False
        left, right = right_edges.get(line.page, (last.x0, last.x1))
        width = max(1.0, right - left)
        return not (last.text.endswith(_TERMINAL) and last.x1 < right - max(2 * last.size, 0.15 * width))

    for line in stream:
        if cur is not None and continues(cur, line):
            cur.lines.append(line)
            continue
        cur = _Para(line.page, [line])
        paras.append(cur)
    for para in paras:
        text = para.lines[0].text
        for line in para.lines[1:]:
            text = _joins(text, line.text)
        m = _MARKER.match(text)
        if m:
            para.marker = m.group("m").strip()
            text = text[m.end() :]
            para.kind = "list_item"
        para.text = text.strip()
    return paras


def _edges(stream: Sequence[_Line]) -> dict[int, tuple[float, float]]:
    """Per page, the left edge and the right edge most body lines reach."""
    by_page: dict[int, list[_Line]] = {}
    for line in stream:
        by_page.setdefault(line.page, []).append(line)
    edges: dict[int, tuple[float, float]] = {}
    for page, lines in by_page.items():
        rights = sorted(ln.x1 for ln in lines)
        edges[page] = (min(ln.x0 for ln in lines), rights[int(0.9 * (len(rights) - 1))])
    return edges


def _mark_headings(paras: Sequence[_Para]) -> None:
    weights: Counter[float] = Counter()
    for para in paras:
        for line in para.lines:
            weights[line.size] += len(line.text)
    if not weights:
        return
    body = max(weights, key=lambda s: (weights[s], -s))
    big = sorted(
        {p.lines[0].size for p in paras if p.lines[0].size >= body * 1.15 and len(p.text) <= 150},
        reverse=True,
    )
    for para in paras:
        size = para.lines[0].size
        if size in big:
            para.kind, para.level = "heading", min(3, big.index(size) + 1)
        elif (
            para.lines[0].bold
            and len(para.lines) == 1
            and len(para.text) <= 80
            and not para.text.endswith(("。", "."))
        ):
            para.kind, para.level = "heading", min(3, len(big) + 1)
        if para.kind == "heading" and para.marker:  # "1. 目的" is a numbered heading
            para.text = f"{para.marker} {para.text}"
            para.marker = None


# --------------------------------------------------------------------------- document
@functools.lru_cache(maxsize=4)
def _analyse(data: bytes) -> _Doc:
    """The document's layout (cached: one import reads it more than once)."""
    pages, sizes = _read_pdf(data)
    chars = sum(len(ln.text) for page in pages for ln in page)
    unreadable = sum(len(m.group(0)) for page in pages for ln in page for m in _CID.finditer(ln.text))
    body, header_lines, footer_lines = _split_margins(pages, sizes)
    laid: list[_Line | _Table | list[_Line]] = []
    for page_lines, (width, _h) in zip(body, sizes, strict=True):
        laid.extend(_layout_page(page_lines, width))
    stream = [x for x in laid if isinstance(x, _Line)]
    stream += [ln for x in laid if isinstance(x, list) for ln in x]
    pitches = _pitches(sorted(stream, key=lambda ln: (ln.page, -ln.y1, ln.x0)))
    edges = _edges(stream)
    items: list[_Para | _Table] = []
    run: list[_Line] = []

    def flush() -> None:
        if run:
            items.extend(_paragraphs(run, pitches, edges))
            run.clear()

    for x in laid:
        if isinstance(x, _Line):
            run.append(x)
        elif isinstance(x, list):
            flush()
            run.extend(x)
            flush()
        else:
            flush()
            items.append(x)
    flush()
    _mark_headings([p for p in items if isinstance(p, _Para)])
    headers = [_Para(ln.page, [ln], "header", text=ln.text) for ln in header_lines]
    footers = [_Para(ln.page, [ln], "footer", text=ln.text) for ln in footer_lines]
    doc = _Doc(items, headers, footers, len(pages), chars, unreadable)
    doc.blocks = _blocks(doc)
    return doc


def _cell_text(cell: Sequence[_Line]) -> str:
    text = cell[0].text if cell else ""
    for line in cell[1:]:
        text = _joins(text, line.text)
    return text.strip()


def _blocks(doc: _Doc) -> list[Block]:
    blocks: list[Block] = []
    for n, para in enumerate(doc.headers, start=1):
        blocks.append(Block(f"header.{n}", para.text, {"block": f"header.{n}"}, "header"))
    counters: Counter[int] = Counter()
    tables = 0
    for item in doc.items:
        if isinstance(item, _Table):
            tables += 1
            for r, row in enumerate(item.rows, start=1):
                for c, cell in enumerate(row, start=1):
                    key = f"p{item.page}.t{tables}.r{r}c{c}"
                    blocks.append(
                        Block(key, _cell_text(cell), {"page": item.page, "block": key}, "table_cell")
                    )
            continue
        counters[item.page] += 1
        key = f"p{item.page}.b{counters[item.page]}"
        blocks.append(Block(key, item.text, {"page": item.page, "block": key}, item.kind))
    for n, para in enumerate(doc.footers, start=1):
        blocks.append(Block(f"footer.{n}", para.text, {"block": f"footer.{n}"}, "footer"))
    return blocks


def has_text(data: bytes) -> bool:
    """Whether the PDF has a usable text layer."""
    doc = _analyse(data)
    return _usable(doc)


def _usable(doc: _Doc) -> bool:
    return doc.chars >= 20 * max(1, min(doc.pages, 3)) and doc.unreadable < doc.chars * 0.3


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    doc = _analyse(data)
    if not _usable(doc):
        raise ValidationError(
            "this PDF has no readable text layer (a scan, or fonts without a Unicode map). "
            "Import it with the OCR reader (check the OCR folder in Settings > "
            "Integrations)."
        )
    segmentation = resolve_segmentation(profile.segmentation)
    segments = segments_from_blocks(doc.blocks, source_lang, segmentation)
    warnings: list[str] = []
    if doc.unreadable:
        warnings.append(f"{doc.unreadable} character(s) could not be decoded")
    if source_lang == "ja" and not any(contains_japanese(b.text) for b in doc.blocks):
        warnings.append("no Japanese text found")
    resolved = profile.to_dict()
    resolved.update(
        {
            "format": "pdf",
            "source_lang": source_lang,
            "export_format": "docx",
            "reader": "builtin",
            "reader_version": READER_VERSION,
            **profile_extras(segmentation),
        }
    )
    return ExtractResult("pdf", segments, resolved, None, warnings)


# ------------------------------------------------------------------------------ export
def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    doc = _analyse(data)
    target_lang = target_lang_of(profile)
    by_block: dict[str, list[tuple[int, int, str]]] = {}
    for loc, text in targets:
        if "block" in loc:
            by_block.setdefault(str(loc["block"]), []).append(
                (int(loc.get("start", -1)), int(loc.get("end", -1)), text)
            )
    texts = {b.key: apply_block(b.text, by_block.get(b.key, []), target_lang) for b in doc.blocks}
    return write_docx(doc_outline(doc, texts), target_lang)


@dataclass
class OutItem:
    """One thing in an exported Word document."""

    kind: str  # heading, body, list_item, caption, table, page_break, header, footer
    text: str = ""
    level: int = 0
    marker: str | None = None
    rows: list[list[str]] = field(default_factory=list)


def doc_outline(doc: _Doc, texts: dict[str, str]) -> list[OutItem]:
    out: list[OutItem] = []
    for n in range(1, len(doc.headers) + 1):
        out.append(OutItem("header", texts.get(f"header.{n}", "")))
    for n in range(1, len(doc.footers) + 1):
        out.append(OutItem("footer", texts.get(f"footer.{n}", "")))
    counters: Counter[int] = Counter()
    tables = 0
    page = 1
    for item in doc.items:
        if item.page != page:
            out.append(OutItem("page_break"))
            page = item.page
        if isinstance(item, _Table):
            tables += 1
            rows = [
                [texts.get(f"p{item.page}.t{tables}.r{r}c{c}", "") for c in range(1, len(row) + 1)]
                for r, row in enumerate(item.rows, start=1)
            ]
            out.append(OutItem("table", rows=rows))
            continue
        counters[item.page] += 1
        text = texts.get(f"p{item.page}.b{counters[item.page]}", item.text)
        out.append(OutItem(item.kind, text, item.level, item.marker))
    return out


def _marker_for(marker: str, lang: str) -> str:
    if lang == "en":
        marker = unicodedata.normalize("NFKC", marker)
        marker = marker.replace("、", ".").replace("．", ".")
    return marker


def write_docx(items: Sequence[OutItem], target_lang: str) -> bytes:
    """A plain, well-structured Word document (also used by the OCR reader)."""
    import docx
    from docx.enum.text import WD_BREAK
    from docx.oxml.ns import qn

    document = docx.Document()
    normal = document.styles["Normal"]
    rpr = normal.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(fonts)
    fonts.set(qn("w:eastAsia"), "Yu Gothic" if target_lang == "ja" else "Yu Mincho")
    section = document.sections[0]
    header_texts = [i.text for i in items if i.kind == "header" and i.text]
    footer_texts = [i.text for i in items if i.kind == "footer" and i.text]
    if header_texts:
        section.header.paragraphs[0].text = "    ".join(header_texts)
    if footer_texts:
        section.footer.paragraphs[0].text = "    ".join(footer_texts)
    style_names = {s.name for s in document.styles}
    for item in items:
        if item.kind in ("header", "footer"):
            continue
        if item.kind == "page_break":
            document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        elif item.kind == "heading":
            document.add_heading(item.text, level=max(1, min(item.level or 1, 3)))
        elif item.kind == "list_item":
            marker = item.marker or "・"
            if re.match(r"^[・•●○◦■□▪▫◆◇‣∙\-–*]$", marker):
                document.add_paragraph(item.text, style="List Bullet")
            else:
                style = "List Paragraph" if "List Paragraph" in style_names else None
                document.add_paragraph(f"{_marker_for(marker, target_lang)} {item.text}", style=style)
        elif item.kind == "table":
            if not item.rows:
                continue
            cols = max(len(r) for r in item.rows)
            table = document.add_table(rows=len(item.rows), cols=cols)
            if "Table Grid" in style_names:
                table.style = "Table Grid"
            for r, row in enumerate(item.rows):
                for c, text in enumerate(row):
                    table.cell(r, c).text = text
            document.add_paragraph()
        elif item.kind == "caption" and "Caption" in style_names:
            document.add_paragraph(item.text, style="Caption")
        else:
            document.add_paragraph(item.text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
