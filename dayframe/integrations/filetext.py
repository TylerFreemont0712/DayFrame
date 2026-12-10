"""Readable text from the files kept on tickets, for the Assistant (D-109).

Callers pass the file's name and bytes, or for an Office file a path: its text parts are read
from the archive on disk, so slides heavy with pictures and video can be any size. Nothing here
touches Qt or the Store. Office files are read straight from their XML, PDFs with pypdf, and plain text in the usual encodings. Images
are not text: the Assistant shows them to a model that reads images instead.
"""

from __future__ import annotations

import html
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path, PurePath

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
}
TEXT_SUFFIXES = {
    ".txt", ".text", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".ini",
    ".cfg", ".conf", ".toml", ".log", ".py", ".js", ".ts", ".css", ".sql", ".sh", ".ps1", ".bat",
    ".srt", ".vtt", ".xliff", ".xlf", ".sdlxliff", ".mqxliff", ".tmx", ".po", ".pot", ".properties",
    ".resx", ".strings", ".html", ".htm", ".eml",
}  # fmt: skip
OFFICE_SUFFIXES = {".docx", ".docm", ".dotx", ".pptx", ".pptm", ".xlsx", ".xlsm", ".odt", ".odp", ".ods"}
# The most text taken from one file; a file this long is read in pieces anyway.
MAX_TEXT = 2_000_000
MARKUP = {".html", ".htm", ".xml", ".xliff", ".xlf", ".sdlxliff", ".mqxliff", ".tmx", ".resx"}

TAGS = re.compile(r"<[^>]+>")
SCRIPTS = re.compile(r"(?is)<(script|style)\b.*?</\1>")
WORD_BREAKS = re.compile(r"<w:(br|cr)\b[^>]*/>|</w:p>")
SLIDE_BREAKS = re.compile(r"<a:br\b[^>]*/>|</a:p>")
OPEN_BREAKS = re.compile(r"<text:line-break\b[^>]*/>|</text:(p|h)>")
TABS = re.compile(r"<w:tab\b[^>]*/>|<text:tab\b[^>]*/>")
NUMBERED = re.compile(r"(\d+)\.xml$")
BLANK_RUNS = re.compile(r"\n{3,}")
SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CELL_REF = re.compile(r"([A-Z]+)")
MAX_COLUMNS = 60
# The largest text part (a slide, sheet or document body, unpacked) taken from an Office file.
MAX_PART = 64 << 20


class Unreadable(ValueError):
    """The file has no text DayFrame can read; the message says why."""


def suffix_of(name):
    return PurePath(name or "").suffix.lower()


def kind_of(name, media_type=""):
    """ "image", "text", "pdf", "office" or "" for a file DayFrame cannot read."""
    suffix = suffix_of(name)
    media_type = (media_type or "").lower()
    if suffix in IMAGE_TYPES or (media_type.startswith("image/") and suffix != ".svg"):
        return "image"
    if suffix == ".pdf" or media_type == "application/pdf":
        return "pdf"
    if suffix in OFFICE_SUFFIXES:
        return "office"
    if suffix in TEXT_SUFFIXES or media_type.startswith("text/") or media_type == "application/json":
        return "text"
    return ""


def image_type(name, media_type=""):
    """The image's media type, from its name first."""
    return IMAGE_TYPES.get(suffix_of(name)) or (media_type if (media_type or "").startswith("image/") else "")


