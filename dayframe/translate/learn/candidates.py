"""Term-candidate extraction: deterministic feeders → scored candidates with
KWIC lines and, when approved pairs allow, a proposed target (Dice co-occurrence).

Nothing here touches the database; the learning service feeds it segment texts.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from ..text.normalize import NormalizeOptions, match_form
from ..text.unicode_ranges import CharClass, classify

_JA_BRACKETS: Final = re.compile(
    r"【([^【】\n]{1,30})】|『([^『』\n]{1,30})』"
    r"|《([^《》\n]{1,30})》|〈([^〈〉\n]{1,30})〉"
)
_JA_QUOTE: Final = re.compile(r"「([^「」\n]{1,14})」")
_EN_QUOTED: Final = re.compile(
    r"[\"“]((?:[A-Z][\w'’\-]*)"
    r"(?:\s+(?:of|the|and|to|in|on|[A-Z][\w'’\-]*)){0,5})[\"”]"
)
_EN_TITLE: Final = re.compile(r"\b[A-Z][a-z'’\-]+(?:\s+(?:of|the|and)?\s*[A-Z][a-z'’\-]+)*")
_EN_CAPS: Final = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*\b")
_EN_WORD: Final = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_SENTENCE_PUNCT: Final = re.compile(r"[。！？!?、，,.]")

JA_STOP: Final = frozenset(
    {
        "こと",
        "もの",
        "ため",
        "よう",
        "ところ",
        "これ",
        "それ",
        "あれ",
        "どれ",
        "ここ",
        "そこ",
        "自分",
        "今日",
        "明日",
        "時間",
        "場合",
        "必要",
        "本当",
        "一緒",
        "大丈夫",
        "何",
        "誰",
        "今",
        "前",
        "後",
        "中",
        "上",
        "下",
        "方",
        "人",
        "事",
        "物",
        "様",
        "気",
        "ー",
        "・",
    }
)
EN_STOP: Final = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "at",
        "for",
        "with",
        "is",
        "are",
        "was",
        "were",
        "be",
        "it",
        "this",
        "that",
        "you",
        "i",
        "we",
        "he",
        "she",
        "they",
        "my",
        "your",
        "our",
        "his",
        "her",
        "their",
        "me",
        "him",
        "us",
        "them",
        "not",
        "no",
        "yes",
        "but",
        "so",
        "if",
        "then",
        "from",
        "by",
        "as",
        "do",
        "did",
        "have",
        "has",
        "had",
        "will",
        "can",
        "what",
        "who",
        "where",
        "when",
        "why",
        "how",
        "all",
        "just",
        "up",
        "out",
        "there",
        "here",
        "oh",
        "ok",
        "okay",
        "hey",
        "well",
        "now",
        "let",
        "let's",
        "get",
        "got",
        "go",
    }
)

FEATURE_WEIGHTS: Final = {
    "bracket": 1.0,
    "quote": 0.3,
    "proper_noun": 0.6,
    "noun": 0.2,
    "katakana": 0.4,
    "kanji": 0.2,
    "title_case": 0.5,
    "all_caps": 0.4,
    "ngram": 0.0,
}


@dataclass(frozen=True, slots=True)
class SegmentText:
    segment_id: int
    document_id: int
    key: str
    text: str
    target: str | None = None  # an approved target, if any (for proposed targets)
    #: ``(start, end)`` ranges of ``text`` already matched by glossary terms. A span lying
    #: wholly inside one is part of a known term (月影 inside 月影の鍵), not a new term.
    covered: tuple[tuple[int, int], ...] = ()


@dataclass
class Candidate:
    text: str
    match_form: str
    lang: str
    frequency: int = 0
    segments: list[int] = field(default_factory=list)
    documents: set[int] = field(default_factory=set)
    features: Counter[str] = field(default_factory=Counter)
    kwic: list[dict[str, Any]] = field(default_factory=list)
    score: float = 0.0
    cvalue: float = 0.0
    proposed_target: str | None = None
    target_evidence: dict[str, Any] = field(default_factory=dict)

    def feature_dict(self) -> dict[str, Any]:
        return {
            "features": dict(sorted(self.features.items())),
            "spread": len(self.documents),
            "segments": len(set(self.segments)),
            "cvalue": round(self.cvalue, 4),
        }


def _runs(text: str, classes: set[CharClass], min_len: int) -> Iterable[tuple[int, int]]:
    start = None
    for i, ch in enumerate([*text, "\0"]):
        if ch != "\0" and classify(ch) in classes:
            if start is None:
                start = i
            continue
        if start is not None:
            s, e = start, i
            while s < e and text[s] in "ー・":
                s += 1
            while e > s and text[e - 1] == "・":
                e -= 1
            if e - s >= min_len:
                yield s, e
            start = None


def _ja_spans(text: str, use_tokenizer: bool) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for m in _JA_BRACKETS.finditer(text):
        g = next(i for i in range(1, 5) if m.group(i) is not None)
        spans.append((m.start(g), m.end(g), "bracket"))
    for m in _JA_QUOTE.finditer(text):
        if not _SENTENCE_PUNCT.search(m.group(1)):
            spans.append((m.start(1), m.end(1), "quote"))
    tokens = []
    if use_tokenizer:
        try:
            from ..text.tokenize_ja import tokenize
        except ImportError:  # pragma: no cover - sudachi is a hard dependency
            use_tokenizer = False
        else:
            tokens = tokenize(text, "C")

    def word_like(s: int, e: int) -> bool:
        """A script run is a candidate only if it is a word, not a slice across words:
        「3個手に入れた」 has the kanji run 個手 (counter + start of a verb phrase)."""
        if not tokens:
            return not (s > 0 and text[s - 1].isdigit())  # 3個…: starts with a counter
        inside = [t for t in tokens if t.start >= s and t.end <= e]
        if not inside or inside[0].start != s or inside[-1].end != e:
            return False  # cuts through a token
        pos = [t.pos[0] if t.pos else "" for t in inside]
        return (
            pos[0] != "接尾辞" and pos[-1] != "接頭辞" and all(p in ("名詞", "接頭辞", "接尾辞") for p in pos)
        )

    for s, e in _runs(text, {CharClass.KATAKANA, CharClass.KATAKANA_HALF}, 2):
        if word_like(s, e):
            spans.append((s, e, "katakana"))
    for s, e in _runs(text, {CharClass.KANJI}, 2):
        if word_like(s, e):
            spans.append((s, e, "kanji"))
    for tok in tokens:
        if tok.pos and tok.pos[0] == "名詞" and len(tok.surface) >= 2:
            if len(tok.pos) > 1 and tok.pos[1] == "固有名詞":
                spans.append((tok.start, tok.end, "proper_noun"))
            elif len(tok.pos) > 1 and tok.pos[1] in ("普通名詞",):
                spans.append((tok.start, tok.end, "noun"))
    return spans


def _en_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for m in _EN_QUOTED.finditer(text):
        spans.append((m.start(1), m.end(1), "bracket"))
    sentence_starts = {0} | {m.end() for m in re.finditer(r"[.!?…]\s+|[\"“]\s*", text)}
    for m in _EN_TITLE.finditer(text):
        start, phrase = m.start(), m.group(0)
        words = phrase.split()
        if words[0].casefold() in EN_STOP:  # "The Flame Sword" → "Flame Sword"
            rest = phrase[len(words[0]) :].lstrip()
            start, phrase, words = m.end() - len(rest), rest, words[1:]
        if not words or (m.start() in sentence_starts and len(words) == 1):
            continue  # a lone capitalised word at a sentence start says nothing
        spans.append((start, start + len(phrase), "title_case"))
    for m in _EN_CAPS.finditer(text):
        spans.append((m.start(), m.end(), "all_caps"))
    tokens = list(_EN_WORD.finditer(text))
    for n in (2, 3):
        for i in range(len(tokens) - n + 1):
            group = tokens[i : i + n]
            first, last = group[0].group(0).casefold(), group[-1].group(0).casefold()
            if first in EN_STOP or last in EN_STOP:
                continue
            between = text[group[0].end() : group[-1].start()]
            if re.search(r"[^\sA-Za-z'’\-]", between):
                continue
            spans.append((group[0].start(), group[-1].end(), "ngram"))
    return spans


def _kwic(text: str, start: int, end: int, width: int = 18) -> dict[str, Any]:
    return {
        "left": text[max(0, start - width) : start],
        "term": text[start:end],
        "right": text[end : end + width],
    }


def extract_candidates(
    segments: Sequence[SegmentText],
    lang: str,
    *,
    known: set[str] | frozenset[str] = frozenset(),
    opts: NormalizeOptions | None = None,
    min_frequency: int = 2,
    use_tokenizer: bool = True,
    limit: int = 500,
    kwic_lines: int = 5,
) -> list[Candidate]:
    """Candidates sorted by score (desc), then match form. ``known`` holds the match forms
    of terms already in the termbase; they are skipped."""
    norm = opts or NormalizeOptions()
    found: dict[str, Candidate] = {}
    for seg in sorted(segments, key=lambda s: s.segment_id):
        spans = _ja_spans(seg.text, use_tokenizer) if lang == "ja" else _en_spans(seg.text)
        seen_here: set[tuple[int, int, str]] = set()
        for start, end, feature in sorted(spans):
            surface = seg.text[start:end].strip()
            if not surface or ((start, end, surface) in seen_here and feature in ("ngram",)):
                continue
            if any(cs <= start and end <= ce for cs, ce in seg.covered):
                continue
            mf = match_form(surface, lang, norm)  # type: ignore[arg-type]
            if not mf or mf in known or _stop(surface, mf, lang):
                continue
            cand = found.get(mf)
            if cand is None:
                cand = found[mf] = Candidate(surface, mf, lang)
            cand.features[feature] += 1
            if (start, end) not in {(s, e) for s, e, _ in seen_here}:
                cand.frequency += 1
                cand.segments.append(seg.segment_id)
                cand.documents.add(seg.document_id)
                if len(cand.kwic) < kwic_lines:
                    cand.kwic.append(
                        {"segment_id": seg.segment_id, "key": seg.key, **_kwic(seg.text, start, end)}
                    )
            seen_here.add((start, end, surface))
    candidates = [c for c in found.values() if c.frequency >= min_frequency or c.features.get("bracket")]
    _score(candidates)
    _propose_targets(candidates, segments, lang)
    candidates.sort(key=lambda c: (-c.score, c.match_form))
    return candidates[:limit]


def _stop(surface: str, mf: str, lang: str) -> bool:
    if lang == "ja":
        if surface in JA_STOP or mf in JA_STOP:
            return True
        if all(
            classify(ch) in (CharClass.DIGIT, CharClass.PUNCT, CharClass.CJK_PUNCT, CharClass.SPACE)
            for ch in surface
        ):
            return True
        return len(surface) < 2
    low = surface.casefold()
    return low in EN_STOP or len(low) < 3 or low.isdigit()


def _score(candidates: list[Candidate]) -> None:
    """C-value termhood (Frantzi et al.) adjusted by feeder strength and spread."""
    by_form = {c.match_form: c for c in candidates}
    containers: dict[str, list[Candidate]] = defaultdict(list)
    forms = sorted(by_form, key=len)
    for i, short in enumerate(forms):
        for long in forms[i + 1 :]:
            if len(long) > len(short) and short in long:
                containers[short].append(by_form[long])
    for c in candidates:
        length = len(c.match_form.split()) if c.lang == "en" else len(c.match_form)
        base = math.log2(length + 1)
        nested = containers.get(c.match_form, [])
        freq = float(c.frequency)
        if nested:
            freq -= sum(n.frequency for n in nested) / len(nested)
        c.cvalue = max(0.0, base * freq)
        boost = 1.0 + sum(FEATURE_WEIGHTS.get(k, 0.0) for k in c.features)
        spread = 1.0 + 0.1 * (len(c.documents) - 1)
        c.score = round(c.cvalue * boost * spread + (1.0 if c.features.get("bracket") else 0.0), 4)


def _target_units(text: str, lang: str) -> dict[str, str]:
    """Spans of a target that could translate a term, keyed by a folded form (EN word
    n-grams lemmatised, so "Flame Swords" counts as "Flame Sword"; JA script runs)."""
    units: dict[str, str] = {}
    if lang == "en":
        from ..text.tokenize_en import lemma

        words = _EN_WORD.findall(text)
        for n in (1, 2, 3, 4):
            for i in range(len(words) - n + 1):
                group = words[i : i + n]
                if group[0].casefold() in EN_STOP or group[-1].casefold() in EN_STOP:
                    continue
                key = " ".join(lemma(w.casefold()) for w in group)
                surface = " ".join(group)
                if key not in units or surface < units[key]:
                    units[key] = surface
    else:
        for s, e in _runs(text, {CharClass.KATAKANA, CharClass.KATAKANA_HALF}, 2):
            units.setdefault(text[s:e], text[s:e])
        for s, e in _runs(text, {CharClass.KANJI}, 1):
            units.setdefault(text[s:e], text[s:e])
    return units


def _propose_targets(candidates: list[Candidate], segments: Sequence[SegmentText], lang: str) -> None:
    """Dice co-occurrence between a candidate and target spans over approved pairs.
    Ties go to the longer span, then the alphabetically first."""
    tgt_lang = "en" if lang == "ja" else "ja"
    approved = [s for s in segments if s.target]
    if not approved:
        return
    unit_maps = {s.segment_id: _target_units(s.target or "", tgt_lang) for s in approved}
    unit_freq: Counter[str] = Counter()
    for units in unit_maps.values():
        unit_freq.update(units.keys())
    for c in candidates:
        with_term = [s for s in approved if c.text in s.text]
        if not with_term:
            continue
        both: Counter[str] = Counter()
        surfaces: dict[str, Counter[str]] = defaultdict(Counter)
        for s in with_term:
            for key, surface in unit_maps[s.segment_id].items():
                both[key] += 1
                surfaces[key][surface] += 1
        ranked = sorted(
            ((2 * n / (len(with_term) + unit_freq[key]), key) for key, n in both.items()),
            key=lambda x: (-round(x[0], 6), -len(x[1].split()) if tgt_lang == "en" else -len(x[1]), x[1]),
        )
        if ranked and ranked[0][0] >= 0.5:
            dice, key = ranked[0]
            surface = sorted(surfaces[key].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            c.proposed_target = surface
            c.target_evidence = {"dice": round(dice, 4), "pairs": len(with_term), "co_occurrences": both[key]}


__all__ = ["Candidate", "SegmentText", "extract_candidates"]
