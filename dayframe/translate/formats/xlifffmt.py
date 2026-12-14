"""XLIFF 1.2 and 2.0 exchange files.

One ``<trans-unit>`` (1.2) or ``<segment>`` (2.0) is one segment. Inline codes become tags
the editor protects: paired ones (``<g>``, ``<pc>``, ``<mrk>``) are ``<gN>…</gN>`` and
standalone or native-code ones (``<x/>``, ``<ph>``, ``<bpt>``, ``<sc/>``…) are ``<xN/>``.
Existing targets are imported; units marked ``translate="no"`` are skipped; ``maxwidth``
(1.2, in characters) becomes the length limit; notes go into the segment notes.

Export writes each translation into ``<target>`` (created after ``<source>`` when missing)
with the original inline codes and marks it translated; nothing else changes.
"""

from __future__ import annotations

import copy
import io
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

from ..errors import ValidationError
from ..formats import inline
from ..formats.base import ExtractedSegment, ExtractResult, FormatProfile

X12: Final = "urn:oasis:names:tc:xliff:document:1.2"
X20: Final = "urn:oasis:names:tc:xliff:document:2.0"
_PAIRED: Final = frozenset({"g", "pc", "mrk"})


def _local(el: Any) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _parse(data: bytes) -> Any:
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    try:
        return etree.parse(io.BytesIO(data), parser)
    except etree.XMLSyntaxError as exc:
        raise ValidationError(f"cannot read XLIFF: {exc}") from exc


@dataclass
class _Unit:
    key: str
    ref: dict[str, Any]
    holder: Any  # trans-unit (1.2) or segment (2.0)
    source: Any
    target: Any | None
    notes: str | None
    max_length: int | None


def _units(tree: Any) -> tuple[str, list[_Unit]]:
    root = tree.getroot()
    ns = root.tag[1:].split("}", 1)[0] if root.tag.startswith("{") else ""
    version = "2.0" if ns == X20 or (root.get("version") or "").startswith("2") else "1.2"
    q = (lambda n: f"{{{ns}}}{n}") if ns else (lambda n: n)
    files = root.findall(q("file"))
    out: list[_Unit] = []
    used: set[str] = set()

    def unique(key: str) -> str:
        base, k = key, 1
        while key in used:
            k += 1
            key = f"{base}~{k}"
        used.add(key)
        return key

    for f_idx, file_el in enumerate(files, start=1):
        prefix = f"{f_idx}/" if len(files) > 1 else ""
        if version == "1.2":
            for u_idx, tu in enumerate(file_el.iter(q("trans-unit")), start=1):
                if (tu.get("translate") or "yes") == "no":
                    continue
                source = tu.find(q("source"))
                if source is None:
                    continue
                notes = (
                    "\n".join((n.text or "").strip() for n in tu.findall(q("note")) if (n.text or "").strip())
                    or None
                )
                width = tu.get("maxwidth")
                max_len = (
                    int(width)
                    if width and width.isdigit() and (tu.get("size-unit") or "pixel") == "char"
                    else None
                )
                ident = tu.get("resname") or tu.get("id") or str(u_idx)
                out.append(
                    _Unit(
                        unique(prefix + ident),
                        {"file": f_idx, "unit": u_idx},
                        tu,
                        source,
                        tu.find(q("target")),
                        notes,
                        max_len,
                    )
                )
        else:
            for u_idx, unit in enumerate(file_el.iter(q("unit")), start=1):
                if (unit.get("translate") or "yes") == "no":
                    continue
                notes_el = unit.find(q("notes"))
                notes = (
                    "\n".join(
                        (n.text or "").strip() for n in notes_el.findall(q("note")) if (n.text or "").strip()
                    )
                    or None
                    if notes_el is not None
                    else None
                )
                segments = unit.findall(q("segment"))
                for s_idx, seg in enumerate(segments, start=1):
                    source = seg.find(q("source"))
                    if source is None:
                        continue
                    ident = unit.get("name") or unit.get("id") or str(u_idx)
                    if len(segments) > 1:
                        ident += f"/{seg.get('id') or s_idx}"
                    out.append(
                        _Unit(
                            unique(prefix + ident),
                            {"file": f_idx, "unit": u_idx, "segment": s_idx},
                            seg,
                            source,
                            seg.find(q("target")),
                            notes,
                            None,
                        )
                    )
    return version, out


