"""HTML and XHTML pages.

Each block element (``<p>``, ``<h1>``…``<h6>``, ``<li>``, ``<td>``, ``<button>``…) gives one
run of text; inline markup inside it becomes ``<g1>…</g1>`` / ``<x2/>`` tags
(:mod:`dayframe.translate.formats.inline`). Plain runs are split into sentences. ``alt``, ``title``,
``placeholder`` and ``aria-label`` attributes, button values and the page description are
segments too. ``<script>``, ``<style>``, ``<pre>``, ``<code>`` and anything marked
``translate="no"`` or ``class="notranslate"`` are left alone.

Export re-parses the original page and writes the translations into the same elements, so
attributes, links and images survive; ``<html lang>`` is switched to the target language.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

from ..errors import ValidationError
from ..formats import inline
from ..formats.base import ExtractResult, FormatProfile, encode_like
from ..formats.prose import (
    Block,
    apply_block,
    collapse_ws,
    profile_extras,
    resolve_segmentation,
    segments_from_blocks,
    target_lang_of,
)
from ..text.encoding import decode_bytes

BLOCK_TAGS: Final = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "caption",
        "dd",
        "details",
        "dialog",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "header",
        "hgroup",
        "html",
        "legend",
        "li",
        "main",
        "menu",
        "nav",
        "ol",
        "option",
        "optgroup",
        "p",
        "section",
        "select",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "ul",
        "button",
        "label",
        "center",
    }
)
SKIP_TAGS: Final = frozenset(
    {
        "script",
        "style",
        "template",
        "pre",
        "textarea",
        "iframe",
        "object",
        "canvas",
        "noscript",
        "svg",
        "math",
        "head",
    }
)
PROTECTED_INLINE: Final = frozenset(
    {
        "br",
        "wbr",
        "img",
        "input",
        "code",
        "kbd",
        "samp",
        "var",
        "svg",
        "math",
        "script",
        "style",
        "video",
        "audio",
        "picture",
        "object",
        "embed",
        "iframe",
        "hr",
    }
)
TEXT_ATTRS: Final = ("alt", "title", "placeholder", "aria-label")
META_NAMES: Final = frozenset(
    {"description", "keywords", "og:title", "og:description", "twitter:title", "twitter:description"}
)
HEADING_TAGS: Final = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "title", "summary", "legend", "dt"})


def _tag(el: Any) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""  # comments and processing instructions
    return tag.rsplit("}", 1)[-1].lower()


def _no_translate(el: Any) -> bool:
    if not isinstance(el.tag, str):
        return True
    if (el.get("translate") or "").lower() == "no":
        return True
    return "notranslate" in (el.get("class") or "").split()


def _has_block_descendant(el: Any) -> bool:
    return any(_tag(d) in BLOCK_TAGS for d in el.iterdescendants())


def _is_block(el: Any) -> bool:
    tag = _tag(el)
    if tag in BLOCK_TAGS or tag in SKIP_TAGS:
        return True
    parent = el.getparent()
    if tag == "a" and parent is not None and _tag(parent) in _MENU_TAGS:
        return True  # each link of a navigation bar is its own label
    return bool(tag) and tag not in PROTECTED_INLINE and _has_block_descendant(el)


def _is_protected(el: Any) -> bool:
    return _tag(el) in PROTECTED_INLINE or _no_translate(el)


_MENU_TAGS: Final = frozenset({"nav", "menu"})


def _kind(tag: str) -> str:
    if tag == "a":
        return "label"  # a navigation link
    if tag in HEADING_TAGS:
        return "heading"
    if tag == "li":
        return "list_item"
    if tag in ("td", "th"):
        return "table_cell"
    if tag in ("figcaption", "caption"):
        return "caption"
    if tag == "button":
        return "button"
    if tag in ("label", "option"):
        return "label"
    return "body"


@dataclass
class _Run:
    container: Any
    tokens: list[inline.Token]
    span: tuple[int, int]
    serialized: inline.Serialized
    lead: bool
    trail: bool


@dataclass
class _Page:
    root: Any
    encoding: str
    xml: bool


def _parse(data: bytes) -> _Page:
    from lxml import etree, html

    decoded = decode_bytes(data)
    text = decoded.text
    head = text[:200].lstrip().lower()
    is_xml = head.startswith("<?xml")
    if is_xml:  # the declaration would make lxml.html refuse a str
        text = text[text.find("?>") + 2 :] if "?>" in text else text
    try:
        root = html.document_fromstring(text)
    except (etree.ParserError, ValueError) as exc:
        raise ValidationError(f"cannot read HTML: {exc}") from exc
    return _Page(root, decoded.encoding, is_xml)


def _walk(root: Any) -> Iterator[tuple[Any, list[_Run]]]:
    """Containers in document order, with their runs of translatable text."""
    stack = [root]
    while stack:
        el = stack.pop()
        tag = _tag(el)
        if (tag in SKIP_TAGS and tag != "head") or _no_translate(el):
            continue
        if tag == "head":
            for child in el:
                if _tag(child) == "title":
                    stack.append(child)
            continue
        tokens = inline.content_tokens(el)
        runs: list[_Run] = []
        for start, end in inline.runs_of(tokens, _is_block):
            piece = tokens[start:end]
            ser = inline.serialize(piece, is_protected=_is_protected, collapse=True)
            if not inline.plain_text(ser.text).strip():
                continue
            first, last = piece[0], piece[-1]
            lead = first[0] == "text" and str(first[1])[:1].isspace()
            trail = last[0] == "text" and str(last[1])[-1:].isspace()
            runs.append(_Run(el, tokens, (start, end), ser, lead, trail))
        yield el, runs
        children = [c for c in el if _is_block(c)]
        stack.extend(reversed(children))


def _attr_targets(root: Any) -> Iterator[tuple[Any, str, str]]:
    for el in root.iter():
        if not isinstance(el.tag, str) or _no_translate(el):
            continue
        tag = _tag(el)
        if any(_tag(a) in ("script", "style") for a in el.iterancestors()):
            continue
        for attr in TEXT_ATTRS:
            value = el.get(attr)
            if value and value.strip():
                yield el, attr, value
        if tag == "input" and (el.get("type") or "").lower() in ("submit", "button", "reset"):
            value = el.get("value")
            if value and value.strip():
                yield el, "value", value
        if tag == "meta":
            name = (el.get("name") or el.get("property") or "").lower()
            value = el.get("content")
            if name in META_NAMES and value and value.strip():
                yield el, "content", value


def _blocks(page: _Page) -> list[Block]:
    tree = page.root.getroottree()
    blocks: list[Block] = []
    counters: dict[str, int] = {}
    for el, runs in _walk(page.root):
        tag = _tag(el) or "node"
        for i, run in enumerate(runs):
            counters[tag] = counters.get(tag, 0) + 1
            key = f"{tag}.{counters[tag]}"
            blocks.append(
                Block(
                    key=key,
                    text=run.serialized.text,
                    ref={"path": tree.getpath(el), "run": i},
                    kind=_kind(tag),
                )
            )
    for el, attr, value in _attr_targets(page.root):
        tag = _tag(el)
        counters[f"@{tag}"] = counters.get(f"@{tag}", 0) + 1
        blocks.append(
            Block(
                key=f"{tag}.{counters[f'@{tag}']}@{attr}",
                text=collapse_ws(value),
                ref={"path": tree.getpath(el), "attr": attr},
                kind="label",
            )
        )
    return blocks


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    page = _parse(data)
    segmentation = resolve_segmentation(profile.segmentation)
    segments = segments_from_blocks(_blocks(page), source_lang, segmentation)
    resolved = profile.to_dict()
    resolved.update({"format": "html", "source_lang": source_lang, **profile_extras(segmentation)})
    return ExtractResult("html", segments, resolved, page.encoding, [])


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    from lxml import html

    page = _parse(data)
    tree = page.root.getroottree()
    target_lang = target_lang_of(profile)
    by_run: dict[tuple[str, int], list[tuple[int, int, str]]] = {}
    by_attr: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
    for loc, text in targets:
        rep = (int(loc.get("start", -1)), int(loc.get("end", -1)), text)
        if "attr" in loc:
            by_attr.setdefault((str(loc["path"]), str(loc["attr"])), []).append(rep)
        elif "run" in loc:
            by_run.setdefault((str(loc["path"]), int(loc["run"])), []).append(rep)
    # Collect everything from the untouched tree first, then change it.
    plans: list[tuple[Any, list[inline.Token], dict[tuple[int, int], list[inline.Token]]]] = []
    for el, runs in _walk(page.root):
        path = tree.getpath(el)
        new_runs: dict[tuple[int, int], list[inline.Token]] = {}
        for i, run in enumerate(runs):
            reps = by_run.get((path, i))
            if not reps:
                continue
            new_text = apply_block(run.serialized.text, reps, target_lang)
            if inline.has_tags(run.serialized.text):
                tokens = inline.deserialize(new_text, run.serialized.elements)
            else:
                tokens = [("text", new_text)]
            if run.lead:
                tokens.insert(0, ("text", " "))
            if run.trail:
                tokens.append(("text", " "))
            new_runs[run.span] = tokens
        if new_runs:
            plans.append((el, runs[0].tokens, new_runs))
    attr_plans: list[tuple[Any, str, str]] = []
    for el, attr, value in _attr_targets(page.root):
        reps = by_attr.get((tree.getpath(el), attr))
        if reps:
            attr_plans.append((el, attr, apply_block(collapse_ws(value), reps, target_lang)))
    for el, attr, value in attr_plans:
        el.set(attr, value)
    for el, tokens, new_runs in plans:
        inline.replace_runs(el, tokens, new_runs)
    root = page.root
    if root.get("lang") and root.get("lang").split("-")[0].lower() == str(profile.get("source_lang") or "ja"):
        root.set("lang", target_lang)
    doctype = tree.docinfo.doctype
    body = html.tostring(root, encoding="unicode", method="html")
    text = (doctype + "\n" if doctype else "") + body + "\n"
    if page.xml:
        text = f'<?xml version="1.0" encoding="{page.encoding}"?>\n' + text
    return encode_like(data, text, page.encoding)
