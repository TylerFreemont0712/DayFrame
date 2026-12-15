"""Format profiles and the common extract/render contract."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from ..errors import ValidationError
from ..record import Record, in_range
from ..formats.tables import Cell, column_letter, get_cell, resolve_column
from ..text.inspect import script_profile
from ..text.length import LengthUnit
from ..text.unicode_ranges import contains_japanese

FormatName = Literal[
    "xlsx",
    "csv",
    "json",
    "txt",
    "md",
    "docx",
    "pptx",
    "pdf",
    "html",
    "srt",
    "vtt",
    "po",
    "xliff",
    "odt",
    "odp",
    "ods",
    "image",
]
SUFFIXES: dict[str, FormatName] = {
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".csv": "csv",
    ".tsv": "csv",
    ".json": "json",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
    ".docx": "docx",
    ".docm": "docx",
    ".dotx": "docx",
    ".pptx": "pptx",
    ".pptm": "pptx",
    ".pdf": "pdf",
    ".html": "html",
    ".htm": "html",
    ".xhtml": "html",
    ".srt": "srt",
    ".vtt": "vtt",
    ".po": "po",
    ".pot": "po",
    ".xlf": "xliff",
    ".xliff": "xliff",
    ".odt": "odt",
    ".odp": "odp",
    ".ods": "ods",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".tif": "image",
    ".tiff": "image",
    ".bmp": "image",
    ".webp": "image",
    ".gif": "image",
    ".jfif": "image",
}
#: Old binary Office formats: say how to convert them instead of failing obscurely.
LEGACY_SUFFIXES: dict[str, str] = {
    ".doc": ".docx",
    ".dot": ".docx",
    ".rtf": ".docx",
    ".ppt": ".pptx",
    ".pps": ".pptx",
    ".xls": ".xlsx",
}
#: Formats whose export is a different kind of file (a PDF exports as Word).
EXPORT_SUFFIX: dict[str, str] = {"pdf": "docx", "image": "docx"}


@dataclass(frozen=True)
class FormatProfile(Record):
    """How to read a file: which columns or fields hold what."""

    format: FormatName | None = None
    sheets: tuple[str, ...] = ()
    header_row: int | None = None
    key: str | None = None
    source: str | None = None
    target: str | None = None
    speaker: str | None = None
    notes: str | None = None
    context: str | None = None
    max_length: str | None = None
    length_unit: LengthUnit | None = None
    json_source_field: str | None = None
    json_target_field: str | None = None
    text_split: Literal["line", "paragraph"] = "line"
    import_targets: Literal["ignore", "draft", "approved"] = "draft"
    #: Documents (docx, pptx, pdf, html, odt…): one segment per sentence or per paragraph.
    segmentation: Literal["auto", "sentence", "paragraph"] = "auto"
    #: PDFs and images: the built-in reader or ocr (the next-ocr vision model); ``auto`` picks
    #: by what the file holds and what is set up. ``docling`` is kept only so profiles of
    #: documents LocForge read that way still load (DayFrame has no docling reader).
    reader: Literal["auto", "builtin", "docling", "ocr"] = "auto"
    #: The ocr reader: plain documents, or storyboards read cut by cut (``auto`` decides).
    ocr_mode: Literal["auto", "document", "storyboard"] = "auto"
    #: docx: how the file is read (1 = before sentence segmentation; set on re-import).
    layout_version: int | None = None

    def check(self):
        in_range(self.header_row, 0, 1_000_000, "header_row")
        in_range(self.layout_version, 1, 1_000, "layout_version")


@dataclass(frozen=True, slots=True)
class ExtractedSegment:
    key: str
    source: str
    locator: dict[str, Any]
    target: str | None = None
    speaker: str | None = None
    notes: str | None = None
    context_class: str | None = None
    max_length: int | None = None
    length_unit: str | None = None
    sheet: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractResult:
    format: FormatName
    segments: list[ExtractedSegment]
    profile: dict[str, Any]
    encoding: str | None = None
    warnings: list[str] = field(default_factory=list)


def detect_format(filename: str, profile: FormatProfile | None) -> FormatName:
    if profile is not None and profile.format is not None:
        return profile.format
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix in LEGACY_SUFFIXES:
        raise ValidationError(
            f"{suffix} is an old binary Office format: open it in Office or "
            f"LibreOffice and save it as {LEGACY_SUFFIXES[suffix]} first"
        )
    if suffix not in SUFFIXES:
        raise ValidationError(
            f"unsupported file type {suffix or filename!r}; supported: {' '.join(sorted(SUFFIXES))}"
        )
    return SUFFIXES[suffix]


# ------------------------------------------------------------------ table column detection
_ALIASES: dict[str, tuple[str, ...]] = {
    "key": (
        "id",
        "key",
        "string_id",
        "stringid",
        "string id",
        "text_id",
        "textid",
        "label",
        "msgid",
        "identifier",
        "キー",
        "ラベル",
        "id番号",
    ),
    "ja": (
        "japanese",
        "jp",
        "ja",
        "ja-jp",
        "ja_jp",
        "jpn",
        "日本語",
        "原文",
        "日本語原文",
        "テキスト",
        "本文",
        "japanese text",
    ),
    "en": ("english", "en", "en-us", "en_us", "en-gb", "eng", "英語", "訳文", "英訳", "english text"),
    "source": ("source", "source text", "src", "original", "text"),
    "target": ("target", "target text", "tgt", "translation", "translated", "localized", "翻訳"),
    "speaker": (
        "speaker",
        "character",
        "chara",
        "name",
        "actor",
        "話者",
        "キャラ",
        "キャラクター",
        "名前",
        "発言者",
        "キャラ名",
    ),
    "notes": (
        "note",
        "notes",
        "comment",
        "comments",
        "memo",
        "context note",
        "description",
        "備考",
        "メモ",
        "コメント",
        "説明",
        "注記",
    ),
    "context": ("context", "context_class", "class", "category", "種別", "分類"),
    "max_length": (
        "max",
        "max_length",
        "maxlength",
        "max length",
        "limit",
        "char limit",
        "length limit",
        "文字数",
        "文字数制限",
        "最大文字数",
        "制限",
    ),
}


def _fold(value: Cell) -> str:
    return (value or "").strip().casefold()


def _find_header(headers: Sequence[Cell], role: str) -> int | None:
    folded = [_fold(h) for h in headers]
    for alias in _ALIASES[role]:
        if alias.casefold() in folded:
            return folded.index(alias.casefold())
    return None


def _lang_score(values: Sequence[Cell], lang: str) -> float:
    texts = [v for v in values if v and v.strip()]
    if not texts:
        return 0.0
    if lang == "ja":
        hits = sum(1 for v in texts if contains_japanese(v))
    else:
        hits = sum(1 for v in texts if not contains_japanese(v) and script_profile(v).latin_letters >= 2)
    return hits / len(texts)


@dataclass(frozen=True, slots=True)
class ColumnMap:
    header_row: int  # 1-based; 0 = no header
    key: int | None
    source: int
    target: int | None
    speaker: int | None
    notes: int | None
    context: int | None
    max_length: int | None

    def describe(self) -> dict[str, Any]:
        def ref(i: int | None) -> str | None:
            return column_letter(i) if i is not None else None

        return {
            "header_row": self.header_row,
            "key": ref(self.key),
            "source": ref(self.source),
            "target": ref(self.target),
            "speaker": ref(self.speaker),
            "notes": ref(self.notes),
            "context": ref(self.context),
            "max_length": ref(self.max_length),
        }


def map_columns(
    rows: Sequence[Sequence[Cell]],
    profile: FormatProfile,
    source_lang: str,
) -> ColumnMap | None:
    """Resolve the profile against a sheet, detecting what the profile leaves open.

    Returns None when no source column can be found (the sheet is skipped)."""
    if not rows:
        return None
    target_lang = "en" if source_lang == "ja" else "ja"
    width = max(len(r) for r in rows)
    first = list(rows[0]) + [None] * (width - len(rows[0]))
    header_row = profile.header_row
    detected_headers = any(
        _find_header(first, role) is not None for role in ("key", "ja", "en", "source", "target")
    )
    if header_row is None:
        header_row = 1 if detected_headers else 0
    headers: Sequence[Cell] | None = rows[header_row - 1] if header_row >= 1 else None
    body = rows[header_row:] if header_row >= 1 else rows

    def explicit(ref: str | None) -> int | None:
        return resolve_column(ref, headers) if ref else None

    def by_header(*roles: str) -> int | None:
        if headers is None:
            return None
        for role in roles:
            idx = _find_header(headers, role)
            if idx is not None:
                return idx
        return None

    key = explicit(profile.key) if profile.key else by_header("key")
    source = explicit(profile.source) if profile.source else by_header(source_lang, "source")
    target = explicit(profile.target) if profile.target else by_header(target_lang, "target")
    taken = {i for i in (key, target) if i is not None}
    if source is None:
        best, best_score = None, 0.0
        for col in range(width):
            if col in taken:
                continue
            score = _lang_score([get_cell(r, col) for r in body[:200]], source_lang)
            if score > best_score + 1e-9:
                best, best_score = col, score
        if best is None or best_score < 0.3:
            return None
        source = best
    if target is None and profile.target is None and headers is None:
        nxt = source + 1
        if nxt < width and nxt != key:
            values = [get_cell(r, nxt) for r in body[:200]]
            if all(not v for v in values) or _lang_score(values, target_lang) >= 0.5:
                target = nxt
    return ColumnMap(
        header_row=header_row,
        key=key,
        source=source,
        target=target,
        speaker=explicit(profile.speaker) if profile.speaker else by_header("speaker"),
        notes=explicit(profile.notes) if profile.notes else by_header("notes"),
        context=explicit(profile.context) if profile.context else by_header("context"),
        max_length=explicit(profile.max_length) if profile.max_length else by_header("max_length"),
    )


def unique_key(key: str, used: dict[str, int], warnings: list[str]) -> str:
    if key not in used:
        used[key] = 1
        return key
    used[key] += 1
    new = f"{key}#{used[key]}"
    warnings.append(f"duplicate key {key!r} renamed to {new!r}")
    while new in used:
        used[key] += 1
        new = f"{key}#{used[key]}"
    used[new] = 1
    return new


def parse_int(value: Cell) -> int | None:
    if value is None:
        return None
    try:
        number = int(float(value.strip()))
    except ValueError:
        return None
    return number if number >= 0 else None


def rows_to_segments(
    rows: Sequence[Sequence[Cell]],
    cmap: ColumnMap,
    *,
    sheet: str | None,
    key_prefix: str,
    used: dict[str, int],
    warnings: list[str],
    length_unit: str | None,
    locator_extra: dict[str, Any] | None = None,
) -> list[ExtractedSegment]:
    out: list[ExtractedSegment] = []
    start = cmap.header_row  # 0-based index of the first body row
    for idx in range(start, len(rows)):
        row = rows[idx]
        source = get_cell(row, cmap.source)
        if source is None or not source.strip():
            continue
        raw_key = get_cell(row, cmap.key) if cmap.key is not None else None
        key = raw_key.strip() if raw_key and raw_key.strip() else f"{key_prefix}{idx + 1}"
        key = unique_key(key, used, warnings)
        locator: dict[str, Any] = {"row": idx, "col": cmap.target, "source_col": cmap.source}
        if sheet is not None:
            locator["sheet"] = sheet
        if locator_extra:
            locator.update(locator_extra)
        out.append(
            ExtractedSegment(
                key=key,
                source=source,
                locator=locator,
                target=get_cell(row, cmap.target) if cmap.target is not None else None,
                speaker=get_cell(row, cmap.speaker) if cmap.speaker is not None else None,
                notes=get_cell(row, cmap.notes) if cmap.notes is not None else None,
                context_class=(get_cell(row, cmap.context) or "").strip().lower() or None
                if cmap.context is not None
                else None,
                max_length=parse_int(get_cell(row, cmap.max_length)) if cmap.max_length is not None else None,
                length_unit=length_unit,
                sheet=sheet,
            )
        )
    return out


_BOM16_BE = bytes((0xFE, 0xFF))
_BOM16_LE = bytes((0xFF, 0xFE))
_BOM32_BE = bytes((0x00, 0x00, 0xFE, 0xFF))
_BOM32_LE = bytes((0xFF, 0xFE, 0x00, 0x00))


def encode_like(original: bytes, text: str, encoding: str) -> bytes:
    """Encode ``text`` the way ``original`` was encoded, BOM and byte order included."""
    if encoding == "utf-16":
        if original.startswith(_BOM16_BE):
            return _BOM16_BE + text.encode("utf-16-be")
        return _BOM16_LE + text.encode("utf-16-le")
    if encoding == "utf-32":
        if original.startswith(_BOM32_BE):
            return _BOM32_BE + text.encode("utf-32-be")
        return _BOM32_LE + text.encode("utf-32-le")
    return text.encode(encoding)
