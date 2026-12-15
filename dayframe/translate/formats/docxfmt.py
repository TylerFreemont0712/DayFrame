"""Word documents (.docx).

**Layout 2** (every new import) reads every paragraph in the file, in order: the body,
tables (nested ones too), text boxes, headers, footers, footnotes and endnotes. Headings,
list items, captions and table cells are told apart by their styles. Paragraphs are split
into sentences; bold, italic and links inside a sentence become ``<g1>…</g1>`` tags, and
images, fields and footnote marks ``<x2/>`` tags (:mod:`dayframe.translate.formats.ooxml`), so the
export keeps the formatting.

**Layout 1** (documents imported before layout 2 existed) reads body paragraphs and table
paragraphs, one segment each, and writes the translation into the first run. Re-importing
such a document keeps layout 1 so its segments keep their keys; import it under a new name
to move it to layout 2.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

from lxml import etree

from ..errors import ValidationError
from ..formats import ooxml
from ..formats.base import ExtractedSegment, ExtractResult, FormatProfile
from ..formats.jsonfmt import _translatable
from ..formats.prose import (
    Block,
    apply_block,
    profile_extras,
    resolve_segmentation,
    segments_from_blocks,
    target_lang_of,
)

LAYOUT_VERSION: Final = 2
_CT: Final = "application/vnd.openxmlformats-officedocument.wordprocessingml."
_PART_KINDS: Final = {
    _CT + "document.main+xml": "body",
    _CT + "template.main+xml": "body",
    _CT + "document.macroEnabled.main+xml": "body",
    _CT + "header+xml": "header",
    _CT + "footer+xml": "footer",
    _CT + "footnotes+xml": "footnote",
    _CT + "endnotes+xml": "footnote",
}
_PART_ORDER: Final = {"body": 0, "header": 1, "footer": 2, "footnote": 3}


def _open(data: bytes) -> Any:
    import docx

    try:
        return docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ValidationError(f"cannot read docx: {exc}") from exc


def _layout(profile: FormatProfile | dict[str, Any]) -> int:
    value = profile.get("layout_version") if isinstance(profile, dict) else profile.layout_version
    return int(value) if value else LAYOUT_VERSION


# ------------------------------------------------------------------------------ layout 2
@dataclass
class _Part:
    name: str  # "word/document.xml"
    kind: str
    part: Any
    root: Any
    is_xml_part: bool

    def save(self) -> None:
        if not self.is_xml_part:
            self.part._blob = etree.tostring(
                self.root, xml_declaration=True, encoding="UTF-8", standalone=True
            )


def _parts(doc: Any) -> list[_Part]:
    from docx.opc.part import XmlPart

    found: list[_Part] = []
    for part in doc.part.package.iter_parts():
        kind = _PART_KINDS.get(part.content_type)
        if kind is None:
            continue
        name = str(part.partname).lstrip("/")
        if isinstance(part, XmlPart):
            found.append(_Part(name, kind, part, part.element, True))
        else:
            try:
                root = etree.fromstring(part.blob)
            except etree.XMLSyntaxError:
                continue
            found.append(_Part(name, kind, part, root, False))
    found.sort(key=lambda p: (_PART_ORDER[p.kind], p.name))
    return found


def _styles(doc: Any) -> dict[str, str]:
    """Paragraph style id → lower-case style name."""
    names: dict[str, str] = {}
    try:
        root = doc.styles.element
    except Exception:
        return names
    for style in root.iter(f"{{{ooxml.W}}}style"):
        sid = style.get(f"{{{ooxml.W}}}styleId")
        name_el = style.find(f"{{{ooxml.W}}}name")
        if sid:
            name = name_el.get(f"{{{ooxml.W}}}val") if name_el is not None else sid
            names[sid] = (name or sid).lower()
    return names


def _w(name: str) -> str:
    return f"{{{ooxml.W}}}{name}"


def _kind(p: Any, part_kind: str, styles: dict[str, str], in_table: bool) -> str:
    ppr = p.find(_w("pPr"))
    style = ""
    if ppr is not None:
        ps = ppr.find(_w("pStyle"))
        if ps is not None:
            sid = ps.get(_w("val")) or ""
            style = styles.get(sid, sid.lower())
        outline = ppr.find(_w("outlineLvl"))
        if (
            outline is not None
            and (outline.get(_w("val")) or "9").isdigit()
            and int(outline.get(_w("val")) or "9") < 9
        ):
            return "heading"
    if style.startswith(("heading", "title", "subtitle", "見出し", "表題", "副題")):
        return "heading"
    if style in ("caption", "図表番号"):
        return "caption"
    if part_kind in ("header", "footer", "footnote"):
        return part_kind
    if in_table:
        return "table_cell"
    if (ppr is not None and ppr.find(_w("numPr")) is not None) or style.startswith("list"):
        return "list_item"
    return "body"


@dataclass
class _Paragraph:
    key: str
    part: str
    index: int
    element: Any
    kind: str


def _paragraphs(doc: Any, parts: list[_Part]) -> Iterator[_Paragraph]:
    styles = _styles(doc)
    for part in parts:
        prefix = "" if part.kind == "body" else part.name.rsplit("/", 1)[-1].split(".")[0] + "."
        tables = {
            t: i
            for i, t in enumerate((t for t in part.root.iter(_w("tbl")) if not ooxml.in_fallback(t)), start=1)
        }
        boxes = {
            b: i
            for i, b in enumerate(
                (b for b in part.root.iter(_w("txbxContent")) if not ooxml.in_fallback(b)), start=1
            )
        }
        body_count = 0
        index = 0
        for p in part.root.iter(_w("p")):
            if ooxml.in_fallback(p):
                continue
            index += 1
            key, in_table = _key(p, tables, boxes)
            if key is None:
                body_count += 1
                key = f"P{body_count}"
            yield _Paragraph(prefix + key, part.name, index, p, _kind(p, part.kind, styles, in_table))


def _key(p: Any, tables: dict[Any, int], boxes: dict[Any, int]) -> tuple[str | None, bool]:
    """``T2R1C3P1`` for a table paragraph, ``TB1P2`` for a text box one, else None."""
    parent = p.getparent()
    name = ooxml.local(parent) if parent is not None else ""
    if name == "tc":
        tc = parent
        tr = tc.getparent()
        tbl = tr.getparent() if tr is not None else None
        if tr is not None and tbl is not None:
            r = [c for c in tbl if ooxml.local(c) == "tr"].index(tr) + 1
            c = [c for c in tr if ooxml.local(c) == "tc"].index(tc) + 1
            k = [x for x in tc if ooxml.local(x) == "p"].index(p) + 1
            return f"T{tables.get(tbl, 0)}R{r}C{c}P{k}", True
    if name == "txbxContent":
        k = [x for x in parent if ooxml.local(x) == "p"].index(p) + 1
        return f"TB{boxes.get(parent, 0)}P{k}", False
    if name == "sdtContent" and parent is not None:  # a content control around paragraphs
        return None, any(ooxml.local(a) == "tc" for a in p.iterancestors())
    return None, False


def _extract_v2(data: bytes, profile: FormatProfile, source_lang: str) -> ExtractResult:
    doc = _open(data)
    parts = _parts(doc)
    blocks: list[Block] = []
    tracked = 0
    for para in _paragraphs(doc, parts):
        read = ooxml.read_paragraph(para.element, ooxml.WORD)
        tracked += read.tracked_changes
        blocks.append(
            Block(key=para.key, text=read.text, ref={"part": para.part, "p": para.index}, kind=para.kind)
        )
    segmentation = resolve_segmentation(profile.segmentation)
    segments = segments_from_blocks(blocks, source_lang, segmentation)
    warnings = []
    if tracked:
        warnings.append(f"{tracked} paragraph(s) have tracked changes; the export accepts them")
    resolved = profile.to_dict()
    resolved.update(
        {
            "format": "docx",
            "source_lang": source_lang,
            "layout_version": LAYOUT_VERSION,
            **profile_extras(segmentation),
        }
    )
    return ExtractResult("docx", segments, resolved, None, warnings)


def _render_v2(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    doc = _open(data)
    parts = _parts(doc)
    target_lang = target_lang_of(profile)
    by_block: dict[tuple[str, int], list[tuple[int, int, str]]] = {}
    for loc, text in targets:
        if "part" in loc and "p" in loc:
            by_block.setdefault((str(loc["part"]), int(loc["p"])), []).append(
                (int(loc.get("start", -1)), int(loc.get("end", -1)), text)
            )
    plans = []
    for para in _paragraphs(doc, parts):
        reps = by_block.get((para.part, para.index))
        if reps:
            read = ooxml.read_paragraph(para.element, ooxml.WORD)
            plans.append((read, apply_block(read.text, reps, target_lang)))
    for read, new_text in plans:  # read everything first: writing moves elements around
        ooxml.write_paragraph(read, new_text, ooxml.WORD, target_lang)
    for part in parts:
        part.save()
    _set_language(doc, target_lang)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _set_language(doc: Any, lang: str) -> None:
    """Point the document's default proofing language at the target language."""
    try:
        root = doc.styles.element
    except Exception:
        return
    rpr = root.find(f"{_w('docDefaults')}/{_w('rPrDefault')}/{_w('rPr')}")
    if rpr is None:
        return
    lang_el = rpr.find(_w("lang"))
    if lang_el is None:
        return
    if lang == "en":
        lang_el.set(_w("val"), "en-US")
    else:
        lang_el.set(_w("eastAsia"), "ja-JP")


