"""Deterministic English word tokenizer with simplemma lemmas."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

_WORD_RE: Final = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)*")


@dataclass(frozen=True, slots=True)
class Token:
    surface: str
    lemma: str
    start: int
    end: int


@lru_cache(maxsize=65536)
def lemma(word: str) -> str:
    import simplemma

    lowered = word.lower().replace("’", "'")
    if lowered.endswith("'s"):
        lowered = lowered[:-2]
    if not lowered.isalpha():
        return lowered
    return str(simplemma.lemmatize(lowered, lang="en")).lower()


def tokenize(text: str) -> list[Token]:
    return [Token(m.group(), lemma(m.group()), m.start(), m.end()) for m in _WORD_RE.finditer(text)]


def is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"
