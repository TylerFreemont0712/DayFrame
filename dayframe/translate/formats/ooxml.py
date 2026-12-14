"""Word and PowerPoint paragraphs as tagged text, and back.

An Office paragraph is a list of *runs*, each with its own formatting. The run format that
covers most of the paragraph is its *base*: text in that format is plain text. Runs in any
other format (bold, italic, a colour, a link) become ``<gN>…</gN>``; things that are not
text (images, fields such as page numbers, footnote marks, equations, content controls)
become ``<xN/>``. Bookmarks and comment anchors are kept at the start and end of the
paragraph. Tabs are ``\\t`` and line breaks ``\\n``.

On export the translated text is parsed back (:func:`dayframe.translate.formats.inline.parse_tree`):
plain text gets new runs in the base format, ``<gN>`` text gets the format of the run it
came from, and ``<xN/>`` puts the original element back. Protected elements a translation
leaves out are added at the end of the paragraph, so no image or field is ever lost.
Tracked changes are accepted (deleted text stays deleted).
"""

from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from lxml import etree

from ..formats.inline import Node, parse_tree

W: Final = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A: Final = "http://schemas.openxmlformats.org/drawingml/2006/main"
MC: Final = "http://schemas.openxmlformats.org/markup-compatibility/2006"
XML_SPACE: Final = "{http://www.w3.org/XML/1998/namespace}space"


def local(el: Any) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def ns_of(el: Any) -> str:
    tag = el.tag
    return tag[1:].split("}", 1)[0] if isinstance(tag, str) and tag.startswith("{") else ""


@dataclass
class Unit:
    kind: Literal["run", "atom", "link"]
    elements: list[Any]
    text: str = ""
    fmt: str = ""
    children: list[Unit] = field(default_factory=list)


@dataclass
class Tag:
    kind: Literal["run", "atom", "link"]
    elements: list[Any]
    template: Any = None


@dataclass
class Para:
    """One paragraph, read: its tagged text and what the tags stand for."""

    element: Any
    text: str
    tags: list[Tag]
    base: Any  # the run whose format plain text gets (None: a bare run)
    head: list[Any]  # paragraph properties: stay first
    hoist_start: list[Any]
    hoist_end: list[Any]
    tail: list[Any]  # stay last (PowerPoint's end-of-paragraph properties)
    tracked_changes: bool = False


# ----------------------------------------------------------------------------- formats
_IGNORED_ATTRS: Final = frozenset(
    {"lang", "altLang", "dirty", "err", "noProof", "smtClean", "smtId", "bmk", "eastAsia", "bidi"}
)
_IGNORED_PROPS: Final = frozenset(
    {"lang", "noProof", "szCs", "bCs", "iCs", "kern", "proofErr", "rtl", "cs", "webHidden"}
)


def canonical_format(props: Any) -> str:
    """A run-properties element as a comparable string, ignoring what does not change how
    the text looks (language tags, spell-check state, complex-script sizes)."""
    if props is None:
        return ""
    clone = copy.deepcopy(props)
    for el in list(clone.iter()):
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib):
            if attr.rsplit("}", 1)[-1] in _IGNORED_ATTRS:
                del el.attrib[attr]
    for child in list(clone):
        name = local(child)
        hint_only = name == "rFonts" and all(a.rsplit("}", 1)[-1] == "hint" for a in child.attrib)
        if name in _IGNORED_PROPS or hint_only:
            clone.remove(child)
    if len(clone) == 0 and not clone.attrib:
        return ""
    return str(etree.tostring(clone, method="c14n").decode())


def _base_format(units: Sequence[Unit]) -> str | None:
    """The format covering most characters (ties: the first seen)."""
    weights: Counter[str] = Counter()
    order: dict[str, int] = {}
    for u in units:
        if u.kind == "run" and u.text.strip():
            weights[u.fmt] += len(u.text)
            order.setdefault(u.fmt, len(order))
    if not weights:
        return None
    return min(weights, key=lambda f: (-weights[f], order[f]))


