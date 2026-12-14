"""Learning miners: repeated corrections and slot-only patterns.

* ``mine_substitutions``: the same word-level replacement made by humans in several
  segments ("Fire Sword" → "Flame Sword" 6×) becomes a substitution proposal, or a
  forbidden-form proposal when the replacement is a glossary term.
* ``mine_patterns``: approved pairs that differ only in glossary terms and numbers become
  a pattern-rule proposal with its supporting examples.

Both are pure and deterministic: inputs are sorted, ties end in stable keys.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from ..pipeline.pattern import RuleSpec, apply_rules
from ..termbase.matcher import TermMatcher

MAX_SPAN_CHARS: Final = 60
MAX_SPAN_WORDS: Final = 6
_NUMBER: Final = re.compile(r"\d+(?:[.,]\d+)*")
_NUMBER_GROUP: Final = r"(?P<{name}>\d+(?:[.,]\d+)*)"


@dataclass(frozen=True, slots=True)
class EditRecord:
    edit_id: int
    segment_id: int
    before_origin: str
    diff: Sequence[Sequence[str]]  # [op, before, after]


@dataclass
class Substitution:
    find: str
    replace: str
    segments: list[int] = field(default_factory=list)
    origins: dict[str, int] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self.segments)

    def to_dict(self) -> dict[str, Any]:
        return {
            "find": self.find,
            "replace": self.replace,
            "count": self.count,
            "segments": self.segments[:20],
            "origins": dict(sorted(self.origins.items())),
        }


def _clean(span: str) -> str:
    return re.sub(r"\s+", " ", span).strip(" \t\n.,!?;:")


def mine_substitutions(edits: Sequence[EditRecord], *, min_count: int = 2) -> list[Substitution]:
    """Replacements seen in at least ``min_count`` different segments."""
    found: dict[tuple[str, str], Substitution] = {}
    for edit in sorted(edits, key=lambda e: e.edit_id):
        for op in edit.diff:
            if len(op) < 3 or op[0] != "replace":
                continue
            before, after = _clean(op[1]), _clean(op[2])
            if not before or not after or before == after:
                continue
            if len(before) > MAX_SPAN_CHARS or len(after) > MAX_SPAN_CHARS:
                continue
            if len(before.split()) > MAX_SPAN_WORDS or len(after.split()) > MAX_SPAN_WORDS:
                continue
            if _NUMBER.fullmatch(before) and _NUMBER.fullmatch(after):
                continue  # different numbers are content, not style
            sub = found.setdefault((before, after), Substitution(before, after))
            if edit.segment_id not in sub.segments:
                sub.segments.append(edit.segment_id)
            sub.origins[edit.before_origin] = sub.origins.get(edit.before_origin, 0) + 1
    result = [s for s in found.values() if s.count >= min_count]
    result.sort(key=lambda s: (-s.count, s.find, s.replace))
    return result


@dataclass(frozen=True, slots=True)
class ApprovedPair:
    segment_id: int
    source: str
    target: str


@dataclass
class PatternCandidate:
    source_regex: str
    target_template: str
    slots: dict[str, str]
    examples: list[dict[str, Any]] = field(default_factory=list)

    @property
    def support(self) -> int:
        return len(self.examples)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_regex": self.source_regex,
            "target_template": self.target_template,
            "slots": self.slots,
            "support": self.support,
            "examples": self.examples[:10],
        }


_Skeleton = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[int, ...]]


def _skeleton(pair: ApprovedPair, matcher: TermMatcher | None, src: str, tgt: str) -> _Skeleton | None:
    """Source and target split around slots: glossary terms and numbers found on both
    sides. Each slot is located in the target on its own, so word order may differ
    (炎の剣を3個 → "Obtained 3 Flame Swords"). Returns (source parts, target parts,
    slot kinds in source order, slot indices in target order) or None."""
    found: list[tuple[int, int, str, str]] = []  # (start, end, kind, target text)
    if matcher is not None:
        for hit in matcher.find(pair.source, src):  # type: ignore[arg-type]
            concept = matcher.concepts[hit.concept_id]
            text = concept.target_text(tgt)  # type: ignore[arg-type]
            if text and not concept.dnt:
                found.append((hit.start, hit.end, f"term:{concept.category}", text))
    for m in _NUMBER.finditer(pair.source):
        value = unicodedata.normalize("NFKC", m.group(0)).replace(",", "")
        found.append((m.start(), m.end(), "number", value))
    found.sort(key=lambda x: (x[0], -x[1], x[2], x[3]))
    slots: list[tuple[int, int, str, str]] = []
    for item in found:  # leftmost-longest, no overlaps
        if not slots or item[0] >= slots[-1][1]:
            slots.append(item)
    if not slots:
        return None
    used: list[tuple[int, int, int]] = []  # (target start, target end, slot index)
    for i, (_, _, kind, text) in enumerate(slots):
        flags = 0 if kind == "number" else re.IGNORECASE
        needle = re.compile(
            (r"(?<!\d)" + re.escape(text) + r"(?!\d)") if kind == "number" else re.escape(text), flags
        )
        for m in needle.finditer(pair.target):
            if not any(m.start() < e and m.end() > s for s, e, _ in used):
                used.append((m.start(), m.end(), i))
                break
        else:
            return None
    used.sort()
    src_parts: list[str] = []
    pos = 0
    for start, end, _, _ in slots:
        src_parts.append(pair.source[pos:start])
        pos = end
    src_parts.append(pair.source[pos:])
    tgt_parts: list[str] = []
    pos = 0
    for start, end, _ in used:  # a plural "s" after a term stays in the template
        tgt_parts.append(pair.target[pos:start])
        pos = end
    tgt_parts.append(pair.target[pos:])
    return (
        tuple(src_parts),
        tuple(tgt_parts),
        tuple(k for _, _, k, _ in slots),
        tuple(i for _, _, i in used),
    )


def mine_patterns(
    pairs: Sequence[ApprovedPair],
    matcher: TermMatcher | None,
    source_lang: str,
    target_lang: str,
    *,
    min_support: int = 3,
    existing: Sequence[RuleSpec] = (),
) -> list[PatternCandidate]:
    """Rules for skeletons shared by at least ``min_support`` approved pairs whose slot
    values differ, unless an existing rule already covers every example."""
    groups: dict[_Skeleton, list[ApprovedPair]] = defaultdict(list)
    for pair in sorted(pairs, key=lambda p: p.segment_id):
        sk = _skeleton(pair, matcher, source_lang, target_lang)
        if sk is None:
            continue
        if not any(part.strip() for part in sk[0]):
            continue  # the whole segment is one slot: a glossary entry, not a pattern
        groups[sk].append(pair)
    out: list[PatternCandidate] = []
    direction = f"{source_lang}>{target_lang}"
    for (src_parts, tgt_parts, kinds, order), members in sorted(groups.items()):
        if len(members) < min_support or len({m.source for m in members}) < min_support:
            continue
        names: list[str] = []
        slots: dict[str, str] = {}
        counters: dict[str, int] = defaultdict(int)
        for kind in kinds:
            base = "n" if kind == "number" else "term"
            counters[base] += 1
            name = f"{base}{counters[base]}"
            names.append(name)
            if kind == "number":
                slots[name] = "number"
            else:
                category = kind.split(":", 1)[1]
                slots[name] = f"termbase(category={category})" if category != "general" else "termbase"
        groups_re = [
            _NUMBER_GROUP.format(name=names[i]) if kinds[i] == "number" else f"(?P<{names[i]}>.+?)"
            for i in range(len(names))
        ]
        regex = (
            "^"
            + "".join(
                re.escape(part) + (groups_re[i] if i < len(names) else "") for i, part in enumerate(src_parts)
            )
            + "$"
        )
        template = "".join(
            part + (f"{{{names[order[i]]}}}" if i < len(order) else "") for i, part in enumerate(tgt_parts)
        )
        if existing and all(
            apply_rules(list(existing), m.source, matcher, source_lang, target_lang) is not None
            for m in members
        ):
            continue
        spec = RuleSpec(0, "mined", direction, regex, template, slots)
        reproduced = [
            m
            for m in members
            if (hit := apply_rules([spec], m.source, matcher, source_lang, target_lang)) is not None
            and hit.target == m.target
        ]
        if len(reproduced) >= min_support:
            out.append(
                PatternCandidate(
                    regex,
                    template,
                    slots,
                    [
                        {"segment_id": m.segment_id, "source": m.source, "target": m.target}
                        for m in reproduced
                    ],
                )
            )
    out.sort(key=lambda c: (-c.support, c.source_regex))
    return out


__all__ = [
    "ApprovedPair",
    "EditRecord",
    "PatternCandidate",
    "Substitution",
    "mine_patterns",
    "mine_substitutions",
]
