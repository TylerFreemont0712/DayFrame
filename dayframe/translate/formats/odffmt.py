"""OpenDocument text, presentations and spreadsheets (.odt, .odp, .ods).

Every paragraph and heading in ``content.xml`` (and the page headers and footers in
``styles.xml``) is a block, split into sentences. Formatted spans and links inside a
sentence become ``<g1>…</g1>`` tags; fields, footnotes, frames, tabs and line breaks
``<x2/>`` tags (:mod:`dayframe.translate.formats.inline`). Comments are not read. Spreadsheet cells are
keyed by their address (``Sheet1!B3``). Export rewrites only the paragraphs it translates,
inside a copy of the original package.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

from ..errors import ValidationError
from ..formats import inline
from ..formats.base import ExtractResult, FormatProfile
from ..formats.prose import (
    Block,
    apply_block,
    profile_extras,
    resolve_segmentation,
    segments_from_blocks,
    target_lang_of,
)
from ..formats.tables import column_letter

TEXT: Final = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
TABLE: Final = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
DRAW: Final = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
OFFICE: Final = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
PRESENTATION: Final = "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"
STYLE: Final = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
_INLINE: Final = frozenset({(TEXT, "span"), (TEXT, "a"), (TEXT, "meta")})
_HOIST_START: Final = frozenset(
    {
        "bookmark",
        "bookmark-start",
        "reference-mark-start",
        "reference-mark",
        "alphabetical-index-mark",
        "toc-mark",
        "user-index-mark",
    }
)
_HOIST_END: Final = frozenset({"bookmark-end", "reference-mark-end"})
_SUFFIX_FORMAT: Final = {".odt": "odt", ".odp": "odp", ".ods": "ods"}


def _q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _split(el: Any) -> tuple[str, str]:
    tag = el.tag
    if not isinstance(tag, str) or not tag.startswith("{"):
        return "", tag if isinstance(tag, str) else ""
    ns, name = tag[1:].split("}", 1)
    return ns, name


def _read_zip(data: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return {n: zf.read(n) for n in zf.namelist()}
    except zipfile.BadZipFile as exc:
        raise ValidationError(f"cannot read OpenDocument file: {exc}") from exc


def _parse(xml: bytes) -> Any:
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.fromstring(xml, parser)


def _is_protected(el: Any) -> bool:
    return _split(el) not in _INLINE


def _normalize(p: Any) -> tuple[list[Any], list[Any]]:
    """Prepare a paragraph for reading: ``text:s`` becomes spaces, soft page breaks go,
    bookmarks and index marks are taken out (to put back at the start and end)."""
    starts: list[Any] = []
    ends: list[Any] = []
    for el in list(p.iter()):
        if el is p:
            continue
        ns, name = _split(el)
        if ns != TEXT:
            continue
        if name == "s":
            _replace_with_text(el, " " * int(el.get(_q(TEXT, "c")) or "1"))
        elif name == "soft-page-break":
            _replace_with_text(el, "")
        elif el.getparent() is p and name in _HOIST_START:
            _replace_with_text(el, "")
            starts.append(el)
        elif el.getparent() is p and name in _HOIST_END:
            _replace_with_text(el, "")
            ends.append(el)
    return starts, ends


def _replace_with_text(el: Any, text: str) -> None:
    """Remove ``el`` and leave ``text`` (plus its tail) where it was."""
    parent = el.getparent()
    joined = text + (el.tail or "")
    prev = el.getprevious()
    if prev is not None:
        prev.tail = (prev.tail or "") + joined
    else:
        parent.text = (parent.text or "") + joined
    el.tail = None
    parent.remove(el)


@dataclass
class _Paragraph:
    key: str
    part: str
    index: int
    element: Any
    kind: str


def _ancestors(el: Any) -> list[tuple[str, str]]:
    return [_split(a) for a in el.iterancestors()]


def _cell_addresses(root: Any) -> dict[Any, tuple[str, int, int]]:
    """``cell → (sheet, row, column)``, honouring repeated rows and columns."""
    out: dict[Any, tuple[str, int, int]] = {}
    for t_idx, table in enumerate(root.iter(_q(TABLE, "table")), start=1):
        name = table.get(_q(TABLE, "name")) or f"Table{t_idx}"
        row_no = 0
        for row in table.iter(_q(TABLE, "table-row")):
            if row.getparent() is not None and _nearest_table(row) is not table:
                continue
            repeat = int(row.get(_q(TABLE, "number-rows-repeated")) or "1")
            row_no += 1
            col_no = 0
            for cell in row:
                ns, cname = _split(cell)
                if ns != TABLE or cname not in ("table-cell", "covered-table-cell"):
                    continue
                col_no += 1
                out[cell] = (name, row_no, col_no)
                col_no += int(cell.get(_q(TABLE, "number-columns-repeated")) or "1") - 1
            row_no += repeat - 1
    return out


def _nearest_table(el: Any) -> Any:
    for a in el.iterancestors(_q(TABLE, "table")):
        return a
    return None


def _paragraphs(parts: dict[str, Any], fmt: str) -> Iterator[_Paragraph]:
    for part_name in ("content.xml", "styles.xml"):
        root = parts.get(part_name)
        if root is None:
            continue
        cells = _cell_addresses(root)
        counter = 0
        slide = 0
        per_slide = 0
        for index, p in enumerate(_iter_paragraphs(root), start=1):
            anc = _ancestors(p)
            names = {n for _ns, n in anc}
            if "annotation" in names:
                continue
            if part_name == "styles.xml" and not (
                {"header", "footer", "header-left", "footer-left", "header-first", "footer-first"} & names
            ):
                continue
            _ns, name = _split(p)
            kind = "heading" if name == "h" else "body"
            cell = next((a for a in p.iterancestors() if _split(a) == (TABLE, "table-cell")), None)
            if "list-item" in names:
                kind = "list_item"
            if cell is not None:
                kind = "table_cell"
            if "notes" in names:
                kind = "notes"
            if {"header", "header-left", "header-first"} & names:
                kind = "header"
            elif {"footer", "footer-left", "footer-first"} & names:
                kind = "footer"
            frame = next((a for a in p.iterancestors() if _split(a) == (DRAW, "frame")), None)
            if frame is not None and (frame.get(_q(PRESENTATION, "class")) or "") in ("title", "subtitle"):
                kind = "heading"
            if cell is not None and cell in cells:
                sheet, row, col = cells[cell]
                k = [x for x in cell if _split(x)[1] in ("p", "h")]
                sub = f".p{k.index(p) + 1}" if p in k and len(k) > 1 else ""
                key = f"{sheet}!{column_letter(col - 1)}{row}{sub}"
            elif fmt == "odp" and part_name == "content.xml":
                page = next((a for a in p.iterancestors() if _split(a) == (DRAW, "page")), None)
                pages = list(root.iter(_q(DRAW, "page")))
                this = pages.index(page) + 1 if page is not None else 0
                if this != slide:
                    slide, per_slide = this, 0
                per_slide += 1
                key = f"S{slide}.{'notes.' if kind == 'notes' else ''}p{per_slide}"
            else:
                counter += 1
                key = ("styles." if part_name == "styles.xml" else "") + f"P{counter}"
            yield _Paragraph(key, part_name, index, p, kind)


def _iter_paragraphs(root: Any) -> Iterator[Any]:
    yield from root.iter(_q(TEXT, "p"), _q(TEXT, "h"))


def _format_of(filename: str, files: dict[str, bytes]) -> str:
    mime = files.get("mimetype", b"").decode("ascii", "replace")
    if "presentation" in mime:
        return "odp"
    if "spreadsheet" in mime:
        return "ods"
    if "text" in mime:
        return "odt"
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _SUFFIX_FORMAT.get(suffix, "odt")


def _serialized(p: Any) -> inline.Serialized:
    return inline.serialize(inline.content_tokens(p), is_protected=_is_protected, collapse=True)


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    files = _read_zip(data)
    if "content.xml" not in files:
        raise ValidationError("not an OpenDocument file: content.xml is missing")
    fmt = _format_of(filename, files)
    parts: dict[str, Any] = {n: _parse(files[n]) for n in ("content.xml", "styles.xml") if n in files}
    blocks: list[Block] = []
    seen_keys: set[str] = set()
    for para in _paragraphs(parts, fmt):
        _normalize(para.element)
        key = para.key
        n = 1
        while key in seen_keys:
            n += 1
            key = f"{para.key}~{n}"
        seen_keys.add(key)
        blocks.append(
            Block(key, _serialized(para.element).text, {"part": para.part, "p": para.index}, para.kind)
        )
    segmentation = resolve_segmentation(profile.segmentation)
    segments = segments_from_blocks(blocks, source_lang, segmentation)
    resolved = profile.to_dict()
    resolved.update({"format": fmt, "source_lang": source_lang, **profile_extras(segmentation)})
    return ExtractResult(fmt, segments, resolved, None, [])  # type: ignore[arg-type]


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    from lxml import etree

    files = _read_zip(data)
    fmt = str(profile.get("format") or _format_of("", files))
    parts: dict[str, Any] = {n: _parse(files[n]) for n in ("content.xml", "styles.xml") if n in files}
    target_lang = target_lang_of(profile)
    by_block: dict[tuple[str, int], list[tuple[int, int, str]]] = {}
    for loc, text in targets:
        if "part" in loc and "p" in loc:
            by_block.setdefault((str(loc["part"]), int(loc["p"])), []).append(
                (int(loc.get("start", -1)), int(loc.get("end", -1)), text)
            )
    plans = []
    for para in _paragraphs(parts, fmt):
        reps = by_block.get((para.part, para.index))
        if not reps:
            continue
        starts, ends = _normalize(para.element)
        ser = _serialized(para.element)
        plans.append((para.element, ser, apply_block(ser.text, reps, target_lang), starts, ends))
    for p, ser, new_text, starts, ends in plans:
        tokens = inline.deserialize(new_text, ser.elements)
        used = {id(v) for k, v in _walk_tokens(tokens) if k == "elem"}
        for el in ser.elements:  # keep footnotes, frames and fields a translation left out
            if (
                _is_protected(el)
                and id(el) not in used
                and not any(a is el for e in ser.elements for a in e.iterancestors())
            ):
                tokens.append(("elem", el))
        inline.assign_content(p, [*(("elem", e) for e in starts), *tokens, *(("elem", e) for e in ends)])
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            payload = files[info.filename]
            if info.filename in parts:
                payload = etree.tostring(parts[info.filename], xml_declaration=True, encoding="UTF-8")
            compress = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
            dst.writestr(info, payload, compress_type=compress)
    return out.getvalue()


def _walk_tokens(tokens: list[inline.Token]) -> Iterator[inline.Token]:
    for kind, value in tokens:
        yield kind, value
        if kind == "elem":
            yield from _walk_tokens(inline.content_tokens(value))