def extract(name, data, media_type=""):
    """The text of a file, tidied for reading. Raises Unreadable for images, unknown formats and
    files whose text cannot be found."""
    kind = kind_of(name, media_type)
    suffix = suffix_of(name)
    if kind == "image":
        raise Unreadable("This is an image; it has no text to read.")
    if kind == "pdf":
        text = pdf_text(data)
    elif kind == "office":
        text = office_text(suffix, data)
    elif kind == "text":
        text = decode(data)
        if suffix in MARKUP:
            text = html.unescape(TAGS.sub(" ", SCRIPTS.sub("", text)))
            text = "\n".join(line.strip() for line in text.splitlines())
    else:
        raise Unreadable("DayFrame cannot read " + (suffix or "this kind of") + " files.")
    text = BLANK_RUNS.sub("\n\n", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not text:
        raise Unreadable(
            "No text was found in this file"
            + (" (a scanned PDF has only pictures of its pages)." if kind == "pdf" else ".")
        )
    return text[:MAX_TEXT]


def decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def pdf_text(data):
    return join_pages(pdf_pages(data))


def pdf_pages(data):
    """The text of each page of a PDF, "" for a page without any (a scanned picture). Pages
    after MAX_TEXT characters are left out."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise Unreadable("Reading PDFs needs the pypdf package, which is not installed.") from None
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable("This PDF is protected by a password.")
        pages, total = [], 0
        for page in reader.pages:
            try:
                text = (page.extract_text() or "").strip()
            except Exception:  # noqa: BLE001 - one broken page should not hide the rest
                text = ""
            pages.append(text)
            total += len(text)
            if total > MAX_TEXT:
                break
    except Unreadable:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf raises many kinds of errors for damaged files
        raise Unreadable("This PDF could not be read: " + str(exc)) from None
    return pages


def join_pages(pages, labels=None):
    """Pages of text, each under a heading; labels ({page number: words}) add to a heading."""
    labels = labels or {}
    return "\n\n".join(
        "--- Page %d%s ---\n%s" % (number, " (" + labels[number] + ")" if number in labels else "", text)
        for number, text in enumerate(pages, 1)
        if text
    )


def office_text(suffix, data):
    """The text of an Office file given as bytes or as a path. Only its XML parts are read, so
    pictures and media inside it are never unpacked."""
    try:
        with zipfile.ZipFile(data if isinstance(data, Path) else io.BytesIO(data)) as archive:
            names = archive.namelist()
            if any(i.file_size > MAX_PART for i in archive.infolist() if i.filename.endswith(".xml")):
                raise Unreadable("A text part of this file is too large to read (over 64 MB unpacked).")

            def read(part):
                return archive.read(part).decode("utf-8", "replace")

            if suffix in (".xlsx", ".xlsm"):
                return sheet_text(archive, names)
            if suffix in (".pptx", ".pptm"):
                return slide_text(read, names)
            if suffix in (".docx", ".docm", ".dotx"):
                parts = ["word/document.xml"] + sorted(
                    n for n in names if n in ("word/footnotes.xml", "word/endnotes.xml", "word/comments.xml")
                )
                return "\n\n".join(markup_text(read(p), WORD_BREAKS) for p in parts if p in names)
            return markup_text(read("content.xml"), OPEN_BREAKS) if "content.xml" in names else ""
    except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError) as exc:
        raise Unreadable("This file could not be opened: " + str(exc)) from None


def markup_text(xml, breaks):
    xml = TABS.sub("\t", xml)
    return html.unescape(TAGS.sub("", breaks.sub("\n", xml)))


def numbered(names, pattern):
    found = [n for n in names if re.fullmatch(pattern, n)]
    return sorted(found, key=lambda n: int(NUMBERED.search(n).group(1)))


def slide_text(read, names):
    slides = []
    for number, part in enumerate(numbered(names, r"ppt/slides/slide\d+\.xml"), 1):
        text = markup_text(read(part), SLIDE_BREAKS).strip()
        notes = "ppt/notesSlides/notesSlide" + NUMBERED.search(part).group(1) + ".xml"
        if notes in names:
            said = markup_text(read(notes), SLIDE_BREAKS).strip()
            if said:
                text += "\nNotes: " + said
        slides.append("--- Slide %d ---\n%s" % (number, text))
    return "\n\n".join(slides)


def column_index(reference):
    letters = CELL_REF.match(reference or "")
    if not letters:
        return None
    index = 0
    for letter in letters.group(1):
        index = index * 26 + ord(letter) - 64
    return index - 1


def sheet_text(archive, names):
    """Every worksheet as tab-separated rows under its name."""
    shared = []
    if "xl/sharedStrings.xml" in names:
        root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        shared = [
            "".join(t.text or "" for t in item.iter(SHEET_NS + "t")) for item in root.iter(SHEET_NS + "si")
        ]
    sheets = []
    try:
        targets = {
            rel.get("Id"): "xl/" + rel.get("Target", "").lstrip("/").removeprefix("xl/")
            for rel in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels")).iter(
                PACKAGE_NS + "Relationship"
            )
        }
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        sheets = [
            (sheet.get("name", ""), targets.get(sheet.get(REL_NS + "id"), ""))
            for sheet in workbook.iter(SHEET_NS + "sheet")
        ]
    except KeyError:
        pass
    if not sheets or not all(part in names for _, part in sheets):
        sheets = [("", part) for part in numbered(names, r"xl/worksheets/sheet\d+\.xml")]
    out, total = [], 0
    for number, (name, part) in enumerate(sheets, 1):
        rows = []
        for row in ET.fromstring(archive.read(part)).iter(SHEET_NS + "row"):
            cells = {}
            for position, cell in enumerate(row.iter(SHEET_NS + "c")):
                index = column_index(cell.get("r"))
                index = position if index is None else index
                if index >= MAX_COLUMNS:
                    continue
                kind = cell.get("t", "")
                value = cell.find(SHEET_NS + "v")
                text = value.text if value is not None and value.text else ""
                if kind == "s" and text.isdigit() and int(text) < len(shared):
                    text = shared[int(text)]
                elif kind == "inlineStr":
                    text = "".join(t.text or "" for t in cell.iter(SHEET_NS + "t"))
                elif kind == "b":
                    text = "TRUE" if text == "1" else "FALSE"
                if text:
                    cells[index] = text.replace("\t", " ").replace("\n", " ")
            if cells:
                rows.append("\t".join(cells.get(i, "") for i in range(max(cells) + 1)))
                total += len(rows[-1])
            if total > MAX_TEXT:
                break
        out.append("--- Sheet %d%s ---\n%s" % (number, ": " + name if name else "", "\n".join(rows)))
        if total > MAX_TEXT:
            break
    return "\n\n".join(out)
