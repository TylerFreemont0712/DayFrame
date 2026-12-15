"""Deterministic context classification.

Sources, strongest first: explicit fields → key patterns → file / sheet names → inline
speaker markup → text heuristics. Every decision records its reasons.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from ..config import CONTEXT_CLASSES, KeyPattern
from ..text.unicode_ranges import CharClass, classify

# 【アリア】本文 / アリア「本文」 / アリア：本文 / Aria: text
_JA_BRACKET_SPEAKER: Final = re.compile(r"^\s*【(?P<speaker>[^【】\n]{1,20})】\s*(?P<body>.+)$", re.S)
_JA_QUOTE_SPEAKER: Final = re.compile(
    r"^\s*(?P<speaker>[^\s「」『』【】:：、。!?！？]{1,12})\s*(?P<body>[「『].+[」』])\s*$", re.S
)
_JA_COLON_SPEAKER: Final = re.compile(
    r"^\s*(?P<speaker>[^\s「」『』【】:：、。!?！？]{1,12})\s*[:：]\s*(?P<body>\S.*)$", re.S
)
_EN_COLON_SPEAKER: Final = re.compile(
    r"^\s*(?P<speaker>[A-Z][A-Za-z.'\-]{0,20}(?: [A-Z][A-Za-z.'\-]{0,20}){0,2})\s*:\s+"
    r"(?P<body>\S.*)$",
    re.S,
)

_UI_WORDS_JA: Final = frozenset(
    {
        "決定",
        "キャンセル",
        "はい",
        "いいえ",
        "戻る",
        "閉じる",
        "次へ",
        "開始",
        "終了",
        "設定",
        "オプション",
        "セーブ",
        "ロード",
        "続ける",
        "つづける",
        "はじめから",
        "スキップ",
        "確認",
        "購入",
        "売却",
        "装備",
        "外す",
        "使う",
        "捨てる",
        "ＯＫ",
        "OK",
    }
)
_UI_WORDS_EN: Final = frozenset(
    {
        "ok",
        "cancel",
        "yes",
        "no",
        "back",
        "close",
        "next",
        "start",
        "quit",
        "exit",
        "settings",
        "options",
        "save",
        "load",
        "continue",
        "new game",
        "skip",
        "confirm",
        "buy",
        "sell",
        "equip",
        "unequip",
        "use",
        "discard",
        "apply",
        "retry",
        "accept",
        "decline",
    }
)
_TUTORIAL_JA: Final = ("ボタン", "押す", "押して", "長押し", "スティック", "タップ", "画面")
_TUTORIAL_EN: Final = ("press ", "hold ", "tap ", "button", "stick", "select ", "swipe")
_POLITE: Final = re.compile(r"(です|ます|でした|ました|ません|ください|ございます)[。！？!?」]*$")
_SYSTEM_JA: Final = (
    "しますか",
    "しました",
    "できません",
    "されました",
    "がありません",
    "を入手",
    "を獲得",
    "を手に入れた",
)


@dataclass(frozen=True, slots=True)
class ContextResult:
    context_class: str
    confidence: int
    reasons: tuple[str, ...]
    speaker: str | None = None
    scene: str | None = None
    max_length: int | None = None
    length_unit: str | None = None
    term_category: str | None = None
    body_span: tuple[int, int] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "context_class": self.context_class,
            "confidence": self.confidence,
            "reasons": list(self.reasons),
            "speaker": self.speaker,
            "scene": self.scene,
            "max_length": self.max_length,
            "length_unit": self.length_unit,
            "term_category": self.term_category,
            "body_span": list(self.body_span) if self.body_span else None,
        }


@dataclass(frozen=True, slots=True)
class InlineSpeaker:
    speaker: str
    body_start: int
    body_end: int
    style: str


def detect_inline_speaker(text: str, lang: str) -> InlineSpeaker | None:
    """``アリア「行くぞ！」`` → speaker アリア, body 「行くぞ！」."""
    patterns: Sequence[tuple[str, re.Pattern[str]]]
    if lang == "ja":
        patterns = (
            ("bracket", _JA_BRACKET_SPEAKER),
            ("quote", _JA_QUOTE_SPEAKER),
            ("colon", _JA_COLON_SPEAKER),
        )
    else:
        patterns = (("colon", _EN_COLON_SPEAKER),)
    for style, pattern in patterns:
        m = pattern.match(text)
        if m:
            speaker = m.group("speaker").strip()
            if speaker.isdigit():
                continue
            # 【炎の剣】を手に入れた: a particle right after the brackets means the bracketed
            # text is part of the sentence (an item name), not a speaker tag.
            if style == "bracket" and m.group("body")[:1] in _PARTICLES:
                continue
            return InlineSpeaker(speaker, m.start("body"), m.end("body"), style)
    return None


_PARTICLES: Final = frozenset("をがはのにでともへやか")


def _apply_template(template: str | None, m: re.Match[str]) -> str | None:
    if template is None:
        return None
    groups = {k: v or "" for k, v in m.groupdict().items()}
    try:
        return template.format(**groups) or None
    except (KeyError, IndexError, ValueError):
        return template


_FILE_HINTS: Final = (
    (re.compile(r"(?i)(dialog|dialogue|scenario|script|talk|event|会話|シナリオ)"), "dialogue"),
    (re.compile(r"(?i)(system|sys_?msg|message|システム)"), "system_message"),
    (re.compile(r"(?i)(item|アイテム)"), "item_name"),
    (re.compile(r"(?i)(skill|スキル|魔法)"), "skill_desc"),
    (re.compile(r"(?i)(menu|ui|メニュー)"), "ui_label"),
    (re.compile(r"(?i)(tutorial|help|チュートリアル|ヘルプ)"), "tutorial"),
    (re.compile(r"(?i)(quest|クエスト|mission)"), "quest"),
    (re.compile(r"(?i)(credit|staff|クレジット|スタッフ)"), "credits"),
)


def _heuristic(text: str, lang: str) -> tuple[str, int, list[str]]:
    stripped = text.strip()
    reasons: list[str] = [f"length {len(stripped)}"]
    if not stripped:
        return "other", 10, reasons
    if lang == "ja":
        if stripped.startswith(("「", "『")) or "「" in stripped:
            reasons.append("「」 present")
            return "dialogue", 70, reasons
        if stripped in _UI_WORDS_JA:
            reasons.append("UI vocabulary")
            return "ui_button", 75, reasons
        if any(w in stripped for w in _TUTORIAL_JA):
            reasons.append("tutorial vocabulary")
            return "tutorial", 55, reasons
        if any(stripped.rstrip("！!。？?").endswith(w) for w in _SYSTEM_JA):
            reasons.append("system phrasing")
            return "system_message", 55, reasons
        classes = [classify(ch) for ch in stripped]
        kata = sum(1 for c in classes if c in (CharClass.KATAKANA, CharClass.KATAKANA_HALF))
        if len(stripped) <= 12 and not re.search(r"[。！？!?、]", stripped):
            if kata / max(1, len(stripped)) > 0.6:
                reasons.append("short katakana")
            else:
                reasons.append("short, no punctuation")
            return "ui_label", 45, reasons
        if _POLITE.search(stripped):
            reasons.append("polite form")
            return "system_message", 40, reasons
        if stripped.endswith(("。", "！", "？", "…", "!", "?")):
            reasons.append("sentence punctuation")
            return "narration", 35, reasons
        return "other", 20, reasons
    low = stripped.casefold()
    if stripped.startswith(('"', "“")):
        reasons.append("quoted")
        return "dialogue", 60, reasons
    if low.rstrip(".!") in _UI_WORDS_EN:
        reasons.append("UI vocabulary")
        return "ui_button", 75, reasons
    if any(w in low for w in _TUTORIAL_EN):
        reasons.append("tutorial vocabulary")
        return "tutorial", 55, reasons
    words = stripped.split()
    if len(words) <= 3 and not stripped.endswith((".", "!", "?")):
        reasons.append("short, no punctuation")
        return "ui_label", 45, reasons
    if stripped.endswith((".", "!", "?", "…")):
        reasons.append("sentence punctuation")
        return "narration", 35, reasons
    return "other", 20, reasons


def classify_context(
    *,
    key: str,
    text: str,
    lang: str,
    key_patterns: Sequence[KeyPattern] = (),
    explicit_class: str | None = None,
    explicit_speaker: str | None = None,
    file_name: str | None = None,
    sheet_name: str | None = None,
) -> ContextResult:
    reasons: list[str] = []
    cls: str | None = None
    confidence = 0
    speaker = explicit_speaker.strip() if explicit_speaker and explicit_speaker.strip() else None
    scene = max_length = length_unit = term_category = None
    if speaker:
        reasons.append("speaker field")
    if explicit_class and explicit_class in CONTEXT_CLASSES:
        cls, confidence = explicit_class, 95
        reasons.append(f"class field {explicit_class}")
    for kp in key_patterns:
        m = re.search(kp.match, key)
        if not m:
            continue
        reasons.append(f"key {kp.match}")
        if cls is None and kp.context_class:
            cls, confidence = kp.context_class, 90
        speaker = speaker or _apply_template(kp.speaker, m)
        scene = _apply_template(kp.scene, m)
        max_length = kp.max_length
        length_unit = kp.length_unit.value if kp.length_unit else None
        term_category = kp.term_category
        break
    if cls is None:
        for name in (sheet_name, file_name):
            if not name:
                continue
            for pattern, hinted in _FILE_HINTS:
                if pattern.search(name):
                    cls, confidence = hinted, 60
                    reasons.append(f"name {name!r}")
                    break
            if cls is not None:
                break
    strong_class = cls is not None  # from an explicit field, a key pattern or a file name
    inline = (
        detect_inline_speaker(text, lang) if cls in (None, "dialogue", "narration", "other", "body") else None
    )
    body_span = None
    if inline is not None:
        body_span = (inline.body_start, inline.body_end)
        if speaker is None:
            speaker = inline.speaker
            reasons.append(f"inline speaker ({inline.style})")
        if cls in (None, "body"):  # a script paragraph in a document is a line of dialogue
            cls, confidence = "dialogue", 80
    heuristic_cls, heuristic_conf, heuristic_reasons = _heuristic(text, lang)
    if cls is None:
        cls, confidence = heuristic_cls, heuristic_conf
        reasons.extend(heuristic_reasons)
    elif heuristic_cls == cls:
        confidence = min(100, confidence + 5)
        reasons.extend(r for r in heuristic_reasons if not r.startswith("length"))
    if speaker and not strong_class and cls in ("other", "narration", "system_message"):
        cls, confidence = "dialogue", max(confidence, 70)
    return ContextResult(
        cls, confidence, tuple(reasons), speaker, scene, max_length, length_unit, term_category, body_span
    )


def context_key(fields: Sequence[str], context_class: str | None, speaker: str | None) -> str:
    """The part of the context used for TM matching, e.g. ``class=dialogue``."""
    parts = []
    for f in fields:
        if f == "context_class":
            parts.append(f"class={context_class or ''}")
        elif f == "speaker":
            parts.append(f"speaker={(speaker or '').casefold()}")
    return "|".join(parts)