def serialize_units(units: Sequence[Unit], base_fmt: str | None, tags: list[Tag]) -> str:
    """Tagged text for ``units``; appends what each tag stands for to ``tags``."""
    out: list[str] = []
    i = 0
    while i < len(units):
        u = units[i]
        if u.kind == "run":
            if u.fmt == base_fmt or not u.text.strip():
                out.append(u.text)
                i += 1
                continue
            j = i
            texts: list[str] = []
            while (
                j < len(units)
                and units[j].kind == "run"
                and (
                    units[j].fmt == u.fmt
                    or (
                        not units[j].text.strip()
                        and j > i
                        and j + 1 < len(units)
                        and units[j + 1].kind == "run"
                        and units[j + 1].fmt == u.fmt
                    )
                )
            ):
                texts.append(units[j].text)
                j += 1
            tags.append(Tag("run", [units[k].elements[0] for k in range(i, j)], template=u.elements[0]))
            n = len(tags)
            out.append(f"<g{n}>{''.join(texts)}</g{n}>")
            i = j
        elif u.kind == "atom":
            tags.append(Tag("atom", u.elements))
            out.append(f"<x{len(tags)}/>")
            i += 1
        else:
            first_run = next((c.elements[0] for c in u.children if c.kind == "run"), None)
            tags.append(Tag("link", u.elements, template=first_run))
            n = len(tags)
            inner = serialize_units(u.children, _base_format(u.children), tags)
            out.append(f"<g{n}>{inner}</g{n}>")
            i += 1
    return "".join(out)


# ------------------------------------------------------------------------------ dialects
@dataclass(frozen=True)
class Dialect:
    ns: str
    #: The units of a paragraph, plus head/hoist/tail elements and whether changes are tracked.
    read: Callable[[Any], tuple[list[Unit], list[Any], list[Any], list[Any], list[Any], bool]]
    #: New elements for ``text`` in the format of ``template`` (a run, or None).
    make_runs: Callable[[Any, str, str | None], list[Any]]


def read_paragraph(p: Any, dialect: Dialect) -> Para:
    units, head, hoist_start, hoist_end, tail, tracked = dialect.read(p)
    tags: list[Tag] = []
    base_fmt = _base_format(units)
    text = serialize_units(units, base_fmt, tags)
    base = next(
        (u.elements[0] for u in units if u.kind == "run" and u.fmt == base_fmt and u.text.strip()), None
    )
    if base is None:
        base = next((u.elements[0] for u in _walk_units(units) if u.kind == "run"), None)
    return Para(p, text, tags, base, head, hoist_start, hoist_end, tail, tracked)


def _walk_units(units: Iterable[Unit]) -> Iterable[Unit]:
    for u in units:
        yield u
        yield from _walk_units(u.children)


def write_paragraph(para: Para, new_text: str, dialect: Dialect, lang: str | None) -> None:
    """Replace the paragraph's content with ``new_text`` (tagged, as :func:`read_paragraph`
    gave it, translated)."""
    tree = parse_tree(new_text, len(para.tags))
    used: set[int] = set()
    content: list[Any] = []

    def emit(nodes: Sequence[Node], template: Any, out: list[Any]) -> None:
        for node in nodes:
            if node[0] == "text":
                if node[1]:
                    out.extend(dialect.make_runs(template, node[1], lang))
                continue
            n = node[1]
            tag = para.tags[n - 1]
            used.add(n)
            if tag.kind == "atom" or node[0] == "x":
                out.extend(tag.elements)
            elif tag.kind == "run":
                emit(node[2], tag.template, out)
            else:  # a link: keep its element (target, tooltip), refill its runs
                link = tag.elements[0]
                inner: list[Any] = []
                emit(node[2], tag.template if tag.template is not None else template, inner)
                for child in list(link):
                    link.remove(child)
                for child in inner:
                    link.append(child)
                out.append(link)

    emit(tree, para.base, content)
    for n, tag in enumerate(para.tags, start=1):  # never lose an image or a field
        if tag.kind == "atom" and n not in used:
            content.extend(tag.elements)
    p = para.element
    for child in list(p):
        p.remove(child)
    for el in [*para.head, *para.hoist_start, *content, *para.hoist_end, *para.tail]:
        p.append(el)


