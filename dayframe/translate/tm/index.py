"""An immutable in-memory TM view for one source language at one watermark.

Exact lookups go by match-form hash; fuzzy lookups use rapidfuzz on match forms, over only
the units whose length can reach the threshold. Ties are broken deterministically: same
context first, then your own units before reference-corpus units, then the project's own
units, then the newest unit id.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from rapidfuzz import fuzz, process

#: Units loaded from a reference corpus have origins ``corpus:<name>``.
REFERENCE_PREFIX: Final = "corpus:"


@dataclass(frozen=True, slots=True)
class TMEntry:
    id: int
    source: str
    target: str
    source_match: str
    source_hash: str
    context_key: str
    origin: str
    project_id: int | None
    segment_id: int | None

    @property
    def is_reference(self) -> bool:
        """A unit from a reference corpus rather than approved work."""
        return self.origin.startswith(REFERENCE_PREFIX)

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__slots__}


@dataclass(frozen=True, slots=True)
class TMMatch:
    entry: TMEntry
    similarity: float
    same_context: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "tm_unit_id": self.entry.id,
            "source": self.entry.source,
            "target": self.entry.target,
            "similarity": round(self.similarity, 2),
            "same_context": self.same_context,
            "context_key": self.entry.context_key,
            "origin": self.entry.origin,
            "reference": self.entry.is_reference,
        }


class TMIndex:
    def __init__(self, entries: Sequence[TMEntry], *, project_id: int | None = None) -> None:
        self.project_id = project_id
        self.entries = sorted(entries, key=lambda e: e.id)
        self._by_hash: dict[str, list[TMEntry]] = {}
        for e in self.entries:
            self._by_hash.setdefault(e.source_hash, []).append(e)
        # Fuzzy candidates by length: fuzz.ratio = 2·common / (len a + len b), so a unit
        # much shorter or longer than the query can never reach the threshold.
        order = sorted(
            range(len(self.entries)), key=lambda i: (len(self.entries[i].source_match), self.entries[i].id)
        )
        self._order = order
        self._lengths = [len(self.entries[i].source_match) for i in order]
        self._choices = [self.entries[i].source_match for i in order]

    def __len__(self) -> int:
        return len(self.entries)

    def _rank(self, e: TMEntry, context_key: str) -> tuple[int, int, int, int]:
        return (
            0 if e.context_key == context_key else 1,
            1 if e.is_reference else 0,
            0 if e.project_id == self.project_id else 1,
            -e.id,
        )

    def _band(self, length: int, threshold: float) -> tuple[int, int]:
        """The slice of length-sorted choices that can score ``threshold`` or more."""
        t = max(0.01, min(threshold, 100.0) / 100.0)
        shortest = math.floor(length * t / (2 - t))
        longest = math.ceil(length * (2 - t) / t)
        return (bisect.bisect_left(self._lengths, shortest), bisect.bisect_right(self._lengths, longest))

    def exact(
        self, source_hash: str, context_key: str, *, exclude_segment: int | None = None
    ) -> list[TMMatch]:
        found = [
            e
            for e in self._by_hash.get(source_hash, ())
            if exclude_segment is None or e.segment_id != exclude_segment
        ]
        found.sort(key=lambda e: self._rank(e, context_key))
        return [TMMatch(e, 100.0, e.context_key == context_key) for e in found]

    def fuzzy(
        self,
        source_match: str,
        context_key: str,
        *,
        threshold: float,
        limit: int = 5,
        exclude_segment: int | None = None,
    ) -> list[TMMatch]:
        if not self._choices or not source_match:
            return []
        lo, hi = self._band(len(source_match), threshold)
        if lo >= hi:
            return []
        raw = process.extract(
            source_match,
            self._choices[lo:hi],
            scorer=fuzz.ratio,
            score_cutoff=threshold,
            limit=max(limit * 4, 20),
        )
        matches: list[TMMatch] = []
        seen_targets: set[tuple[str, str]] = set()
        for _choice, sim, idx in raw:
            e = self.entries[self._order[lo + idx]]
            if exclude_segment is not None and e.segment_id == exclude_segment:
                continue
            matches.append(TMMatch(e, float(sim), e.context_key == context_key))
        matches.sort(key=lambda m: (-round(m.similarity, 6), *self._rank(m.entry, context_key)))
        unique: list[TMMatch] = []
        for m in matches:
            key = (m.entry.source, m.entry.target)
            if key in seen_targets:
                continue
            seen_targets.add(key)
            unique.append(m)
            if len(unique) >= limit:
                break
        return unique
