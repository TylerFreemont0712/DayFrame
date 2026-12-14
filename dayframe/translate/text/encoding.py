"""Encoding detection, plausibility scoring and mojibake detection.

Detection order: BOM → UTF-16 without BOM (NUL-byte pattern) → strict UTF-8 →
CP932 / EUC-JP (both tried, most plausible wins) → charset-normalizer guess.
Everything here is deterministic: ties are broken by the fixed candidate order.
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any, Final

from ..errors import EncodingDetectionError
from ..text.unicode_ranges import CharClass, classify_codepoint

#: (bom bytes, codec) — longest BOMs first so UTF-32 LE is not mistaken for UTF-16 LE.
_BOMS: Final[tuple[tuple[bytes, str], ...]] = (
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xef\xbb\xbf", "utf-8-sig"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
)

#: Japanese legacy encodings tried after UTF-8, in tie-break order.
_JAPANESE_LEGACY: Final = ("cp932", "euc_jp")

#: Kanji that appear when UTF-8 Japanese is decoded as CP932 (UTF-8 lead byte E3
#: followed by 80/81/82/83 — CJK punctuation, hiragana, katakana).
MOJIBAKE_TELLTALES: Final = frozenset("縲縺繧繝")
_LATIN1_MOJIBAKE_RE: Final = re.compile("[ÃÂã][\u0080-¿]|â€|ã\u0081|ã‚|ãƒ")

_REPAIR_CODECS: Final = ("cp932", "cp1252", "latin-1")


@dataclass(frozen=True, slots=True)
class DecodeResult:
    text: str
    encoding: str
    had_bom: bool
    method: str  # "bom" | "strict" | "plausibility" | "guess" | "empty"
    plausibility: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class MojibakeReport:
    suspected: bool
    reason: str
    repaired: str | None = None
    explanation: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_level1_kanji(ch: str) -> bool:
    """True for JIS level-1 (common) kanji, judged by the CP932 lead byte."""
    try:
        raw = ch.encode("cp932")
    except UnicodeEncodeError:
        return False
    if len(raw) != 2:
        return False
    lead, trail = raw[0], raw[1]
    return 0x88 <= lead < 0x98 or (lead == 0x98 and trail <= 0x72)


def plausibility(text: str) -> float:
    """Average per-character score; higher means "looks like real text"."""
    if not text:
        return 0.0
    score = 0.0
    for ch in text:
        if ch in MOJIBAKE_TELLTALES:
            score -= 3
            continue
        if ch == "�":
            score -= 5
            continue
        cls = classify_codepoint(ord(ch))
        if cls == CharClass.KANJI:
            score += 1 if _is_level1_kanji(ch) else -0.5
        elif cls == CharClass.KATAKANA_HALF or 0xFF61 <= ord(ch) <= 0xFF64:
            score -= 2  # half-width kana / ｡｢｣､ : what EUC-JP or UTF-8 bytes become in CP932
        elif cls in (CharClass.OTHER, CharClass.PUA):
            score -= 5
        elif cls == CharClass.SPACE or ch in "\t\r\n":
            score += 1
        elif unicodedata.category(ch) == "Cc":
            score -= 5
        else:
            score += 1
    return round(score / len(text), 6)


def _strict(data: bytes, codec: str) -> str | None:
    try:
        return data.decode(codec)
    except (UnicodeDecodeError, LookupError):
        return None


def _utf16_without_bom(data: bytes) -> tuple[str, str] | None:
    """Detect BOM-less UTF-16 from the NUL-byte pattern of ASCII-heavy text."""
    if len(data) < 4 or len(data) % 2:
        return None
    half = len(data) // 2
    zeros_even = sum(1 for i in range(0, len(data), 2) if data[i] == 0)
    zeros_odd = sum(1 for i in range(1, len(data), 2) if data[i] == 0)
    for codec, zeros_high, zeros_low in (
        ("utf-16-le", zeros_odd, zeros_even),
        ("utf-16-be", zeros_even, zeros_odd),
    ):
        if zeros_high / half > 0.3 and zeros_low / half < 0.05:
            text = _strict(data, codec)
            if text is not None:
                return text, codec
    return None


def decode_bytes(data: bytes) -> DecodeResult:
    """Decode raw file bytes, recording which encoding was used and why."""
    if not data:
        return DecodeResult("", "utf-8", False, "empty", 0.0)

    for bom, codec in _BOMS:
        if data.startswith(bom):
            text = _strict(data, codec)
            if text is not None:
                return DecodeResult(text, codec, True, "bom", plausibility(text))

    # Before UTF-8: NUL bytes are valid UTF-8, so ASCII-heavy UTF-16 would otherwise
    # "decode" as UTF-8 full of NULs. Real text files never contain NUL characters.
    if b"\x00" in data:
        utf16 = _utf16_without_bom(data)
        if utf16 is not None:
            decoded16, codec16 = utf16
            return DecodeResult(decoded16, codec16, False, "strict", plausibility(decoded16))

    text = _strict(data, "utf-8")
    if text is not None:
        return DecodeResult(text, "utf-8", False, "strict", plausibility(text))

    candidates: list[tuple[float, int, str, str]] = []
    for order, codec in enumerate(_JAPANESE_LEGACY):
        decoded = _strict(data, codec)
        if decoded is not None:
            candidates.append((plausibility(decoded), -order, codec, decoded))
    if candidates:
        score, _, codec, decoded = max(candidates)
        method = "strict" if len(candidates) == 1 else "plausibility"
        return DecodeResult(decoded, codec, False, method, score)

    from charset_normalizer import from_bytes

    best = from_bytes(data).best()
    if best is None or best.encoding is None:
        raise EncodingDetectionError("could not determine the text encoding of the data")
    guessed = str(best)
    return DecodeResult(guessed, canonical_codec(str(best.encoding)), False, "guess", plausibility(guessed))


def canonical_codec(name: str) -> str:
    """Python's canonical codec name (``utf_16_le`` → ``utf-16-le``)."""
    try:
        return codecs.lookup(name).name
    except LookupError:
        return name


