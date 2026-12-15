"""Fuzzy-match repair.

The TM source and the new source are tokenised into *units*: glossary terms (one unit
each), numbers, English words and single other characters. The two unit sequences are
diffed. The match is repaired only if **every** difference is a one-for-one swap of a term
for a term (both with known targets, the old one present in the TM target) or of a number
for a number. Anything else leaves the match as a plain fuzzy suggestion.
"""

from __future__ import annotations

import difflib
import itertools
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Final

from ..termbase.matcher import TermMatcher

_UNIT_RE: Final = re.compile(r"\d+(?:[.,]\d+)*|[A-Za-z]+(?:['’][A-Za-z]+)*|\s+|.", re.S)


@dataclass(frozen=True, slots=True)
class _Unit:
    kind: str  # t (term) | n (number) | w (word) | c (char)
    key: str
    start: int
    end: int
    concept_id: int | None = None


@dataclass(frozen=True, slots=True)
class RepairResult:
    ok: bool
    target: str | None
    reason: str
    changes: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "target": self.target, "reason": self.reason, "changes": list(self.changes)}


def _units(text: str, matcher: TermMatcher | None, lang: str) -> list[_Unit]:
    hits = matcher.find(text, lang) if matcher else []  # type: ignore[arg-type]
    units: list[_Unit] = []
    pos = 0
    for hit in [*hits, None]:
        stop = hit.start if hit is not None else len(text)
        for m in _UNIT_RE.finditer(text, pos, stop):
            tok = m.group()
            if tok[0].isdigit():
                value = unicodedata.normalize("NFKC", tok).replace(",", "")
                units.append(_Unit("n", value, m.start(), m.end()))
            elif tok[0].isalpha() and tok.isascii():
                units.append(_Unit("w", tok.casefold(), m.start(), m.end()))
            elif tok.isspace():
                units.append(_Unit("c", " ", m.start(), m.end()))
            else:
                folded = unicodedata.normalize("NFKC", tok)
                if folded.isdigit():
                    units.append(_Unit("n", folded, m.start(), m.end()))
                else:
                    units.append(_Unit("c", folded, m.start(), m.end()))
        if hit is not None:
            units.append(_Unit("t", f"t{hit.concept_id}", hit.start, hit.end, hit.concept_id))
            pos = hit.end
    return units


def _plural_suffix(matched: str, concept: Any, lang: str) -> str:
    """Keep an English plural: "Flame Swords" swapped for Ice Shield gives "Ice Shields"."""
    if lang != "en":
        return ""
    folded = matched.casefold()
    for form in concept.forms:
        if form.lang != "en":
            continue
        base = form.text.casefold()
        if folded.startswith(base) and folded[len(base) :] in ("s", "es"):
            return matched[len(base) :]
    return ""


def _occurrence(units: list[_Unit], index: int) -> int:
    """Which occurrence (0-based) of its key the unit at ``index`` is."""
    key = units[index].key
    return sum(1 for u in units[:index] if u.key == key)


def repair(
    new_source: str,
    tm_source: str,
    tm_target: str,
    matcher: TermMatcher | None,
    source_lang: str,
    target_lang: str,
) -> RepairResult:
    if new_source == tm_source:
        return RepairResult(True, tm_target, "identical")
    old_units = _units(tm_source, matcher, source_lang)
    new_units = _units(new_source, matcher, source_lang)
    tgt_terms = matcher.find(tm_target, target_lang) if matcher else []  # type: ignore[arg-type]
    sm = difflib.SequenceMatcher(None, [u.key for u in old_units], [u.key for u in new_units], autojunk=False)
    replacements: list[tuple[int, int, str]] = []
    changes: list[dict[str, Any]] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op != "replace" or i2 - i1 != 1 or j2 - j1 != 1:
            return RepairResult(False, None, f"{op} of {max(i2 - i1, j2 - j1)} unit(s) cannot be repaired")
        old, new = old_units[i1], new_units[j1]
        nth = _occurrence(old_units, i1)
        if old.kind == "t" and new.kind == "t":
            assert matcher is not None
            assert old.concept_id is not None
            assert new.concept_id is not None
            new_target = matcher.concepts[new.concept_id].target_text(target_lang)  # type: ignore[arg-type]
            if not new_target:
                return RepairResult(False, None, "the new term has no target form")
            spans = [h for h in tgt_terms if h.concept_id == old.concept_id]
            source_count = sum(1 for u in old_units if u.key == old.key)
            if len(spans) != source_count or nth >= len(spans):
                return RepairResult(False, None, "the old term is not aligned in the TM target")
            span = spans[nth]
            new_target += _plural_suffix(span.text, matcher.concepts[old.concept_id], target_lang)
            replacements.append((span.start, span.end, new_target))
            changes.append(
                {
                    "kind": "term",
                    "old": tm_source[old.start : old.end],
                    "new": new_source[new.start : new.end],
                    "target_old": span.text,
                    "target_new": new_target,
                }
            )
        elif old.kind == "n" and new.kind == "n":
            folded = unicodedata.normalize("NFKC", tm_target)
            positions = [
                m for m in re.finditer(r"\d+(?:[.,]\d+)*", folded) if m.group().replace(",", "") == old.key
            ]
            source_count = sum(1 for u in old_units if u.key == old.key)
            if len(positions) != source_count or nth >= len(positions):
                return RepairResult(False, None, "the old number is not aligned in the target")
            m = positions[nth]
            replacements.append((m.start(), m.end(), new.key))
            changes.append({"kind": "number", "old": old.key, "new": new.key})
        else:
            return RepairResult(False, None, "a non-term difference cannot be repaired")
    if not replacements:
        return RepairResult(False, None, "only normalization differences")
    replacements.sort()
    for (_, a_end, _), (b_start, _, _) in itertools.pairwise(replacements):
        if b_start < a_end:
            return RepairResult(False, None, "overlapping repairs")
    out = tm_target
    for start, end, text in reversed(replacements):
        out = out[:start] + text + out[end:]
    return RepairResult(True, out, "repaired", tuple(changes))
