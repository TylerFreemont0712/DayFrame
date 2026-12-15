"""Rule-based confidence score with a full breakdown. Not a probability."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..config import ConfidenceConfig
from ..pipeline.qa import STYLE_CHECKS, QAIssue

BANDS = (
    (95, "auto"),
    (80, "light_review"),
    (50, "full_review"),
    (0, "retranslate"),
)


def band_for(score: int) -> str:
    for floor, name in BANDS:
        if score >= floor:
            return name
    return "retranslate"


@dataclass(frozen=True, slots=True)
class Confidence:
    score: int
    band: str
    origin: str
    base: int
    penalties: tuple[tuple[str, int], ...]
    blocked: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "band": self.band,
            "origin": self.origin,
            "base": self.base,
            "penalties": [list(p) for p in self.penalties],
            "blocked": self.blocked,
        }


def is_ai_origin(origin: str) -> bool:
    """Work drafted by a language model: DayFrame's local AI ("ai:<model>") or, in migrated
    LocForge data, Claude ("claude:<route>")."""
    return origin.startswith(("ai:", "claude"))


def base_score(
    origin: str, cfg: ConfidenceConfig, *, similarity: float | None = None, approved: bool = False
) -> int:
    sim = similarity if similarity is not None else 0.0
    table = {
        "tm_exact": cfg.base_tm_exact,
        "glossary_full": cfg.base_glossary_full,
        "passthrough": cfg.base_passthrough,
        "pattern": cfg.base_pattern,
        "tm_exact_ctx": cfg.base_tm_exact_ctx,
        "tm_repaired": min(round(sim * 0.9 + 8), 92),
        "tm_fuzzy": round(sim * 0.9),
        "claude": cfg.base_claude_proposal,
        "import": cfg.base_import,
        "human": 100 if approved else cfg.base_human_draft,
        "untranslated": 0,
    }
    if origin in table:
        return table[origin]
    if is_ai_origin(origin):
        return cfg.base_claude_proposal
    return cfg.base_human_draft


def score(
    origin: str,
    issues: Sequence[QAIssue],
    cfg: ConfidenceConfig,
    *,
    similarity: float | None = None,
    approved: bool = False,
    needs_context: bool = False,
    reference: bool = False,
) -> Confidence:
    base = base_score(origin, cfg, similarity=similarity, approved=approved)
    penalties: list[tuple[str, int]] = []
    if reference:
        penalties.append(("reference_tm", cfg.penalty_reference_tm))
    missing = sum(1 for i in issues if i.check in ("term_missing", "dnt_altered"))
    if missing:
        penalties.append(
            ("term_missing", min(missing * cfg.penalty_term_missing, cfg.penalty_term_missing_max))
        )
    forbidden = sum(1 for i in issues if i.check == "term_forbidden")
    if forbidden:
        penalties.append(("term_forbidden", forbidden * cfg.penalty_forbidden))
    checks = {i.check for i in issues}
    if "leftover_source" in checks:
        penalties.append(("leftover_source", cfg.penalty_leftover))
    if "numbers" in checks:
        penalties.append(("numbers", cfg.penalty_number))
    for issue in issues:
        if issue.check == "length":
            amount = cfg.penalty_length_major if issue.severity == "error" else cfg.penalty_length
            penalties.append(("length", amount))
            break
    if "consistency" in checks:
        penalties.append(("consistency", cfg.penalty_consistency))
    if needs_context:
        penalties.append(("needs_context", cfg.penalty_needs_context))
    style = sum(1 for i in issues if i.check in STYLE_CHECKS)
    if style:
        penalties.append(("style", min(style * cfg.penalty_style, cfg.penalty_style_max)))
    blocked = any(i.severity == "blocker" for i in issues)
    value = max(0, min(100, base - sum(p for _, p in penalties)))
    if origin == "untranslated":
        value = 0
    return Confidence(value, band_for(value), origin, base, tuple(penalties), blocked)