# ---------------------------------------------------------------------------------- Word
def _w(name: str) -> str:
    return f"{{{W}}}{name}"


_W_FLATTEN: Final = frozenset({"ins", "moveTo", "smartTag", "customXml", "dir", "bdo"})
_W_DROP: Final = frozenset(
    {
        "del",
        "moveFrom",
        "proofErr",
        "permStart",
        "permEnd",
        "moveFromRangeStart",
        "moveFromRangeEnd",
        "moveToRangeStart",
        "moveToRangeEnd",
    }
)
_W_HOIST_START: Final = frozenset({"bookmarkStart", "commentRangeStart"})
_W_HOIST_END: Final = frozenset({"bookmarkEnd", "commentRangeEnd"})
_W_TEXT_CHILDREN: Final = frozenset(
    {"rPr", "t", "tab", "br", "cr", "noBreakHyphen", "softHyphen", "lastRenderedPageBreak"}
)


def _w_run_text(r: Any) -> str | None:
    """The text of a plain run, or None when it holds something else (an image, a field
    character, a footnote mark…)."""
    parts: list[str] = []
    for child in r:
        name = local(child)
        if name not in _W_TEXT_CHILDREN:
            return None
        if name == "t":
            parts.append(child.text or "")
        elif name == "tab":
            parts.append("\t")
        elif name == "br":
            if child.get(_w("type")) in ("page", "column"):
                return None
            parts.append("\n")
        elif name == "cr":
            parts.append("\n")
        elif name == "noBreakHyphen":
            parts.append("‑")
        elif name == "softHyphen":
            parts.append("­")
    return "".join(parts)


def _fld_char(r: Any) -> str | None:
    if local(r) != "r":
        return None
    el = r.find(_w("fldChar"))
    return el.get(_w("fldCharType")) if el is not None else None


def _w_units(items: Sequence[Any], state: dict[str, Any]) -> list[Unit]:
    units: list[Unit] = []
    field_depth = 0
    field_elements: list[Any] = []
    for el in items:
        name = local(el)
        if field_depth:  # inside a complex field: everything up to its end is one atom
            field_elements.append(el)
            kind = _fld_char(el)
            if kind == "begin":
                field_depth += 1
            elif kind == "end":
                field_depth -= 1
                if field_depth == 0:
                    units.append(Unit("atom", field_elements))
                    field_elements = []
            continue
        if name == "r":
            if _fld_char(el) == "begin":
                field_depth = 1
                field_elements = [el]
                continue
            text = _w_run_text(el)
            if text is None:
                units.append(Unit("atom", [el]))
            elif text:
                units.append(Unit("run", [el], text, canonical_format(el.find(_w("rPr")))))
            continue
        if name == "hyperlink":
            units.append(Unit("link", [el], children=_w_units(list(el), state)))
            continue
        if name in _W_FLATTEN:
            if name in ("ins", "moveTo"):
                state["tracked"] = True
            units.extend(_w_units(list(el), state))
            continue
        if name in _W_DROP:
            if name in ("del", "moveFrom"):
                state["tracked"] = True
            continue
        if name in _W_HOIST_START:
            state["hoist_start"].append(el)
            continue
        if name in _W_HOIST_END:
            state["hoist_end"].append(el)
            continue
        if not isinstance(el.tag, str):
            continue  # comments, processing instructions
        units.append(Unit("atom", [el]))  # fields, equations, content controls, unknowns
    if field_elements:  # a field that never ends: keep what there is
        units.append(Unit("atom", field_elements))
    return units


