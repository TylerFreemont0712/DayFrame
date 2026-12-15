"""Japanese tokenization with SudachiPy.

Mode C (long units) for term candidates and boundaries, mode A (short units) for lemma
matching. Tokenizers are created per thread; the dictionary is loaded once.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final, Literal

Mode = Literal["A", "B", "C"]

_MAX_CHUNK: Final = 4000  # Sudachi limits input size; segments are far shorter
_lock = threading.Lock()
_local = threading.local()
_dictionary: Any = None


@dataclass(frozen=True, slots=True)
class Token:
    surface: str
    lemma: str
    reading: str
    pos: tuple[str, ...]
    start: int
    end: int

    @property
    def is_noun(self) -> bool:
        return bool(self.pos) and self.pos[0] == "名詞"

    @property
    def is_symbol(self) -> bool:
        return bool(self.pos) and self.pos[0] in ("補助記号", "空白")


def _get_tokenizer() -> Any:
    tok = getattr(_local, "tokenizer", None)
    if tok is None:
        global _dictionary
        with _lock:
            if _dictionary is None:
                from sudachipy import Dictionary

                _dictionary = Dictionary(dict="core")
        tok = _dictionary.tokenizer()
        _local.tokenizer = tok
    return tok


@lru_cache(maxsize=1)
def tokenizer_version() -> str:
    from importlib.metadata import version

    return f"sudachipy {version('sudachipy')} / sudachidict_core {version('sudachidict_core')}"


def _split_mode(mode: Mode) -> Any:
    from sudachipy import SplitMode

    return {"A": SplitMode.A, "B": SplitMode.B, "C": SplitMode.C}[mode]


def _chunks(text: str) -> list[tuple[int, str]]:
    if len(text) <= _MAX_CHUNK:
        return [(0, text)]
    chunks: list[tuple[int, str]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + _MAX_CHUNK)
        if end < len(text):
            cut = text.rfind("\n", start, end)
            if cut > start:
                end = cut + 1
        chunks.append((start, text[start:end]))
        start = end
    return chunks


def tokenize(text: str, mode: Mode = "C") -> list[Token]:
    if not text:
        return []
    tok = _get_tokenizer()
    split = _split_mode(mode)
    tokens: list[Token] = []
    for base, chunk in _chunks(text):
        for m in tok.tokenize(chunk, split):
            tokens.append(
                Token(
                    surface=m.surface(),
                    lemma=m.dictionary_form(),
                    reading=m.reading_form(),
                    pos=tuple(m.part_of_speech()),
                    start=base + m.begin(),
                    end=base + m.end(),
                )
            )
    return tokens


def katakana_to_hiragana(text: str) -> str:
    return "".join(chr(ord(ch) - 0x60) if 0x30A1 <= ord(ch) <= 0x30F6 else ch for ch in text)


def reading_of(text: str) -> str:
    """Hiragana reading, e.g. 炎の剣 → ほのおのけん."""
    return katakana_to_hiragana("".join(t.reading for t in tokenize(text, "C")))


def boundaries(text: str, mode: Mode = "C") -> frozenset[int]:
    """Character offsets where a token starts or ends."""
    points: set[int] = {0, len(text)}
    for t in tokenize(text, mode):
        points.add(t.start)
        points.add(t.end)
    return frozenset(points)
