"""Register and ambiguity cues. Cues inform; they never decide."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_JA_REGISTER: Final = (
    ("polite", re.compile(r"(です|ます|ございます|でしょう|ください)"), "courteous, neutral"),
    (
        "rough",
        re.compile(r"(俺|オレ|だぜ|てめえ|テメエ|貴様|ぞ[！!。]?$|んだよ|じゃねえ)"),
        "blunt, casual, contractions",
    ),
    ("feminine", re.compile(r"(わよ|かしら|あたし|のよ[！!。]?$|だわ)"), "per character profile"),
    ("elderly", re.compile(r"(じゃ[！!。]?$|のう|わし|ワシ|おる|ぞい|じゃろう)"), "old-fashioned"),
    ("samurai", re.compile(r"(ござる|拙者|でござる|候)"), "formal or archaic"),
)
_EN_REGISTER: Final = (
    ("casual", re.compile(r"(?i)\b(gonna|wanna|ain't|ya|yeah|nope|gotta|kinda)\b"), "plain form"),
    ("polite_request", re.compile(r"(?i)\b(please|would you|could you|kindly)\b"), "です／ます"),
    (
        "instruction",
        re.compile(r"^(Press|Hold|Select|Choose|Tap|Use|Go|Talk|Find|Defeat)\b"),
        "～してください or noun-ending UI style",
    ),
)
_ADDRESSEE: Final = re.compile(r"(あなた|貴方|お前|おまえ|君|きみ|貴様|あんた|てめえ|お主|汝)")
_THIRD_PERSON: Final = re.compile(r"(あいつ|あの人|あの子|あの方|やつ|奴)")
_SUBJECT_MARK: Final = re.compile(r"[はがも]")
_RUBY: Final = re.compile(r"\{[^{}|]+\|[^{}]+\}|《[^》]+》")


@dataclass(frozen=True, slots=True)
class Cue:
    kind: str  # register | ambiguity
    name: str
    evidence: str
    suggestion: str
    strong: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "name": self.name,
            "evidence": self.evidence,
            "suggestion": self.suggestion,
            "strong": self.strong,
        }


def register_cues(text: str, lang: str) -> list[Cue]:
    table = _JA_REGISTER if lang == "ja" else _EN_REGISTER
    cues = []
    for name, pattern, suggestion in table:
        m = pattern.search(text.strip())
        if m:
            cues.append(Cue("register", name, m.group(0), suggestion))
    return cues


def ambiguity_cues(text: str, lang: str, *, context_class: str | None, speaker: str | None) -> list[Cue]:
    """JA → EN ambiguities that English forces a choice on."""
    if lang != "ja":
        return []
    cues: list[Cue] = []
    dialogue = context_class in ("dialogue", "narration", None)
    m = _ADDRESSEE.search(text)
    if m and dialogue:
        cues.append(
            Cue(
                "ambiguity",
                "addressee",
                m.group(0),
                "Who is spoken to, and is it one person or several?",
                strong=True,
            )
        )
    m = _THIRD_PERSON.search(text)
    if m and dialogue:
        cues.append(Cue("ambiguity", "gender", m.group(0), "He / she / they?"))
    m = _RUBY.search(text)
    if m:
        cues.append(Cue("ambiguity", "wordplay", m.group(0), "Possible pun or wordplay"))
    body = re.sub(r"[「」『』！？!?。、…\s]", "", text)
    if (
        dialogue
        and 2 <= len(body) <= 30
        and not _SUBJECT_MARK.search(body)
        and not _ADDRESSEE.search(body)
        and re.search(r"(た|る|う|だ|ない|ぞ|よ)$", body)
    ):
        cues.append(Cue("ambiguity", "subject", body[-6:], "Who is acting?"))
    return cues
