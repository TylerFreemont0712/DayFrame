"""Pictures of PDF pages, for scanned PDFs whose pages have no text (D-115).

Pages are drawn with PDFium through pypdfium2 (BSD-3-Clause and Apache-2.0) and saved as PNG
here with zlib, so neither Pillow nor Qt is needed. The pictures go to a model that reads images
(view_image) or to OCR (integrations/ocr.py); everything stays on this computer.
"""

from __future__ import annotations

import struct
import zlib

from . import filetext as F

DPI = 150
# The longest side of a page picture for a model; OCR reads better from larger pictures.
MODEL_SIDE = 1600
OCR_SIDE = 3000
# A page with fewer characters of text than this is taken for a scanned picture.
SCANNED_BELOW = 20


def available():
    try:
        import pypdfium2  # noqa: F401
    except ImportError:
        return False
    return True


def _pdfium():
    try:
        import pypdfium2 as pdfium
    except ImportError:
        raise F.Unreadable("Showing PDF pages needs the pypdfium2 package, which is not installed.") from None
    return pdfium


def _open(data):
    pdfium = _pdfium()
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if "password" in str(exc).casefold():
            raise F.Unreadable("This PDF is protected by a password.") from None
        raise F.Unreadable("This PDF could not be opened: " + str(exc)) from None


def page_count(data):
    document = _open(data)
    try:
        return len(document)
    finally:
        document.close()


def scanned(page_texts):
    """The page numbers (from 1) whose text is too short to be anything but a picture."""
    return [n for n, text in enumerate(page_texts, 1) if len((text or "").strip()) < SCANNED_BELOW]


def render(data, number, longest=MODEL_SIDE, dpi=DPI):
    """A PNG of page number (from 1), drawn at dpi and made smaller when its longest side would
    pass longest pixels."""
    document = _open(data)
    try:
        if not 1 <= number <= len(document):
            raise F.Unreadable("This PDF has %d page%s." % (len(document), "" if len(document) == 1 else "s"))
        page = document[number - 1]
        try:
            width, height = page.get_size()
            scale = min(dpi / 72, longest / max(width, height, 1))
            bitmap = page.render(scale=scale, rev_byteorder=True)
            try:
                return encode_png(
                    bytes(bitmap.buffer), bitmap.width, bitmap.height, bitmap.stride, bitmap.n_channels
                )
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()


def encode_png(buffer, width, height, stride, channels):
    """A PNG from rows of 8-bit grey (1 channel), RGB (3) or RGBX (4, the fourth byte dropped)."""
    if channels not in (1, 3, 4):
        raise ValueError("Unsupported picture format.")
    if channels == 4:
        rgb = bytearray(width * height * 3)
        packed = b"".join(buffer[y * stride : y * stride + width * 4] for y in range(height))
        for offset in range(3):
            rgb[offset::3] = packed[offset::4]
        buffer, stride, channels = bytes(rgb), width * 3, 3
    row = width * channels
    raw = b"".join(b"\x00" + buffer[y * stride : y * stride + row] for y in range(height))

    def chunk(kind, body):
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 0 if channels == 1 else 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
