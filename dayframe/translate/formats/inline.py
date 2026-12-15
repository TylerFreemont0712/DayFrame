"""Inline markup inside a run of XML or HTML text, as numbered tags.

A *run* is the text of an element plus its inline children (``<b>``, ``<a>``, ``<span>``,
``<br>``…), stopping at block children. It becomes one string where inline elements are
``<g1>…</g1>`` (content translated) or ``<x2/>`` (kept whole: images, line breaks, code,
``translate="no"``). The editor protects these tags as placeholders, and QA checks they all
come back. On export the translation is parsed and the *original* element objects are put
back in the order the translator chose, attributes untouched.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from ..formats.prose import collapse_ws

Token = tuple[Literal["text", "elem"], Any]
Predicate = Callable[[Any], bool]
TAG_RE: Final = re.compile(r"<(/?)g(\d+)>|<x(\d+)/>")


def has_tags(text: str) -> bool:
    return TAG_RE.search(text) is not None


def content_tokens(el: Any) -> list[Token]:
    """``el``'s content as text and element tokens (text, child, tail, child, tail…)."""
    tokens: list[Token] = []
    if el.text:
        tokens.append(("text", el.text))
    for child in el:
        tokens.append(("elem", child))
        if child.tail:
            tokens.append(("text", child.tail))
    return tokens


def runs_of(tokens: Sequence[Token], is_block: Predicate) -> list[tuple[int, int]]:
    """Index ranges ``[i, j)`` of tokens between block children."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for i, (kind, value) in enumerate(tokens):
        if kind == "elem" and is_block(value):
            if start is not None:
                runs.append((start, i))
                start = None
        elif start is None:
            start = i
    if start is not None:
        runs.append((start, len(tokens)))
    return runs


@dataclass
class Serialized:
    text: str
    elements: list[Any]


def serialize(
    tokens: Sequence[Token],
    *,
    is_protected: Predicate,
    collapse: bool,
    text_of: Callable[[Any], str] | None = None,
) -> Serialized:
    """The run as tagged text, and its inline elements by tag number (1-based)."""
    elements: list[Any] = []

    def walk(toks: Sequence[Token]) -> str:
        parts: list[str] = []
        for kind, value in toks:
            if kind == "text":
                parts.append(str(value))
                continue
            elements.append(value)
            n = len(elements)
            if is_protected(value):
                parts.append(f"<x{n}/>")
            else:
                parts.append(f"<g{n}>{walk(content_tokens(value))}</g{n}>")
        return "".join(parts)

    text = walk(tokens)
    if text_of is not None:
        text = text_of(text)
    return Serialized(collapse_ws(text) if collapse else text, elements)


def plain_text(tagged: str) -> str:
    return TAG_RE.sub("", tagged)


#: A parsed translation: ``("text", str)``, ``("x", n)`` or ``("g", n, children)``.
Node = tuple[Any, ...]


def parse_tree(text: str, count: int) -> list[Node]:
    """``text`` as a tree of text and tags numbered ``1..count``, repaired: unknown or
    repeated numbers are dropped, a stray ``</gN>`` is ignored and an unclosed ``<gN>``
    closes at the end."""
    root: list[Node] = []
    stack: list[tuple[int, list[Node]]] = []
    used: set[int] = set()

    def current() -> list[Node]:
        return stack[-1][1] if stack else root

    def known(n: int) -> bool:
        return 1 <= n <= count and n not in used

    def close_top() -> int:
        n, children = stack.pop()
        current().append(("g", n, children))
        return n

    pos = 0
    for m in TAG_RE.finditer(text):
        if m.start() > pos:
            current().append(("text", text[pos : m.start()]))
        pos = m.end()
        closing, g_num, x_num = m.group(1), m.group(2), m.group(3)
        if x_num is not None:
            n = int(x_num)
            if known(n):
                used.add(n)
                current().append(("x", n))
        elif not closing:
            n = int(g_num)
            if known(n):
                used.add(n)
                stack.append((n, []))
        elif any(entry[0] == int(g_num) for entry in stack):
            while stack and close_top() != int(g_num):
                pass
    if pos < len(text):
        current().append(("text", text[pos:]))
    while stack:
        close_top()
    return root


def tree_text(nodes: Sequence[Node]) -> str:
    """The plain text of a parsed tree (tags dropped)."""
    out: list[str] = []
    for node in nodes:
        if node[0] == "text":
            out.append(node[1])
        elif node[0] == "g":
            out.append(tree_text(node[2]))
    return "".join(out)


def deserialize(text: str, elements: Sequence[Any]) -> list[Token]:
    """Tokens for ``text``, reusing ``elements`` for its tags (see :func:`parse_tree`)."""

    def materialize(nodes: Sequence[Node]) -> list[Token]:
        out: list[Token] = []
        for node in nodes:
            if node[0] == "text":
                out.append(("text", node[1]))
                continue
            el = elements[node[1] - 1]
            if node[0] == "g":
                assign_content(el, materialize(node[2]))
            out.append(("elem", el))
        return out

    return materialize(parse_tree(text, len(elements)))


def assign_content(el: Any, tokens: Sequence[Token]) -> None:
    """Replace ``el``'s text and children with ``tokens`` (elements are moved in)."""
    for child in list(el):
        el.remove(child)
    el.text = None
    last: Any = None
    for kind, value in tokens:
        if kind == "text":
            if last is None:
                el.text = (el.text or "") + str(value)
            else:
                last.tail = (last.tail or "") + str(value)
        else:
            value.tail = None
            el.append(value)
            last = value


def replace_runs(el: Any, tokens: Sequence[Token], new_runs: dict[tuple[int, int], list[Token]]) -> None:
    """Rebuild ``el`` with some of its runs replaced (others kept as they are)."""
    out: list[Token] = []
    i = 0
    for (start, end), replacement in sorted(new_runs.items()):
        out.extend(tokens[i:start])
        out.extend(replacement)
        i = end
    out.extend(tokens[i:])
    assign_content(el, out)


__all__ = [
    "TAG_RE",
    "Node",
    "Serialized",
    "Token",
    "assign_content",
    "content_tokens",
    "deserialize",
    "has_tags",
    "parse_tree",
    "plain_text",
    "replace_runs",
    "runs_of",
    "serialize",
    "tree_text",
]