# ------------------------------------------------------------------------------ layout 1
def _paragraphs_v1(doc: Any) -> Iterator[tuple[str, dict[str, Any], Any]]:
    for i, p in enumerate(doc.paragraphs):
        yield f"P{i + 1}", {"kind": "p", "index": i}, p
    for t, table in enumerate(doc.tables):
        for r, row in enumerate(table.rows):
            for c, cell in enumerate(row.cells):
                for k, p in enumerate(cell.paragraphs):
                    yield (
                        f"T{t + 1}R{r + 1}C{c + 1}P{k + 1}",
                        {"kind": "t", "table": t, "row": r, "cell": c, "index": k},
                        p,
                    )


def _extract_v1(data: bytes, profile: FormatProfile, source_lang: str) -> ExtractResult:
    doc = _open(data)
    segments: list[ExtractedSegment] = []
    seen: set[str] = set()
    for key, locator, p in _paragraphs_v1(doc):
        text = p.text
        if key in seen or not _translatable(text, source_lang):
            continue
        seen.add(key)
        segments.append(ExtractedSegment(key=key, source=text, locator=locator))
    resolved = profile.to_dict()
    resolved.update({"format": "docx", "layout_version": 1, "source_lang": source_lang})
    return ExtractResult("docx", segments, resolved, None, [])


def _render_v1(data: bytes, targets: list[tuple[dict[str, Any], str]]) -> bytes:
    doc = _open(data)
    by_locator = {tuple(sorted(loc.items())): text for loc, text in targets}
    for _key, locator, p in _paragraphs_v1(doc):
        text = by_locator.get(tuple(sorted(locator.items())))
        if text is None:
            continue
        runs = p.runs
        if runs:
            runs[0].text = text
            for run in runs[1:]:
                run.text = ""
        else:
            p.add_run(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# --------------------------------------------------------------------------------- entry
def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    if _layout(profile) == 1:
        return _extract_v1(data, profile, source_lang)
    return _extract_v2(data, profile, source_lang)


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    # Profiles stored before layout 2 have no layout_version: they are layout 1.
    if int(profile.get("layout_version") or 1) == 1:
        return _render_v1(data, targets)
    return _render_v2(data, profile, targets)
