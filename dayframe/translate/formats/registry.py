"""Dispatch to the format modules."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..errors import ValidationError
from ..formats import (
    csvfmt,
    docxfmt,
    htmlfmt,
    jsonfmt,
    odffmt,
    pofmt,
    pptxfmt,
    subtitles,
    textfmt,
    xlifffmt,
    xlsxfmt,
)
from ..formats.base import ExtractResult, FormatProfile, detect_format


def extract_document(
    data: bytes, filename: str, profile: FormatProfile | None, source_lang: str
) -> ExtractResult:
    profile = profile or FormatProfile()
    fmt = detect_format(filename, profile)
    profile = profile.replace(format=fmt)
    if fmt == "xlsx":
        return xlsxfmt.extract(data, filename, profile, source_lang)
    if fmt == "csv":
        return csvfmt.extract(data, filename, profile, source_lang)
    if fmt == "json":
        return jsonfmt.extract(data, filename, profile, source_lang)
    if fmt in ("txt", "md"):
        return textfmt.extract(data, filename, profile, source_lang)
    if fmt == "docx":
        return docxfmt.extract(data, filename, profile, source_lang)
    if fmt == "pptx":
        return pptxfmt.extract(data, filename, profile, source_lang)
    if fmt == "html":
        return htmlfmt.extract(data, filename, profile, source_lang)
    if fmt in ("srt", "vtt"):
        return subtitles.extract(data, filename, profile, source_lang)
    if fmt == "po":
        return pofmt.extract(data, filename, profile, source_lang)
    if fmt == "xliff":
        return xlifffmt.extract(data, filename, profile, source_lang)
    if fmt in ("odt", "odp", "ods"):
        return odffmt.extract(data, filename, profile, source_lang)
    if fmt == "pdf":
        return _extract_pdf(data, filename, profile, source_lang)
    if fmt == "image":
        return _extract_image(data, filename, profile, source_lang)
    raise ValidationError(f"unsupported format {fmt!r}")


def planned_reader(data: bytes, filename: str, profile: FormatProfile | None) -> str:
    """Which reader an import of this file would use: ``ocr`` or ``builtin``. Cheap (no model
    runs), so the import dialog can warn before a slow OCR read."""
    from ..formats import pdffmt

    profile = profile or FormatProfile()
    try:
        fmt = detect_format(filename, profile)
    except ValidationError:
        return "builtin"
    if fmt not in ("pdf", "image"):
        return "builtin"
    if fmt == "image" or profile.reader == "ocr":
        return "ocr"
    if profile.reader == "builtin":
        return "builtin"
    has_text = pdffmt.has_text(data)
    if not has_text or pdffmt.picture_pages(data):
        return "ocr"
    return "builtin"


def _extract_image(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    from ..formats import ocrfmt

    return ocrfmt.extract(data, filename, profile, source_lang, fmt="image")


def _extract_pdf(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    """``auto``: the built-in reader for PDFs with a text layer; the OCR reader for scans and
    for PDFs whose pages are mostly pictures (storyboards, scans with a typed header), whose
    text the built-in reader would miss."""
    from ..formats import ocr_engine, ocrfmt, pdffmt

    if profile.reader == "ocr":
        return ocrfmt.extract(data, filename, profile, source_lang, fmt="pdf")
    if profile.reader == "builtin":
        return pdffmt.extract(data, filename, profile, source_lang)
    has_text = pdffmt.has_text(data)
    pictures = pdffmt.picture_pages(data) if has_text else []
    if not has_text or (pictures and ocr_engine.ready()):
        result = ocrfmt.extract(data, filename, profile, source_lang, fmt="pdf")
        if pictures:
            result.warnings.insert(0, f"read with OCR because page(s) {_pages(pictures)} are mostly pictures")
        return result
    result = pdffmt.extract(data, filename, profile, source_lang)
    if pictures:
        result.warnings.append(
            f"page(s) {_pages(pictures)} are mostly pictures: text inside them was not "
            "read. Check the OCR folder in Settings > Integrations and import again "
            "with the OCR reader"
        )
    return result


def _pages(numbers: Sequence[int]) -> str:
    shown = ", ".join(str(n) for n in numbers[:12])
    return shown + (f" and {len(numbers) - 12} more" if len(numbers) > 12 else "")


def render_document(
    data: bytes, profile: dict[str, Any], targets: Sequence[tuple[dict[str, Any], str]]
) -> bytes:
    """Write ``targets`` (locator, text) into a copy of the original file bytes."""
    fmt = profile.get("format")
    items = list(targets)
    if profile.get("reader") == "docling":
        raise ValidationError(
            "this document was read by LocForge's docling reader, which DayFrame does not "
            "include: import the file again to export it"
        )
    if profile.get("reader") == "ocr":
        from ..formats import ocrfmt

        return ocrfmt.render(profile, items)
    if fmt == "xlsx":
        return xlsxfmt.render(data, profile, items)
    if fmt == "csv":
        by_row = {int(loc["row"]): (loc.get("col"), text) for loc, text in items}
        return csvfmt.render(data, profile, by_row)
    if fmt == "json":
        return jsonfmt.render(data, profile, items)
    if fmt in ("txt", "md"):
        return textfmt.render(data, profile, items)
    if fmt == "docx":
        return docxfmt.render(data, profile, items)
    if fmt == "pptx":
        return pptxfmt.render(data, profile, items)
    if fmt == "html":
        return htmlfmt.render(data, profile, items)
    if fmt in ("srt", "vtt"):
        return subtitles.render(data, profile, items)
    if fmt == "po":
        return pofmt.render(data, profile, items)
    if fmt == "xliff":
        return xlifffmt.render(data, profile, items)
    if fmt in ("odt", "odp", "ods"):
        return odffmt.render(data, profile, items)
    if fmt == "pdf":
        from ..formats import pdffmt

        return pdffmt.render(data, profile, items)
    raise ValidationError(f"cannot export format {fmt!r}")
