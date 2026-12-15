"""A translation project's settings: everything that can change a pipeline result.

Settings are stored as JSON on the project. Their canonical JSON form is hashed, and that hash
is recorded with every pipeline run and filled line, so a result can be traced back to the
settings that made it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from .errors import ValidationError
from .record import Record, in_range
from .text.length import LengthUnit
from .text.normalize import NormalizeOptions
from .text.placeholders import BUILTIN_PROFILES, DEFAULT_ENABLED, PlaceholderProfile
from .text.placeholders import profiles_from_config as _profiles_from_config

Direction = Literal["ja>en", "en>ja", "both"]
DIRECTIONS = ("ja>en", "en>ja", "both")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


@dataclass(frozen=True)
class NormalizationConfig(Record):
    keep_ideographic_space: bool = False
    en_strip_possessive: bool = False
    en_unify_hyphen_space: bool = False

    def options(self, *, fold_kana: bool = False) -> NormalizeOptions:
        return NormalizeOptions(
            fold_kana=fold_kana,
            keep_ideographic_space=self.keep_ideographic_space,
            strip_possessive=self.en_strip_possessive,
            unify_hyphen_space=self.en_unify_hyphen_space,
        )


@dataclass(frozen=True)
class CustomPlaceholder(Record):
    name: str = "custom"
    pattern: str = ""

    def check(self):
        if not NAME.match(self.name):
            raise ValidationError(f"placeholder name {self.name!r}: use lower-case letters, digits and _")
        if not self.pattern:
            raise ValidationError(f"placeholder {self.name!r} needs a pattern")
        try:
            re.compile(self.pattern)
        except re.error as exc:
            raise ValidationError(f"placeholder {self.name!r}: {exc}") from None


@dataclass(frozen=True)
class PlaceholderConfig(Record):
    enabled: tuple[str, ...] = DEFAULT_ENABLED
    custom: tuple[CustomPlaceholder, ...] = ()
    void_tags: tuple[str, ...] = ("br", "hr", "img", "sprite", "page", "space", "pos", "wait", "icon")
    check_order: bool = False

    def check(self):
        unknown = [name for name in self.enabled if name not in BUILTIN_PROFILES]
        if unknown:
            raise ValidationError(f"unknown placeholder profiles: {unknown}")

    def profiles(self) -> list[PlaceholderProfile]:
        return _profiles_from_config(self.enabled, [(c.name, c.pattern) for c in self.custom])


@dataclass(frozen=True)
class LengthConfig(Record):
    default_unit: LengthUnit = LengthUnit.CHARS
    ambiguous_width: Literal[1, 2] = 1
    exclude_markup: bool = True


@dataclass(frozen=True)
class SegmentationConfig(Record):
    single_newline_paragraphs: bool = False
    extra_abbreviations: tuple[str, ...] = ()


CONTEXT_CLASSES = (
    "ui_label", "ui_button", "menu", "system_message", "item_name", "item_desc", "skill_desc",
    "dialogue", "narration", "tutorial", "quest", "lore", "credits",
    # documents (pdf, docx, pptx, html…): set by the reader from the layout
    "heading", "body", "list_item", "table_cell", "caption", "speaker_notes",
    "other",
)  # fmt: skip


@dataclass(frozen=True)
class KeyPattern(Record):
    """A string-key regex that sets context. ``speaker`` and ``scene`` may use ``{group}``
    references to named groups of ``match``."""

    match: str = ""
    context_class: str | None = None
    speaker: str | None = None
    scene: str | None = None
    max_length: int | None = None
    length_unit: LengthUnit | None = None
    term_category: str | None = None

    def check(self):
        if not self.match:
            raise ValidationError("a key pattern needs a regular expression")
        try:
            re.compile(self.match)
        except re.error as exc:
            raise ValidationError(f"invalid key pattern {self.match!r}: {exc}") from None
        if self.context_class is not None and self.context_class not in CONTEXT_CLASSES:
            raise ValidationError(f"unknown context class {self.context_class!r}")
        in_range(self.max_length, 0, 1_000_000, "max_length")


DEFAULT_KEY_PATTERNS: tuple[KeyPattern, ...] = (
    KeyPattern(match=r"(?i)^(ui_)?(btn|button)[_.]", context_class="ui_button"),
    KeyPattern(match=r"(?i)^menu[_.]", context_class="menu"),
    KeyPattern(match=r"(?i)^(ui|label|lbl)[_.]", context_class="ui_label"),
    KeyPattern(match=r"(?i)^(sys|system|msg)[_.]", context_class="system_message"),
    KeyPattern(match=r"(?i)^item[_.]?(name|nm)[_.]", context_class="item_name", term_category="item"),
    KeyPattern(match=r"(?i)^item[_.]?(desc|description|info)[_.]", context_class="item_desc"),
    KeyPattern(
        match=r"(?i)^(skill|spell|ability)[_.]?(desc|description|info)[_.]", context_class="skill_desc"
    ),
    KeyPattern(
        match=r"(?i)^(skill|spell|ability)[_.]?(name|nm)[_.]",
        context_class="item_name",
        term_category="skill",
    ),
    KeyPattern(match=r"(?i)^(dlg|dialog|dialogue|talk|scenario|evt|event)[_.]", context_class="dialogue"),
    KeyPattern(match=r"(?i)^(tut|tutorial|help|tips?)[_.]", context_class="tutorial"),
    KeyPattern(match=r"(?i)^(quest|qst|mission)[_.]", context_class="quest"),
    KeyPattern(match=r"(?i)^(lore|book|codex|journal)[_.]", context_class="lore"),
    KeyPattern(match=r"(?i)^(credit|staff)[_.]", context_class="credits"),
)


@dataclass(frozen=True)
class ContextConfig(Record):
    key_patterns: tuple[KeyPattern, ...] = DEFAULT_KEY_PATTERNS
    #: Context fields that make up the TM context key.
    tm_context_fields: tuple[Literal["context_class", "speaker"], ...] = ("context_class",)
    neighbour_lines: int = 3
    #: Raise ``needs_context`` for strong ambiguity cues (unknown addressee, ...).
    flag_ambiguity: bool = True

    def check(self):
        in_range(self.neighbour_lines, 0, 20, "neighbour_lines")


@dataclass(frozen=True)
class TMConfig(Record):
    fuzzy_threshold: int = 75
    max_matches: int = 5
    #: Use reference corpora for suggestions and matches.
    use_corpora: bool = True

    def check(self):
        in_range(self.fuzzy_threshold, 50, 99, "fuzzy_threshold")
        in_range(self.max_matches, 1, 20, "max_matches")


PIPELINE_STEPS = ("passthrough", "tm_exact", "glossary_full", "pattern", "tm_exact_ctx", "tm_fuzzy")


@dataclass(frozen=True)
class PipelineConfig(Record):
    order: tuple[str, ...] = PIPELINE_STEPS
    #: Fill targets from fuzzy (unrepaired) TM matches; off: they stay suggestions.
    apply_fuzzy: bool = False
    #: Results at or above this score are approved automatically; None = never.
    auto_approve_min: int | None = None

    def check(self):
        unknown = [v for v in self.order if v not in PIPELINE_STEPS]
        if unknown:
            raise ValidationError(f"unknown pipeline steps: {unknown}")
        if len(set(self.order)) != len(self.order):
            raise ValidationError("pipeline steps must not repeat")
        in_range(self.auto_approve_min, 80, 100, "auto_approve_min")


DEFAULT_ACRONYMS = (
    "HP", "MP", "SP", "TP", "AP", "BP", "EXP", "XP", "LV", "Lv", "LV.", "OK", "NG", "ATK", "DEF",
    "INT", "AGI", "LUK", "DEX", "MND", "SPD", "STR", "VIT", "NPC", "PC", "CPU", "BGM", "SE", "UI",
    "DLC", "ID", "PS5", "PS4", "Xbox", "Switch", "Steam", "PvP", "PvE", "MAX", "Max", "ON", "OFF",
    "A", "B", "X", "Y", "L", "R", "ZL", "ZR", "LB", "RB", "LT", "RT", "R1", "R2", "L1", "L2",
    "R3", "L3",
)  # fmt: skip


@dataclass(frozen=True)
class StyleSubstitution(Record):
    """A house-style replacement learned from repeated edits ("Fire Sword" → "Flame Sword")."""

    find: str = ""
    replace: str = ""
    lang: Literal["ja", "en"] = "en"
    case_sensitive: bool = True

    def check(self):
        if not 1 <= len(self.find) <= 200 or not 1 <= len(self.replace) <= 200:
            raise ValidationError("a style substitution needs 1 to 200 characters on each side")


@dataclass(frozen=True)
class QAConfig(Record):
    acronym_allowlist: tuple[str, ...] = DEFAULT_ACRONYMS
    #: Flag targets that still use a ``find`` form (a style warning).
    substitutions: tuple[StyleSubstitution, ...] = ()
    #: ja→en: preferred ellipsis; "any" disables the check.
    ellipsis: Literal["…", "...", "any"] = "any"
    check_halfwidth_katakana: bool = True
    check_kinsoku: bool = True


@dataclass(frozen=True)
class ConfidenceConfig(Record):
    base_tm_exact: int = 100
    base_glossary_full: int = 100
    base_passthrough: int = 100
    base_pattern: int = 95
    base_tm_exact_ctx: int = 90
    base_human_draft: int = 85
    base_claude_proposal: int = 75
    base_import: int = 85
    penalty_term_missing: int = 15
    penalty_term_missing_max: int = 45
    penalty_forbidden: int = 20
    penalty_leftover: int = 25
    penalty_number: int = 20
    penalty_length: int = 10
    penalty_length_major: int = 25
    penalty_consistency: int = 10
    penalty_needs_context: int = 10
    penalty_style: int = 3
    penalty_style_max: int = 9
    #: A match from a reference corpus (not the owner's approved work) is always reviewed.
    penalty_reference_tm: int = 20


@dataclass(frozen=True)
class ClaudeConfig(Record):
    """Kept so settings saved by LocForge load unchanged. DayFrame's local AI only ever
    proposes; it has no approve or import permission to configure."""

    enabled: bool = True
    allow_import_export: bool = False
    allow_approve: bool = False
    max_batch: int = 100


@dataclass(frozen=True)
class OutputConfig(Record):
    #: Target-side encoding checked by QA (e.g. cp932 for older Japanese engines).
    encoding: str = "utf-8"


@dataclass(frozen=True)
class ProjectConfig(Record):
    """Everything that can change a deterministic result. Hashed into ``config_hash``."""

    schema_version: Literal[1] = 1
    direction: Direction = "ja>en"
    normalization: NormalizationConfig = NormalizationConfig()
    placeholders: PlaceholderConfig = PlaceholderConfig()
    length: LengthConfig = LengthConfig()
    segmentation: SegmentationConfig = SegmentationConfig()
    context: ContextConfig = ContextConfig()
    tm: TMConfig = TMConfig()
    pipeline: PipelineConfig = PipelineConfig()
    qa: QAConfig = QAConfig()
    confidence: ConfidenceConfig = ConfidenceConfig()
    claude: ClaudeConfig = ClaudeConfig()
    output: OutputConfig = OutputConfig()
    style_guide: str = ""

    def canonical_json(self) -> str:
        return canonical_json(self.to_dict())

    def config_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


def canonical_json(value: Any) -> str:
    """Stable JSON: sorted keys, no whitespace, UTF-8 kept as-is."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
