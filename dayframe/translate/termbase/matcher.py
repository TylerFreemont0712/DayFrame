"""Deterministic glossary matching over frozen snapshot entries.

* exact forms: one Aho-Corasick automaton per language over match forms;
* lemma forms: token-lemma sequences (Sudachi mode A for Japanese, simplemma for English);
* regex forms: applied to the raw text.

Overlaps are resolved deterministically: longest span, then more specific scope, then
higher glossary priority, then higher concept priority, then lower concept id.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

import ahocorasick

from ..text import tokenize_en, tokenize_ja
from ..text.normalize import DEFAULT_OPTIONS, NormalizeOptions, match_form_with_offsets
from ..text.unicode_ranges import CharClass, classify_codepoint

Lang = Literal["ja", "en"]
Usage = Literal["preferred", "allowed", "forbidden"]
SOURCE_USAGES: tuple[Usage, ...] = ("preferred", "allowed")
ALL_USAGES: tuple[Usage, ...] = ("preferred", "allowed", "forbidden")


@dataclass(frozen=True, slots=True)
class FormEntry:
    id: int
    lang: Lang
    text: str
    usage: Usage
    match_mode: str = "exact"
    case_sensitive: bool = False
    reading: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FormEntry:
        return cls(
            id=int(d["id"]),
            lang=d["lang"],
            text=str(d["text"]),
            usage=d["usage"],
            match_mode=str(d.get("match_mode", "exact")),
            case_sensitive=bool(d.get("case_sensitive", False)),
            reading=d.get("reading"),
        )


@dataclass(frozen=True, slots=True)
class ConceptEntry:
    concept_id: int
    glossary_id: int
    scope_level: int
    glossary_priority: int
    category: str
    dnt: bool
    priority: int
    forms: tuple[FormEntry, ...]
    notes: str | None = None
    max_length: int | None = None
    length_unit: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ConceptEntry:
        return cls(
            concept_id=int(d["concept_id"]),
            glossary_id=int(d["glossary_id"]),
            scope_level=int(d["scope_level"]),
            glossary_priority=int(d.get("glossary_priority", 0)),
            category=str(d.get("category", "general")),
            dnt=bool(d.get("dnt", False)),
            priority=int(d.get("priority", 0)),
            forms=tuple(FormEntry.from_dict(f) for f in d["forms"]),
            notes=d.get("notes"),
            max_length=d.get("max_length"),
            length_unit=d.get("length_unit"),
        )

    def forms_for(self, lang: Lang, usages: Iterable[str] = SOURCE_USAGES) -> list[FormEntry]:
        wanted = set(usages)
        return [f for f in self.forms if f.lang == lang and f.usage in wanted]

    def preferred(self, lang: Lang) -> FormEntry | None:
        for usage in ("preferred", "allowed"):
            for f in self.forms:
                if f.lang == lang and f.usage == usage:
                    return f
        return None

    def target_text(self, target_lang: Lang) -> str | None:
        """What the target should contain for this concept (DNT keeps the source)."""
        if self.dnt:
            other: Lang = "ja" if target_lang == "en" else "en"
            pref = self.preferred(target_lang) or self.preferred(other)
        else:
            pref = self.preferred(target_lang)
        return pref.text if pref else None


@dataclass(frozen=True, slots=True)
class TermHit:
    concept_id: int
    form_id: int
    lang: Lang
    start: int
    end: int
    text: str
    usage: Usage
    category: str
    dnt: bool
    mode: str
    partial_word: bool = False
    alternatives: tuple[int, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["alternatives"] = list(self.alternatives)
        return d


@dataclass(frozen=True, slots=True)
class _Candidate:
    start: int
    end: int
    concept: ConceptEntry
    form: FormEntry
    mode: str
    partial: bool

    def sort_key(self) -> tuple[int, ...]:
        return (
            -(self.end - self.start),
            -self.concept.scope_level,
            -self.concept.glossary_priority,
            -self.concept.priority,
            self.concept.concept_id,
            self.form.id,
            self.start,
        )


def _is_katakana(ch: str) -> bool:
    cls = classify_codepoint(ord(ch))
    return cls in (CharClass.KATAKANA, CharClass.KATAKANA_HALF) and ch not in "・"


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


class TermMatcher:
    """Immutable matcher for one snapshot + normalization options."""

    def __init__(
        self,
        concepts: Sequence[ConceptEntry],
        opts: NormalizeOptions = DEFAULT_OPTIONS,
        *,
        use_tokenizer: bool = True,
    ) -> None:
        self.opts = opts
        self.use_tokenizer = use_tokenizer
        self.concepts: dict[int, ConceptEntry] = {c.concept_id: c for c in concepts}
        self._automata: dict[str, Any] = {}
        self._exact_keys: dict[tuple[str, str], list[tuple[ConceptEntry, FormEntry]]] = {}
        self._lemma_forms: dict[str, list[tuple[tuple[str, ...], ConceptEntry, FormEntry]]] = {
            "ja": [],
            "en": [],
        }
        self._regex_forms: dict[str, list[tuple[re.Pattern[str], ConceptEntry, FormEntry]]] = {
            "ja": [],
            "en": [],
        }
        self._build()

    # ------------------------------------------------------------------ building
    def match_key(self, text: str, lang: Lang) -> str:
        return match_form_with_offsets(text, lang, self.opts)[0]

    def _build(self) -> None:
        per_lang: dict[str, dict[str, list[tuple[ConceptEntry, FormEntry]]]] = {"ja": {}, "en": {}}
        for concept in sorted(self.concepts.values(), key=lambda c: c.concept_id):
            for form in sorted(concept.forms, key=lambda f: f.id):
                if form.match_mode == "regex":
                    flags = 0 if form.case_sensitive else re.IGNORECASE
                    try:
                        pattern = re.compile(form.text, flags)
                    except re.error:
                        continue
                    self._regex_forms[form.lang].append((pattern, concept, form))
                    continue
                key = self.match_key(form.text, form.lang)
                if not key:
                    continue
                per_lang[form.lang].setdefault(key, []).append((concept, form))
                self._exact_keys.setdefault((form.lang, key), []).append((concept, form))
                if form.match_mode == "lemma":
                    lemmas = self._lemmas(form.text, form.lang)
                    if lemmas:
                        self._lemma_forms[form.lang].append((lemmas, concept, form))
        for lang, keys in per_lang.items():
            if not keys:
                continue
            automaton = ahocorasick.Automaton()
            for key in sorted(keys):
                automaton.add_word(key, (key, tuple(keys[key])))
            automaton.make_automaton()
            self._automata[lang] = automaton

    def _lemmas(self, text: str, lang: Lang) -> tuple[str, ...]:
        if lang == "en":
            return tuple(t.lemma for t in tokenize_en.tokenize(text))
        if not self.use_tokenizer:
            return ()
        return tuple(t.lemma for t in tokenize_ja.tokenize(text, "A") if not t.is_symbol)

    # ------------------------------------------------------------------ matching
    def find(
        self,
        text: str,
        lang: Lang,
        *,
        usages: Iterable[str] = SOURCE_USAGES,
    ) -> list[TermHit]:
        if not text:
            return []
        wanted = frozenset(usages)
        candidates: list[_Candidate] = []
        candidates.extend(self._exact(text, lang, wanted))
        candidates.extend(self._lemma(text, lang, wanted))
        candidates.extend(self._regex(text, lang, wanted))
        return self._resolve(text, lang, candidates)

    def _exact(self, text: str, lang: Lang, wanted: frozenset[str]) -> list[_Candidate]:
        automaton = self._automata.get(lang)
        if automaton is None:
            return []
        norm, offs = match_form_with_offsets(text, lang, self.opts)
        if not norm:
            return []
        boundaries: frozenset[int] | None = None
        boundaries_done = False
        out: list[_Candidate] = []
        for end_idx, (key, entries) in automaton.iter(norm):
            start = end_idx - len(key) + 1
            end = end_idx + 1
            if lang == "en":
                extended = self._en_boundary_end(norm, key, start, end)
                if extended is None:
                    continue
                end = extended
            if lang == "ja" and not self._ja_katakana_ok(norm, key, start, end):
                continue
            raw_start, raw_end = offs[start][0], offs[end - 1][1]
            for concept, form in entries:
                if form.usage not in wanted:
                    continue
                if form.case_sensitive and _nfkc(text[raw_start:raw_end]) != _nfkc(form.text):
                    continue
                if not boundaries_done:  # tokenize only when something matched
                    boundaries = self._boundaries(text, lang)
                    boundaries_done = True
                partial = boundaries is not None and (
                    raw_start not in boundaries or raw_end not in boundaries
                )
                out.append(_Candidate(raw_start, raw_end, concept, form, "exact", partial))
        return out

    @staticmethod
    def _en_boundary_end(norm: str, key: str, start: int, end: int) -> int | None:
        """Where an English match ends if it sits on word boundaries, else None.

        A plural suffix (``s`` / ``es``) is accepted, so "Potion" also finds "Potions".
        """
        word = tokenize_en.is_word_char
        if word(key[0]) and start > 0 and word(norm[start - 1]):
            return None
        if not (word(key[-1]) and end < len(norm) and word(norm[end])):
            return end
        if len(key) >= 3 and key[-1].isalpha():
            for suffix in ("es", "s"):
                stop = end + len(suffix)
                if norm.startswith(suffix, end) and (stop == len(norm) or not word(norm[stop])):
                    return stop
        return None

    @staticmethod
    def _ja_katakana_ok(norm: str, key: str, start: int, end: int) -> bool:
        """ソード must not match inside ソードマン: katakana runs are words."""
        if _is_katakana(key[0]) and start > 0 and _is_katakana(norm[start - 1]):
            return False
        return not (_is_katakana(key[-1]) and end < len(norm) and _is_katakana(norm[end]))

    def _boundaries(self, text: str, lang: Lang) -> frozenset[int] | None:
        if lang != "ja" or not self.use_tokenizer:
            return None
        return tokenize_ja.boundaries(text, "C") | tokenize_ja.boundaries(text, "A")

    def _lemma(self, text: str, lang: Lang, wanted: frozenset[str]) -> list[_Candidate]:
        forms = [x for x in self._lemma_forms[lang] if x[2].usage in wanted]
        if not forms:
            return []
        spans: list[tuple[str, int, int]]
        if lang == "en":
            spans = [(t.lemma, t.start, t.end) for t in tokenize_en.tokenize(text)]
        elif self.use_tokenizer:
            spans = [(t.lemma, t.start, t.end) for t in tokenize_ja.tokenize(text, "A") if not t.is_symbol]
        else:
            return []
        lemmas = [s[0] for s in spans]
        out: list[_Candidate] = []
        for target, concept, form in forms:
            n = len(target)
            for i in range(len(lemmas) - n + 1):
                if tuple(lemmas[i : i + n]) == target:
                    out.append(_Candidate(spans[i][1], spans[i + n - 1][2], concept, form, "lemma", False))
        return out

    def _regex(self, text: str, lang: Lang, wanted: frozenset[str]) -> list[_Candidate]:
        out: list[_Candidate] = []
        for pattern, concept, form in self._regex_forms[lang]:
            if form.usage not in wanted:
                continue
            for m in pattern.finditer(text):
                if m.end() > m.start():
                    out.append(_Candidate(m.start(), m.end(), concept, form, "regex", False))
        return out

    @staticmethod
    def _resolve(text: str, lang: Lang, candidates: list[_Candidate]) -> list[TermHit]:
        chosen: list[_Candidate] = []
        alternatives: dict[int, set[int]] = {}
        for cand in sorted(candidates, key=_Candidate.sort_key):
            clash = False
            for idx, kept in enumerate(chosen):
                if cand.start < kept.end and kept.start < cand.end:
                    clash = True
                    if (cand.start, cand.end) == (kept.start, kept.end) and (
                        cand.concept.concept_id != kept.concept.concept_id
                    ):
                        alternatives.setdefault(idx, set()).add(cand.concept.concept_id)
                    break
            if not clash:
                chosen.append(cand)
        hits = [
            TermHit(
                concept_id=c.concept.concept_id,
                form_id=c.form.id,
                lang=lang,
                start=c.start,
                end=c.end,
                text=text[c.start : c.end],
                usage=c.form.usage,
                category=c.concept.category,
                dnt=c.concept.dnt,
                mode=c.mode,
                partial_word=c.partial,
                alternatives=tuple(sorted(alternatives.get(i, set()))),
            )
            for i, c in enumerate(chosen)
        ]
        hits.sort(key=lambda h: (h.start, h.end, h.concept_id))
        return hits

    # ------------------------------------------------------------------ helpers
    def full_match(self, text: str, lang: Lang) -> ConceptEntry | None:
        """The concept whose source form *is* the whole text (UI labels, item names)."""
        key = self.match_key(text, lang)
        entries = [(c, f) for c, f in self._exact_keys.get((lang, key), []) if f.usage != "forbidden"]
        if not entries:
            return None
        entries.sort(
            key=lambda cf: (-cf[0].scope_level, -cf[0].glossary_priority, -cf[0].priority, cf[0].concept_id)
        )
        return entries[0][0]

    def concepts_by_text(self, text: str, lang: Lang) -> list[ConceptEntry]:
        key = self.match_key(text, lang)
        seen: dict[int, ConceptEntry] = {}
        for concept, form in self._exact_keys.get((lang, key), []):
            if form.usage != "forbidden":
                seen.setdefault(concept.concept_id, concept)
        return sorted(
            seen.values(), key=lambda c: (-c.scope_level, -c.glossary_priority, -c.priority, c.concept_id)
        )