def unencodable_chars(text: str, encoding: str) -> list[tuple[int, str]]:
    """Positions and characters that ``encoding`` cannot represent."""
    bad: list[tuple[int, str]] = []
    for i, ch in enumerate(text):
        try:
            ch.encode(encoding)
        except UnicodeEncodeError:
            bad.append((i, ch))
    return bad


def encode_text(text: str, encoding: str) -> bytes:
    """Strict encode for export; raises ``UnicodeEncodeError`` on any bad character."""
    return text.encode(encoding)


def detect_mojibake(text: str) -> MojibakeReport:
    """Flag text that was probably decoded with the wrong codec, repairing if lossless."""
    if not text:
        return MojibakeReport(False, "empty")
    base = plausibility(text)
    for wrong in _REPAIR_CODECS:
        try:
            repaired = text.encode(wrong).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if repaired != text and plausibility(repaired) > base + 0.3:
            return MojibakeReport(
                True,
                "repair",
                repaired=repaired,
                explanation=f"UTF-8 text was decoded as {wrong}",
            )
    telltales = sum(1 for ch in text if ch in MOJIBAKE_TELLTALES)
    kanji = sum(1 for ch in text if classify_codepoint(ord(ch)) == CharClass.KANJI)
    if telltales >= 2 and kanji and telltales / kanji >= 0.1:
        return MojibakeReport(
            True,
            "telltale",
            explanation="UTF-8 Japanese decoded as CP932/Shift-JIS (縺/繧/繝 pattern); "
            "re-import the original file with the correct encoding",
        )
    if len(_LATIN1_MOJIBAKE_RE.findall(text)) >= 2:
        return MojibakeReport(
            True,
            "latin1_pattern",
            explanation="UTF-8 text decoded as Latin-1/Windows-1252",
        )
    return MojibakeReport(False, "clean")
