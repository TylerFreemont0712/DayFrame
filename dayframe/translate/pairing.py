"""Pairing a source file with its existing translation.

Past work is the best teacher. A source file and the translated file made from it (by you,
a colleague or an agency) are imported as one document whose lines carry the translations,
so they reach the translation memory and every learner like any approved work.

Both files are read with the same reader, block by block (a paragraph, table cell, slide
shape paragraph, spreadsheet row…). A translated copy that kept the layout has the same
text boxes, so boxes pair by key and their paragraphs pair in order. A box whose paragraphs
were merged or split in translation becomes one TM unit. Inside a paragraph, sentences pair
one to one when both sides split into the same number; otherwise the whole paragraph becomes
one TM unit and its lines are left for the pipeline. A "translation" that is still in the
source language (an untranslated slide, a stray Japanese label) is not taken.

This module is pure: :func:`pair_blocks` works on what the readers extracted, and
the workbench's ``import_pair`` and ``pair_preview`` do the reading and writing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .formats.base import ExtractedSegment
from .formats.jsonfmt import _translatable
from .formats.prose import plain, sentence_spans

#: Origin of the workspace-wide copies of paired lines (visible to every project).
SHARED_ORIGIN = "example"


def block_ref(locator: Mapping[str, Any] | None) -> tuple[Any, ...]:
    """Where a block lives in its file: the locator without the sentence's span."""
    if not locator:
        return ()
    return tuple(sorted((k, _freeze(v)) for k, v in locator.items() if k not in ("start", "end")))


def _freeze(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    return value


@dataclass(frozen=True, slots=True)
class LinePair:
    key: str
    source: str
    target: str


@dataclass(frozen=True, slots=True)
class Pairing:
    """What :func:`pair_blocks` found."""

    lines: tuple[LinePair, ...]
    #: (source text, target text) of whole paragraphs or text boxes that could not be split
    #: into lines: sentence or paragraph counts differ.
    blocks: tuple[tuple[str, str], ...]
    source_blocks: int
    target_blocks: int
    unmatched_source: int
    unmatched_target: int
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines": [{"key": p.key, "source": p.source, "target": p.target} for p in self.lines],
            "blocks": [{"source": s, "target": t} for s, t in self.blocks],
            "source_blocks": self.source_blocks,
            "target_blocks": self.target_blocks,
            "unmatched_source": self.unmatched_source,
            "unmatched_target": self.unmatched_target,
            "warnings": list(self.warnings),
        }


#: A paragraph inside a container (a slide shape, a table cell, a text box): ``….p3``.
_PARAGRAPH = re.compile(r"^(?P<box>.+)\.p(?P<n>\d+)$")


def container(key: str) -> str:
    """The text box a block belongs to: its key without the paragraph number."""
    m = _PARAGRAPH.match(key)
    return m["box"] if m else key


#: Layout padding inside a line: a tab, or a run of spaces (a translator nudging text along).
_PADDING = re.compile(r"[ 　]*\t[ \t　]*| {2,}|　{2,}")


def _joined(texts: Sequence[str]) -> str:
    """Paragraphs as one TM text: one per line, layout padding reduced to a space."""
    out = []
    for text in texts:
        for line in text.splitlines():
            line = _PADDING.sub(" ", line).strip()
            if line:
                out.append(line)
    return "\n".join(out)


def pair_blocks(
    source_lines: Sequence[ExtractedSegment],
    source_blocks: Sequence[ExtractedSegment],
    target_blocks: Sequence[ExtractedSegment],
    *,
    target_lang: str,
) -> Pairing:
    """Pair the source's sentence segments with the translated file's blocks.

    ``source_lines`` is the source as imported (sentences); ``source_blocks`` and
    ``target_blocks`` are both files read one segment per block (``segmentation:
    paragraph``), the target in the target language.

    Blocks are compared text box by text box (a slide shape, a table cell; see
    :func:`container`). When both sides hold the same number of paragraphs they pair in
    order. When the translator merged or split paragraphs (two Japanese lines rendered as one
    English sentence, say), no paragraph is a translation of its namesake, so the whole box
    becomes one TM unit and its lines are left to translate: a wrong pair taught to the
    memory costs more than a missing one. Deterministic: output follows the source's order."""
    groups: dict[tuple[Any, ...], list[ExtractedSegment]] = {}
    for line in source_lines:
        groups.setdefault(block_ref(line.locator), []).append(line)
    source_boxes: dict[str, list[ExtractedSegment]] = {}
    for b in source_blocks:
        source_boxes.setdefault(container(b.key), []).append(b)
    target_boxes: dict[str, list[str]] = {}
    for b in target_blocks:
        text = b.source.strip()
        if text:
            target_boxes.setdefault(container(b.key), []).append(text)

    lines: list[LinePair] = []
    blocks: list[tuple[str, str]] = []
    with_lines = unmatched_source = merged = 0
    used: set[str] = set()
    for box, paragraphs in source_boxes.items():
        have = [b for b in paragraphs if groups.get(block_ref(b.locator))]
        with_lines += len(have)
        targets = target_boxes.get(box)
        if not targets:
            unmatched_source += len(have)
            continue
        used.add(box)
        if len(targets) != len(paragraphs):
            source_text = _joined([b.source for b in paragraphs])
            target_text = _joined(targets)
            if have and target_text != source_text:
                blocks.append((source_text, target_text))
                merged += 1
            continue
        for block, target in zip(paragraphs, targets, strict=True):
            group = groups.get(block_ref(block.locator))
            if not group or target == block.source.strip():
                continue  # nothing to translate, or kept as is (a code, a name)
            group = sorted(
                group, key=lambda x: (int(x.locator.get("start", 0) or 0) if x.locator else 0, x.key)
            )
            if len(group) == 1:
                lines.append(LinePair(group[0].key, group[0].source, target))
                continue
            sentences = [
                sp.text
                for sp in sentence_spans(target, target_lang, split=True)
                if _translatable(plain(sp.text), target_lang)
            ]
            if len(sentences) == len(group):
                lines.extend(LinePair(g.key, g.source, s) for g, s in zip(group, sentences, strict=True))
            else:
                blocks.append((block.source.strip(), target))
    unmatched_target = sum(len(v) for k, v in target_boxes.items() if k not in used)
    warnings: list[str] = []
    matched = with_lines - unmatched_source
    if with_lines and matched * 2 < with_lines:
        warnings.append(
            f"only {matched} of {with_lines} source blocks found a translation: the "
            "translated file may not keep the source's layout (check the pairs)"
        )
    if merged:
        warnings.append(
            f"{merged} text box(es) have their paragraphs merged or split in the "
            "translation; each is learned as one TM unit and its lines are left "
            "to translate"
        )
    split = len(blocks) - merged
    if split:
        warnings.append(
            f"{split} block(s) split into a different number of sentences in the "
            "translation; each is kept as one TM unit"
        )
    return Pairing(
        tuple(lines),
        tuple(blocks),
        len(source_blocks),
        len(target_blocks),
        unmatched_source,
        unmatched_target,
        tuple(warnings),
    )


__all__ = ["SHARED_ORIGIN", "LinePair", "Pairing", "block_ref", "container", "pair_blocks"]
