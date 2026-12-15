"""PowerPoint presentations (.pptx).

Slides in order; on each slide the title first, then text boxes, shapes, groups (opened)
and tables in reading order (top to bottom, then left to right), then the speaker notes.
Each paragraph is a block, split into sentences; bold, colour and links inside a sentence
become ``<g1>…</g1>`` tags and slide-number or date fields ``<x2/>`` tags, so the export
keeps each run's formatting (:mod:`dayframe.translate.formats.ooxml`). Charts and SmartArt are not
read (a warning says how many were skipped).
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

from ..errors import ValidationError
from ..formats import ooxml
from ..formats.base import ExtractResult, FormatProfile
from ..formats.prose import (
    Block,
    apply_block,
    profile_extras,
    resolve_segmentation,
    segments_from_blocks,
    target_lang_of,
)

_TITLE_TYPES: Final = frozenset({"TITLE", "CENTER_TITLE", "VERTICAL_TITLE", "SUBTITLE"})
_FOOTER_TYPES: Final = frozenset({"FOOTER", "DATE", "SLIDE_NUMBER", "HEADER"})


def _open(data: bytes) -> Any:
    from pptx import Presentation

    try:
        return Presentation(io.BytesIO(data))
    except Exception as exc:
        raise ValidationError(f"cannot read pptx: {exc}") from exc


@dataclass
class _Paragraph:
    key: str
    ref: dict[str, Any]
    kind: str
    element: Any


def _placeholder_type(shape: Any) -> str | None:
    if not getattr(shape, "is_placeholder", False):
        return None
    try:
        kind = shape.placeholder_format.type
    except (AttributeError, ValueError):
        return None
    return getattr(kind, "name", None)


def _order(shape: Any) -> tuple[int, int, int, int]:
    title = 0 if _placeholder_type(shape) in _TITLE_TYPES else 1
    footer = 1 if _placeholder_type(shape) in _FOOTER_TYPES else 0
    top = int(shape.top) if getattr(shape, "top", None) is not None else 0
    left = int(shape.left) if getattr(shape, "left", None) is not None else 0
    # Rows of text a little out of line still read left to right: round to ~0.5 cm.
    return (footer * 2 + title, top // 180000, left, int(shape.shape_id))


def _shapes(shapes: Any, skipped: list[str]) -> Iterator[Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in sorted(shapes, key=_order):
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _shapes(shape.shapes, skipped)
        elif getattr(shape, "has_chart", False) and shape.has_chart:
            skipped.append("chart")
        elif _is_smartart(shape):
            skipped.append("SmartArt")
        else:
            yield shape


def _is_smartart(shape: Any) -> bool:
    el = shape._element
    return any("diagram" in (g.get("uri") or "") for g in el.iter(f"{{{ooxml.A}}}graphicData"))


def _a(name: str) -> str:
    return f"{{{ooxml.A}}}{name}"


def _paragraphs(prs: Any, skipped: list[str]) -> Iterator[_Paragraph]:
    for s, slide in enumerate(prs.slides, start=1):
        for shape in _shapes(slide.shapes, skipped):
            sid = int(shape.shape_id)
            ptype = _placeholder_type(shape)
            kind = "heading" if ptype in _TITLE_TYPES else "footer" if ptype in _FOOTER_TYPES else "body"
            if getattr(shape, "has_table", False) and shape.has_table:
                for r, row in enumerate(shape.table.rows, start=1):
                    for c, cell in enumerate(row.cells, start=1):
                        if cell.is_spanned:
                            continue
                        body = cell._tc.find(_a("txBody"))
                        if body is None:
                            continue
                        for k, p in enumerate(body.findall(_a("p")), start=1):
                            yield _Paragraph(
                                f"S{s}.sh{sid}.R{r}C{c}.p{k}",
                                {"slide": s, "shape": sid, "row": r, "col": c, "para": k},
                                "table_cell",
                                p,
                            )
            elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                body = shape.text_frame._txBody
                for k, p in enumerate(body.findall(_a("p")), start=1):
                    yield _Paragraph(f"S{s}.sh{sid}.p{k}", {"slide": s, "shape": sid, "para": k}, kind, p)
        if slide.has_notes_slide:
            holder = slide.notes_slide.notes_placeholder
            if holder is not None and holder.has_text_frame:
                body = holder.text_frame._txBody
                for k, p in enumerate(body.findall(_a("p")), start=1):
                    yield _Paragraph(f"S{s}.notes.p{k}", {"slide": s, "notes": True, "para": k}, "notes", p)


def _ref_key(ref: dict[str, Any]) -> tuple[Any, ...]:
    return (
        ref.get("slide"),
        ref.get("shape"),
        bool(ref.get("notes")),
        ref.get("row"),
        ref.get("col"),
        ref.get("para"),
    )


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    prs = _open(data)
    skipped: list[str] = []
    blocks = [
        Block(key=p.key, text=ooxml.read_paragraph(p.element, ooxml.DRAWING).text, ref=p.ref, kind=p.kind)
        for p in _paragraphs(prs, skipped)
    ]
    segmentation = resolve_segmentation(profile.segmentation)
    segments = segments_from_blocks(blocks, source_lang, segmentation)
    warnings = [f"{skipped.count(kind)} {kind} object(s) not read" for kind in sorted(set(skipped))]
    resolved = profile.to_dict()
    resolved.update({"format": "pptx", "source_lang": source_lang, **profile_extras(segmentation)})
    return ExtractResult("pptx", segments, resolved, None, warnings)


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    prs = _open(data)
    target_lang = target_lang_of(profile)
    by_block: dict[tuple[Any, ...], list[tuple[int, int, str]]] = {}
    for loc, text in targets:
        by_block.setdefault(_ref_key(loc), []).append(
            (int(loc.get("start", -1)), int(loc.get("end", -1)), text)
        )
    plans = []
    for para in _paragraphs(prs, []):
        reps = by_block.get(_ref_key(para.ref))
        if reps:
            read = ooxml.read_paragraph(para.element, ooxml.DRAWING)
            plans.append((read, apply_block(read.text, reps, target_lang)))
    for read, new_text in plans:
        ooxml.write_paragraph(read, new_text, ooxml.DRAWING, target_lang)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()