def _is_protected(el: Any) -> bool:
    return _local(el) not in _PAIRED


def _serialize_target(target: Any, source_elements: Sequence[Any]) -> str:
    """The target's text, numbering its codes like the source's (by their ``id``)."""
    by_id = {(_local(e), e.get("id")): n for n, e in enumerate(source_elements, start=1)}
    next_free = len(source_elements)

    def walk(el: Any) -> str:
        nonlocal next_free
        parts: list[str] = [el.text or ""]
        for child in el:
            n = by_id.get((_local(child), child.get("id")))
            if n is None:
                next_free += 1
                n = next_free
            if _is_protected(child):
                parts.append(f"<x{n}/>")
            else:
                parts.append(f"<g{n}>{walk(child)}</g{n}>")
            parts.append(child.tail or "")
        return "".join(parts)

    return walk(target)


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    tree = _parse(data)
    version, units = _units(tree)
    segments: list[ExtractedSegment] = []
    for unit in units:
        ser = inline.serialize(inline.content_tokens(unit.source), is_protected=_is_protected, collapse=False)
        if not inline.plain_text(ser.text).strip():
            continue
        target = _serialize_target(unit.target, ser.elements) if unit.target is not None else None
        segments.append(
            ExtractedSegment(
                key=unit.key,
                source=ser.text,
                locator=unit.ref,
                target=target or None,
                notes=unit.notes,
                max_length=unit.max_length,
                length_unit="chars" if unit.max_length else None,
            )
        )
    resolved = profile.to_dict()
    resolved.update({"format": "xliff", "source_lang": source_lang, "xliff_version": version})
    return ExtractResult("xliff", segments, resolved, tree.docinfo.encoding or "UTF-8", [])


def _ref_key(ref: dict[str, Any]) -> tuple[Any, ...]:
    return (int(ref.get("file", 0)), int(ref.get("unit", 0)), int(ref.get("segment", 0)))


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    from lxml import etree

    tree = _parse(data)
    version, units = _units(tree)
    wanted = {_ref_key(loc): text for loc, text in targets}
    target_lang = "en" if str(profile.get("source_lang") or "ja") == "ja" else "ja"
    root = tree.getroot()
    for unit in _iter_matching(units, wanted):
        text = wanted[_ref_key(unit.ref)]
        ser = inline.serialize(inline.content_tokens(unit.source), is_protected=_is_protected, collapse=False)
        tokens = inline.deserialize(text, [copy.deepcopy(e) for e in ser.elements])
        target = unit.target
        if target is None:
            target = etree.Element(unit.source.tag.replace("source", "target"))
            unit.source.addnext(target)
            target.tail = unit.source.tail
        inline.assign_content(target, tokens)
        if version == "1.2":
            target.set("state", "translated")
        else:
            unit.holder.set("state", "translated")
    if version == "1.2":
        for file_el in root.iter(f"{{{X12}}}file", "file"):
            if not file_el.get("target-language"):
                file_el.set("target-language", target_lang)
    elif not root.get("trgLang"):
        root.set("trgLang", target_lang)
    encoding = tree.docinfo.encoding or "UTF-8"
    return bytes(etree.tostring(tree, xml_declaration=True, encoding=encoding))


def _iter_matching(units: Sequence[_Unit], wanted: dict[tuple[Any, ...], str]) -> Iterator[_Unit]:
    for unit in units:
        if _ref_key(unit.ref) in wanted:
            yield unit