def _w_read(p: Any) -> tuple[list[Unit], list[Any], list[Any], list[Any], list[Any], bool]:
    head = [c for c in p if local(c) == "pPr"]
    state: dict[str, Any] = {"hoist_start": [], "hoist_end": [], "tracked": False}
    units = _w_units([c for c in p if local(c) != "pPr"], state)
    return units, head, state["hoist_start"], state["hoist_end"], [], bool(state["tracked"])


def _w_props(template: Any, lang: str | None) -> Any:
    props = template.find(_w("rPr")) if template is not None else None
    if props is None:
        return None
    clone = copy.deepcopy(props)
    for child in list(clone):
        if local(child) in ("lang", "noProof"):
            clone.remove(child)
    return clone


def _w_make_runs(template: Any, text: str, lang: str | None) -> list[Any]:
    run = etree.Element(_w("r"), nsmap=template.nsmap if template is not None else {"w": W})
    props = _w_props(template, lang)
    if props is not None:
        run.append(props)
    buf: list[str] = []

    def flush() -> None:
        if buf:
            t = etree.SubElement(run, _w("t"))
            t.text = "".join(buf)
            t.set(XML_SPACE, "preserve")
            buf.clear()

    for ch in text:
        if ch == "\t":
            flush()
            etree.SubElement(run, _w("tab"))
        elif ch == "\n":
            flush()
            etree.SubElement(run, _w("br"))
        else:
            buf.append(ch)
    flush()
    return [run]


WORD: Final = Dialect(W, _w_read, _w_make_runs)


# ---------------------------------------------------------------------------- PowerPoint
def _a(name: str) -> str:
    return f"{{{A}}}{name}"


def _a_read(p: Any) -> tuple[list[Unit], list[Any], list[Any], list[Any], list[Any], bool]:
    head: list[Any] = []
    tail: list[Any] = []
    units: list[Unit] = []
    for child in p:
        name = local(child)
        if name == "pPr":
            head.append(child)
        elif name == "endParaRPr":
            tail.append(child)
        elif name == "r":
            t = child.find(_a("t"))
            text = (t.text or "") if t is not None else ""
            if text:
                units.append(Unit("run", [child], text, canonical_format(child.find(_a("rPr")))))
        elif name == "br":  # a line break inside the paragraph: plain "\n"
            units.append(Unit("run", [child], "\n"))
        elif isinstance(child.tag, str):
            units.append(Unit("atom", [child]))  # slide numbers, dates, equations
    return units, head, [], [], tail, False


def _a_make_runs(template: Any, text: str, lang: str | None) -> list[Any]:
    props = template.find(_a("rPr")) if template is not None else None
    out: list[Any] = []
    for i, line in enumerate(text.split("\n")):
        if i:
            br = etree.Element(_a("br"))
            if props is not None:
                br.append(_a_props(props, lang))
            out.append(br)
        if not line:
            continue
        run = etree.Element(_a("r"))
        if props is not None:
            run.append(_a_props(props, lang))
        t = etree.SubElement(run, _a("t"))
        t.text = line
        out.append(run)
    return out


def _a_props(props: Any, lang: str | None) -> Any:
    clone = copy.deepcopy(props)
    for attr in ("dirty", "err", "smtClean"):
        clone.attrib.pop(attr, None)
    if lang:
        clone.set("lang", {"en": "en-US", "ja": "ja-JP"}.get(lang, lang))
        clone.attrib.pop("altLang", None)
    return clone


DRAWING: Final = Dialect(A, _a_read, _a_make_runs)


def in_fallback(el: Any) -> bool:
    """True inside ``mc:Fallback`` (a copy of content for old readers)."""
    return any(local(a) == "Fallback" and ns_of(a) == MC for a in el.iterancestors())


__all__ = [
    "DRAWING",
    "MC",
    "WORD",
    "A",
    "Dialect",
    "Para",
    "Tag",
    "Unit",
    "W",
    "canonical_format",
    "in_fallback",
    "local",
    "read_paragraph",
    "write_paragraph",
]
