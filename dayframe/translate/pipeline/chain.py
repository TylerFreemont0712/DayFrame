"""The deterministic chain: first hit wins, in the configured order.

``translate`` is a pure function of (segment, environment). The environment pins the
glossary snapshot, the TM at a watermark, the rule set and the project config, so the same
job always produces the same result.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from ..config import ProjectConfig, sha256_text
from ..context.classify import context_key
from ..context.cues import ambiguity_cues
from ..pipeline.confidence import Confidence, score
from ..pipeline.pattern import RuleSpec, apply_rules
from ..pipeline.qa import QAInput, QAIssue, run_qa
from ..termbase.matcher import TermMatcher
from ..text.placeholders import PlaceholderProfile, extract
from ..text.unicode_ranges import contains_japanese
from ..tm.index import TMIndex, TMMatch
from ..tm.repair import repair

#: A first word written all in lower case ("unit price"), which a label starts with a capital.
_LOWER_FIRST_WORD: Final = re.compile(r"[a-z][a-z'\-]*(?=\W|$)")


def label_case(text: str) -> str:
    """A glossary term standing as a whole line (a heading, label or table cell) starts with
    a capital: "unit price" → "Unit price". Words with capitals inside ("iPhone") stay."""
    if _LOWER_FIRST_WORD.match(text):
        return text[0].upper() + text[1:]
    return text


def other_lang(lang: str) -> str:
    return "en" if lang == "ja" else "ja"


@dataclass(frozen=True, slots=True)
class ChainSegment:
    id: int
    key: str
    source: str
    source_lang: str
    source_match: str
    context_class: str | None = None
    speaker: str | None = None
    max_length: int | None = None
    length_unit: str | None = None

    @property
    def match_hash(self) -> str:
        return sha256_text(self.source_match)


@dataclass(frozen=True)
class ChainEnv:
    config: ProjectConfig
    matcher: TermMatcher | None
    tm: dict[str, TMIndex]
    rules: tuple[RuleSpec, ...] = ()
    profiles: tuple[PlaceholderProfile, ...] = ()

    @classmethod
    def build(
        cls,
        config: ProjectConfig,
        matcher: TermMatcher | None,
        tm: dict[str, TMIndex],
        rules: Sequence[RuleSpec] = (),
    ) -> ChainEnv:
        return cls(config, matcher, tm, tuple(rules), tuple(config.placeholders.profiles()))


@dataclass(frozen=True, slots=True)
class ChainResult:
    segment_id: int
    origin: str
    target: str | None
    confidence: Confidence
    issues: tuple[QAIssue, ...]
    detail: dict[str, Any] = field(default_factory=dict)

    def breakdown(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "confidence": self.confidence.to_dict(),
            "qa": [i.to_dict() for i in self.issues],
            "detail": self.detail,
        }


def has_source_text(text: str, lang: str, profiles: Sequence[PlaceholderProfile]) -> bool:
    chars = list(text)
    for ph in extract(text, profiles):
        for i in range(ph.start, ph.end):
            chars[i] = " "
    masked = "".join(chars)
    if lang == "ja":
        return contains_japanese(masked)
    return any(ch.isascii() and ch.isalpha() for ch in masked)


def evaluate(
    seg: ChainSegment,
    target: str,
    origin: str,
    env: ChainEnv,
    *,
    similarity: float | None = None,
    approved: bool = False,
    consistency_targets: tuple[str, ...] = (),
    reference: bool = False,
) -> tuple[Confidence, tuple[QAIssue, ...]]:
    """QA + confidence for any target (the pipeline's, a human's or the local AI's)."""
    cfg = env.config
    issues = tuple(
        run_qa(
            QAInput(
                source=seg.source,
                target=target,
                source_lang=seg.source_lang,
                target_lang=other_lang(seg.source_lang),
                profiles=env.profiles,
                check_order=cfg.placeholders.check_order,
                matcher=env.matcher,
                max_length=seg.max_length,
                length_unit=seg.length_unit or cfg.length.default_unit.value,
                ambiguous_width=cfg.length.ambiguous_width,
                qa=cfg.qa,
                output_encoding=cfg.output.encoding,
                consistency_targets=consistency_targets,
            )
        )
    )
    conf = score(
        origin,
        issues,
        cfg.confidence,
        similarity=similarity,
        approved=approved,
        needs_context=needs_context(seg, env),
        reference=reference,
    )
    return conf, issues


def needs_context(seg: ChainSegment, env: ChainEnv) -> bool:
    if not env.config.context.flag_ambiguity:
        return False
    return any(
        c.strong
        for c in ambiguity_cues(
            seg.source, seg.source_lang, context_class=seg.context_class, speaker=seg.speaker
        )
    )


def translate(seg: ChainSegment, env: ChainEnv) -> ChainResult:
    cfg = env.config
    src, tgt = seg.source_lang, other_lang(seg.source_lang)
    ckey = context_key(cfg.context.tm_context_fields, seg.context_class, seg.speaker)
    index = env.tm.get(src)
    exact: list[TMMatch] | None = None
    detail: dict[str, Any] = {"context_key": ckey}

    def exact_matches() -> list[TMMatch]:
        nonlocal exact
        if exact is None:
            exact = index.exact(seg.match_hash, ckey) if index is not None else []
        return exact

    for step in cfg.pipeline.order:
        target: str | None = None
        similarity: float | None = None
        reference = False  # the target came from a reference corpus
        if step == "passthrough":
            if not has_source_text(seg.source, src, env.profiles):
                target = seg.source
        elif step == "tm_exact":
            same = [m for m in exact_matches() if m.same_context]
            if same:
                target = same[0].entry.target
                reference = same[0].entry.is_reference
                detail["tm_unit_id"] = same[0].entry.id
        elif step == "glossary_full" and env.matcher is not None:
            concept = env.matcher.full_match(seg.source, src)  # type: ignore[arg-type]
            if concept is not None:
                text = concept.target_text(tgt)  # type: ignore[arg-type]
                if text and tgt == "en":
                    text = label_case(text)
                if text:
                    lead = seg.source[: len(seg.source) - len(seg.source.lstrip())]
                    trail = seg.source[len(seg.source.rstrip()) :]
                    target = f"{lead}{text}{trail}"
                    detail["concept_id"] = concept.concept_id
        elif step == "pattern" and env.rules:
            hit = apply_rules(env.rules, seg.source, env.matcher, src, tgt, env.profiles)
            if hit is not None:
                target = hit.target
                detail["rule_id"] = hit.rule_id
                detail["pattern"] = hit.to_dict()
        elif step == "tm_exact_ctx":
            others = [m for m in exact_matches() if not m.same_context]
            if others:
                target = others[0].entry.target
                reference = others[0].entry.is_reference
                detail["tm_unit_id"] = others[0].entry.id
                detail["other_context"] = others[0].entry.context_key
        elif step == "tm_fuzzy" and index is not None:
            fuzzy = index.fuzzy(
                seg.source_match, ckey, threshold=cfg.tm.fuzzy_threshold, limit=cfg.tm.max_matches
            )
            fuzzy = [m for m in fuzzy if m.similarity < 100.0 or m.entry.source != seg.source]
            detail["suggestions"] = [m.to_dict() for m in fuzzy]
            for m in fuzzy:
                fixed = repair(seg.source, m.entry.source, m.entry.target, env.matcher, src, tgt)
                if fixed.ok and fixed.target is not None:
                    detail["tm_unit_id"] = m.entry.id
                    detail["repair"] = fixed.to_dict()
                    # Every difference was a swap of known terms or numbers, so score the
                    # match as it stands after repair (each swap costs a little).
                    repaired_sim = max(m.similarity, 100.0 - 3 * len(fixed.changes))
                    conf, issues = evaluate(
                        seg,
                        fixed.target,
                        "tm_repaired",
                        env,
                        similarity=repaired_sim,
                        reference=m.entry.is_reference,
                    )
                    return ChainResult(seg.id, "tm_repaired", fixed.target, conf, issues, detail)
            if fuzzy and cfg.pipeline.apply_fuzzy:
                best = fuzzy[0]
                detail["tm_unit_id"] = best.entry.id
                conf, issues = evaluate(
                    seg,
                    best.entry.target,
                    "tm_fuzzy",
                    env,
                    similarity=best.similarity,
                    reference=best.entry.is_reference,
                )
                return ChainResult(seg.id, "tm_fuzzy", best.entry.target, conf, issues, detail)
            continue
        if target is not None:
            if reference:
                detail["reference"] = True
            conf, issues = evaluate(seg, target, step, env, similarity=similarity, reference=reference)
            return ChainResult(seg.id, step, target, conf, issues, detail)
    conf = score("untranslated", (), cfg.confidence)
    return ChainResult(seg.id, "untranslated", None, conf, (), detail)


def hybrid_text(source: str, source_lang: str, matcher: TermMatcher | None) -> str:
    """``炎の剣を装備した`` → ``炎の剣[Flame Sword]を装備した``."""
    if matcher is None:
        return source
    tgt = other_lang(source_lang)
    out = []
    pos = 0
    for hit in matcher.find(source, source_lang):  # type: ignore[arg-type]
        concept = matcher.concepts[hit.concept_id]
        text = concept.target_text(tgt)  # type: ignore[arg-type]
        if not text or concept.dnt:
            continue
        out.append(source[pos : hit.end])
        out.append(f"[{text}]")
        pos = hit.end
    out.append(source[pos:])
    return "".join(out)
