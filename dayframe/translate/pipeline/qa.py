"""QA checks. Pure functions: same inputs, same issues, in the same order."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from ..config import QAConfig
from ..termbase.matcher import TermMatcher
from ..text.encoding import unencodable_chars
from ..text.length import LengthUnit, check_length
from ..text.placeholders import PlaceholderProfile, extract, verify
from ..text.unicode_ranges import CharClass, classify_codepoint

QA_VERSION: Final = "1"
Severity = Literal["blocker", "error", "warning"]

STYLE_CHECKS: Final = frozenset(
    {
        "ja_punctuation",
        "double_space",
        "ellipsis",
        "whitespace",
        "halfwidth_katakana",
        "jp_space",
        "kinsoku",
        "substitution",
    }
)

_NUM_RE: Final = re.compile(r"\d+(?:[.,]\d+)*")
_EN_NUMBER_WORDS: Final = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "once": "1",
    "twice": "2",
    "single": "1",
    "double": "2",
    "triple": "3",
}
_JA_NUMERALS: Final = {
    "一": "1",
    "二": "2",
    "三": "3",
    "四": "4",
    "五": "5",
    "六": "6",
    "七": "7",
    "八": "8",
    "九": "9",
    "十": "10",
    "両": "2",
}
_JA_PUNCT: Final = re.compile(r"[。、「」『』！？（）：；～【】・]")
_LATIN_WORD: Final = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_JP_CHAR = r"[぀-ヿ一-鿿㐀-䶿々〆]"
_JP_SPACE: Final = re.compile(rf"{_JP_CHAR} +{_JP_CHAR}")
# Kinsoku shori: characters a line may not start with, and ones it may not end with (also used
# by the editor's preview to break lines the way a game or subtitle renderer does).
KINSOKU_START: Final = frozenset(
    "、。，．・：；？！゛゜ヽヾゝゞ々ー）］｝」』〕〉》】ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ!?),.]}"
)
KINSOKU_END: Final = frozenset("（［｛「『〔〈《【([{")


@dataclass(frozen=True, slots=True)
class QAIssue:
    check: str
    severity: Severity
    message: str
    start: int | None = None
    end: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "severity": self.severity,
            "message": self.message,
            "start": self.start,
            "end": self.end,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> QAIssue:
        return cls(
            d["check"], d["severity"], d["message"], d.get("start"), d.get("end"), dict(d.get("detail") or {})
        )


@dataclass(frozen=True, slots=True)
class QAInput:
    source: str
    target: str
    source_lang: str
    target_lang: str
    profiles: Sequence[PlaceholderProfile] = ()
    check_order: bool = False
    matcher: TermMatcher | None = None
    max_length: int | None = None
    length_unit: str | None = None
    ambiguous_width: int = 1
    qa: QAConfig = field(default_factory=QAConfig)
    output_encoding: str = "utf-8"
    consistency_targets: tuple[str, ...] = ()


_MASK: Final = ""  # private use: not a space, digit, letter or punctuation


def _masked(text: str, profiles: Sequence[PlaceholderProfile]) -> str:
    """The text with placeholders masked (same length, so offsets stay valid). The mask
    is a private-use character, so ``a {0} b`` is not a double space and a leading
    placeholder is not leading whitespace."""
    chars = list(text)
    for ph in extract(text, profiles):
        for i in range(ph.start, ph.end):
            chars[i] = _MASK
    return "".join(chars)


def _numbers(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text)
    return [m.group().replace(",", "") for m in _NUM_RE.finditer(folded)]


def _check_numbers(inp: QAInput, src_masked: str, tgt_masked: str) -> list[QAIssue]:
    src = Counter(_numbers(src_masked))
    tgt = Counter(_numbers(tgt_masked))
    missing = src - tgt
    extra = tgt - src
    tgt_words = {w.casefold() for w in _LATIN_WORD.findall(tgt_masked)}
    src_words = {w.casefold() for w in _LATIN_WORD.findall(src_masked)}
    if inp.target_lang == "en":
        for word, digit in _EN_NUMBER_WORDS.items():
            if word in tgt_words and missing[digit] > 0:
                missing[digit] -= 1
    if inp.source_lang == "en":
        for word, digit in _EN_NUMBER_WORDS.items():
            if word in src_words and extra[digit] > 0:
                extra[digit] -= 1
    ja_text = src_masked if inp.source_lang == "ja" else tgt_masked
    for kanji, digit in _JA_NUMERALS.items():
        if kanji in ja_text:
            if inp.source_lang == "ja" and extra[digit] > 0:
                extra[digit] -= 1
            if inp.target_lang == "ja" and missing[digit] > 0:
                missing[digit] -= 1
    missing = +missing
    extra = +extra
    if not missing and not extra:
        return []
    parts = []
    if missing:
        parts.append("missing " + ", ".join(sorted(missing.elements())))
    if extra:
        parts.append("extra " + ", ".join(sorted(extra.elements())))
    return [
        QAIssue(
            "numbers",
            "error",
            "Number mismatch: " + "; ".join(parts),
            detail={"missing": sorted(missing.elements()), "extra": sorted(extra.elements())},
        )
    ]


def _check_terms(inp: QAInput) -> list[QAIssue]:
    m = inp.matcher
    if m is None:
        return []
    issues: list[QAIssue] = []
    src_hits = m.find(inp.source, inp.source_lang)  # type: ignore[arg-type]
    tgt_hits = m.find(inp.target, inp.target_lang)  # type: ignore[arg-type]
    # A target span counts for every concept that has that form ("Potion" for both
    # ポーション and 回復薬), not just the one the matcher ranked first.
    found: Counter[int] = Counter()
    for h in tgt_hits:
        found.update((h.concept_id, *h.alternatives))
    needed: Counter[int] = Counter()
    for hit in src_hits:
        concept = m.concepts[hit.concept_id]
        if concept.dnt:
            if hit.text not in inp.target:  # verbatim, case included
                issues.append(
                    QAIssue(
                        "dnt_altered",
                        "error",
                        f"Do-not-translate term {hit.text!r} must stay as is",
                        hit.start,
                        hit.end,
                        {"concept_id": concept.concept_id},
                    )
                )
            continue
        if not concept.forms_for(inp.target_lang):  # type: ignore[arg-type]
            continue
        needed[hit.concept_id] += 1
        if needed[hit.concept_id] > found[hit.concept_id]:
            expected = concept.target_text(inp.target_lang)  # type: ignore[arg-type]
            issues.append(
                QAIssue(
                    "term_missing",
                    "error",
                    f"Term {hit.text!r} should be translated as {expected!r}",
                    hit.start,
                    hit.end,
                    {"concept_id": concept.concept_id, "expected": expected, "source": hit.text},
                )
            )
    for hit in m.find(
        inp.target,
        inp.target_lang,  # type: ignore[arg-type]
        usages=("forbidden",),
    ):
        concept = m.concepts[hit.concept_id]
        preferred = concept.target_text(inp.target_lang)  # type: ignore[arg-type]
        issues.append(
            QAIssue(
                "term_forbidden",
                "error",
                f"Forbidden form {hit.text!r}; use {preferred!r}",
                hit.start,
                hit.end,
                {"concept_id": concept.concept_id, "preferred": preferred},
            )
        )
    return issues


def _dnt_spans(inp: QAInput) -> list[tuple[int, int]]:
    """Spans of the target that are do-not-translate terms or Latin-script term forms."""
    m = inp.matcher
    if m is None:
        return []
    spans = []
    for hit in m.find(inp.target, inp.target_lang):  # type: ignore[arg-type]
        if m.concepts[hit.concept_id].dnt or (
            inp.target_lang == "ja" and _LATIN_WORD.fullmatch(hit.text.strip())
        ):
            spans.append((hit.start, hit.end))
    for hit in m.find(inp.source, inp.source_lang):  # type: ignore[arg-type]
        if m.concepts[hit.concept_id].dnt:
            start = inp.target.find(hit.text)
            if start >= 0:
                spans.append((start, start + len(hit.text)))
    return spans


def _check_leftover(inp: QAInput, tgt_masked: str) -> list[QAIssue]:
    spans = _dnt_spans(inp)

    def excluded(i: int) -> bool:
        return any(a <= i < b for a, b in spans)

    if inp.source_lang == "ja" and inp.target_lang == "en":
        bad = [
            i
            for i, ch in enumerate(tgt_masked)
            if classify_codepoint(ord(ch))
            in (CharClass.HIRAGANA, CharClass.KATAKANA, CharClass.KATAKANA_HALF, CharClass.KANJI)
            and not excluded(i)
        ]
        if bad:
            leftover = "".join(tgt_masked[i] for i in bad[:20])
            return [
                QAIssue(
                    "leftover_source",
                    "error",
                    f"Japanese left in the English target: {leftover}",
                    bad[0],
                    bad[-1] + 1,
                    {"chars": leftover},
                )
            ]
    if inp.source_lang == "en" and inp.target_lang == "ja":
        allow = {a.casefold() for a in inp.qa.acronym_allowlist}
        words = [
            m
            for m in _LATIN_WORD.finditer(tgt_masked)
            if len(m.group()) >= 2 and m.group().casefold() not in allow and not excluded(m.start())
        ]
        if words:
            text = ", ".join(w.group() for w in words[:10])
            return [
                QAIssue(
                    "leftover_source",
                    "error",
                    f"English words left in the Japanese target: {text}",
                    words[0].start(),
                    words[-1].end(),
                    {"words": text},
                )
            ]
    return []


def _check_style(inp: QAInput, tgt_masked: str) -> list[QAIssue]:
    issues: list[QAIssue] = []
    target = inp.target
    if inp.target_lang == "en":
        m = _JA_PUNCT.search(tgt_masked)
        if m:
            issues.append(
                QAIssue(
                    "ja_punctuation",
                    "warning",
                    f"Japanese punctuation {m.group()!r} in English text",
                    m.start(),
                    m.end(),
                )
            )
        m2 = re.search(r"\S  +\S", tgt_masked)
        if m2:
            issues.append(QAIssue("double_space", "warning", "Double space", m2.start() + 1, m2.end() - 1))
        if inp.qa.ellipsis == "…" and "..." in tgt_masked:
            issues.append(QAIssue("ellipsis", "warning", "Use … instead of ..."))
        elif inp.qa.ellipsis == "..." and "…" in tgt_masked:
            issues.append(QAIssue("ellipsis", "warning", "Use ... instead of …"))
    else:
        if inp.qa.check_halfwidth_katakana:
            for i, ch in enumerate(tgt_masked):
                if classify_codepoint(ord(ch)) == CharClass.KATAKANA_HALF:
                    issues.append(QAIssue("halfwidth_katakana", "warning", "Half-width katakana", i, i + 1))
                    break
        m3 = _JP_SPACE.search(tgt_masked)
        if m3:
            issues.append(
                QAIssue("jp_space", "warning", "Space between Japanese characters", m3.start(), m3.end())
            )
        if inp.qa.check_kinsoku and "\n" in target:
            lines = target.split("\n")
            pos = 0
            for idx, line in enumerate(lines):
                if idx > 0 and line[:1] in KINSOKU_START:
                    issues.append(
                        QAIssue("kinsoku", "warning", f"Line starts with {line[0]!r} (kinsoku)", pos, pos + 1)
                    )
                    break
                if idx < len(lines) - 1 and line[-1:] in KINSOKU_END:
                    issues.append(
                        QAIssue(
                            "kinsoku",
                            "warning",
                            f"Line ends with {line[-1]!r} (kinsoku)",
                            pos + len(line) - 1,
                            pos + len(line),
                        )
                    )
                    break
                pos += len(line) + 1
    for sub in inp.qa.substitutions:
        if sub.lang != inp.target_lang:
            continue
        flags = 0 if sub.case_sensitive else re.IGNORECASE
        pattern = re.escape(sub.find)
        if sub.lang == "en":
            pattern = rf"(?<![A-Za-z]){pattern}(?![A-Za-z])"
        m4 = re.search(pattern, tgt_masked, flags)
        if m4 and sub.replace not in target[m4.start() : m4.start() + len(sub.replace)]:
            issues.append(
                QAIssue(
                    "substitution",
                    "warning",
                    f"House style: use {sub.replace!r} instead of {sub.find!r}",
                    m4.start(),
                    m4.end(),
                    {"find": sub.find, "replace": sub.replace},
                )
            )
    src, tgt = inp.source, target
    if (src[:1].isspace() != tgt[:1].isspace()) or (src[-1:].isspace() != tgt[-1:].isspace()):
        issues.append(QAIssue("whitespace", "warning", "Leading/trailing whitespace differs from the source"))
    return issues


def run_qa(inp: QAInput) -> list[QAIssue]:
    target = inp.target
    if not target.strip():
        return [QAIssue("empty_target", "blocker", "The target is empty")]
    issues: list[QAIssue] = []
    for problem in verify(inp.source, target, inp.profiles, check_order=inp.check_order):
        what = problem.placeholder or problem.detail
        message = {
            "missing": f"Placeholder {what} is missing",
            "extra": f"Unexpected placeholder {what}",
            "order_changed": "Placeholders were reordered",
            "broken_nesting": f"Tag nesting broken: {what} ({problem.detail})",
        }.get(problem.kind, f"Placeholder problem: {problem.kind} {what}")
        if problem.count > 1:
            message += f" (×{problem.count})"
        issues.append(
            QAIssue(
                "placeholders",
                "blocker",
                message,
                detail={"kind": problem.kind, "placeholder": problem.placeholder, "count": problem.count},
            )
        )
    source_pua = {ch for ch in inp.source if 0xE000 <= ord(ch) <= 0xF8FF}
    leaked = [i for i, ch in enumerate(target) if 0xE000 <= ord(ch) <= 0xF8FF and ch not in source_pua]
    if leaked:
        issues.append(
            QAIssue("pua_leak", "blocker", "Private-use character in the target", leaked[0], leaked[0] + 1)
        )
    bad = unencodable_chars(target, inp.output_encoding)
    if bad:
        chars = "".join(ch for _, ch in bad[:10])
        issues.append(
            QAIssue(
                "encoding",
                "blocker",
                f"Not encodable in {inp.output_encoding}: {chars}",
                bad[0][0],
                bad[0][0] + 1,
            )
        )
    src_masked = _masked(inp.source, inp.profiles)
    tgt_masked = _masked(target, inp.profiles)
    issues.extend(_check_terms(inp))
    issues.extend(_check_numbers(inp, src_masked, tgt_masked))
    if inp.max_length is not None and inp.max_length > 0:
        unit = LengthUnit(inp.length_unit) if inp.length_unit else LengthUnit.CHARS
        result = check_length(
            target, inp.max_length, unit, ambiguous_width=inp.ambiguous_width, markup_profiles=inp.profiles
        )
        if not result.ok:
            severity: Severity = "error" if result.over_ratio > 0.2 else "warning"
            issues.append(
                QAIssue(
                    "length",
                    severity,
                    f"{result.value}/{result.limit} {unit.value} ({result.over_by} over)",
                    detail={
                        "value": result.value,
                        "limit": result.limit,
                        "unit": unit.value,
                        "over_ratio": round(result.over_ratio, 4),
                    },
                )
            )
    if inp.consistency_targets and target not in inp.consistency_targets:
        issues.append(
            QAIssue(
                "consistency",
                "warning",
                "The same source has a different approved translation",
                detail={"others": list(inp.consistency_targets[:5])},
            )
        )
    issues.extend(_check_leftover(inp, tgt_masked))
    issues.extend(_check_style(inp, tgt_masked))
    return issues


def has_blocker(issues: Sequence[QAIssue]) -> bool:
    return any(i.severity == "blocker" for i in issues)
