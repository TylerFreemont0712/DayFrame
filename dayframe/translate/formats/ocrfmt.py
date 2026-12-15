"""The OCR reader: scans, images and storyboards read by next-ocr.

Each page (a PDF page, an image, a frame of a multi-page TIFF) is rendered to a PNG and
read by :mod:`dayframe.translate.formats.ocr_engine` with one of two prompts:

- **document**: the page as Markdown (headings, lists, tables, paragraphs), every piece of
  text included: captions, stamps, handwriting, text inside pictures, headers and footers.
- **storyboard**: one tagged line per item (``CUT:``, ``TIME:``, ``ACTION:``, ``DIALOGUE
  speaker:``, ``SFX:``, ``TEXT:``, ``NOTE:``), so dialogue keeps its speaker and every line
  knows its cut. ``auto`` picks it from the file name (コンテ, storyboard…) or from the
  first page's column headings (カット, 画面, 内容, セリフ, 秒…).

Production shorthand (SE, OFF, T.U., 引き, 口パク, 3+12…) is kept as written and explained in
the segment's notes. ``[?]`` marks what the model could not read; such lines say so in their
notes. When a classic OCR engine is installed as the second reader (DayFrame uses Windows OCR),
every page is also read by it, and lines the two readers disagree on are marked "check against
the page": a guard against a language model filling in text that is not there.

The outline (what was read) is stored in the document version's profile, so export, a Word
document like the other scan readers', never runs the model again.
"""

from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final, Literal

from ..errors import ValidationError
from ..formats import ocr_engine
from ..formats.base import ExtractResult, FormatProfile
from ..formats.pdffmt import OutItem, split_marker, write_docx
from ..formats.prose import (
    Block,
    apply_block,
    profile_extras,
    resolve_segmentation,
    segments_from_blocks,
    target_lang_of,
)

Mode = Literal["auto", "document", "storyboard"]
#: Bump when a prompt or the parser changes, so cached readings are not reused.
PROMPT_VERSION: Final = 3
#: Longest side of a page image sent to the model, in pixels.
MAX_SIDE: Final = 2560
#: Small images (screenshots, cropped UI) are enlarged to at least this longest side.
MIN_SIDE: Final = 1400
_CACHE: OrderedDict[tuple[str, str, int], dict[str, Any]] = OrderedDict()
_PROGRESS: ContextVar[Callable[[str], None] | None] = ContextVar("ocr_progress", default=None)


@contextmanager
def reporting(callback: Callable[[str], None]) -> Iterator[None]:
    """Send page-by-page progress messages to ``callback`` while inside the block."""
    token = _PROGRESS.set(callback)
    try:
        yield
    finally:
        _PROGRESS.reset(token)


def _say(message: str) -> None:
    callback = _PROGRESS.get()
    if callback is not None:
        callback(message)


# ---------------------------------------------------------------------------------- pages
@dataclass(frozen=True, slots=True)
class Page:
    number: int
    png: bytes
    width: int
    height: int


def _prepare(image: Any, max_side: int) -> Any:
    """Upright, RGB on white, between MIN_SIDE and ``max_side`` on its longest side."""
    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "P", "PA"):
        image = image.convert("RGBA")
        canvas = Image.new("RGB", image.size, "white")  # transparent text on white, not black
        canvas.paste(image, mask=image.getchannel("A"))
        image = canvas
    elif image.mode != "RGB":
        image = image.convert("RGB")
    longest = max(image.size)
    if longest > max_side:
        scale = max_side / longest
    elif longest < MIN_SIDE:
        scale = min(MIN_SIDE / longest, 3.0)
    else:
        scale = 1.0
    if scale != 1.0:
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image = image.resize(size, Image.Resampling.LANCZOS)
    return image


def _png(image: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=False)
    return out.getvalue()


def pages_of(
    data: bytes, fmt: str, *, max_side: int = MAX_SIDE, only: Sequence[int] | None = None
) -> list[Page]:
    """The pages of a PDF or an image file (every frame of a multi-page TIFF), 1-based."""
    wanted = set(only) if only else None
    pages: list[Page] = []
    if fmt == "pdf":
        import pypdfium2 as pdfium

        try:
            pdf = pdfium.PdfDocument(data)
        except Exception as exc:
            raise ValidationError(f"could not open the PDF: {exc}") from exc
        try:
            for index in range(len(pdf)):
                if wanted is not None and index + 1 not in wanted:
                    continue
                page = pdf[index]
                width, height = page.get_size()  # points
                scale = min(max_side / max(width, height, 1.0), 300 / 72)
                image = page.render(scale=max(scale, 1.0)).to_pil()
                image = _prepare(image, max_side)
                pages.append(Page(index + 1, _png(image), image.width, image.height))
        finally:
            pdf.close()
        return pages
    from PIL import Image, ImageSequence, UnidentifiedImageError

    try:
        source = Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError) as exc:
        raise ValidationError(f"could not open the image: {exc}") from exc
    frames = ImageSequence.Iterator(source) if (source.format or "").upper() == "TIFF" else iter([source])
    for index, frame in enumerate(frames, start=1):
        if wanted is not None and index not in wanted:
            continue
        image = _prepare(frame.copy(), max_side)
        pages.append(Page(index, _png(image), image.width, image.height))
    return pages


# -------------------------------------------------------------------------------- prompts
DOCUMENT_PROMPT: Final = """\
Transcribe all of the text on this page exactly as written.

Rules:
- Keep the original language and spelling. Never translate, summarise, correct, explain or \
add anything.
- Follow the natural reading order. Japanese vertical text is read in columns from right \
to left.
- Include every piece of text: titles, small print, captions, labels, stamps, handwritten \
notes, margin notes, text inside pictures and diagrams, page headers and footers.
- Format the result as Markdown: # for headings, "- " for list items, Markdown tables for \
tables (one row per line), and a blank line between paragraphs.
- Write [?] in place of any character you cannot read.
- If the page has no text at all, write only: (no text)
- When you have transcribed everything, write END-OF-PAGE on a line of its own."""

STORYBOARD_PROMPT: Final = """\
This page is a storyboard (絵コンテ), a script or a comic page: numbered cuts or panels \
with pictures, action notes, dialogue and timing. Transcribe every piece of text on it \
exactly as written, one item per line, each line starting with one of these tags:

CUT: the cut, panel or shot number as written
TIME: the duration or timing as written (for example 3+12 or 4秒)
ACTION: action, stage directions and camera instructions (ト書き, 内容)
DIALOGUE <speaker>: a spoken line; use DIALOGUE ?: when no speaker is shown
SFX: sound effects and onomatopoeia
TEXT: text drawn inside the picture (signs, screens, captions, titles)
NOTE: handwritten notes, margin notes, corrections and comments
OTHER: any other text (page headers, scene numbers, titles, page numbers)

Rules:
- Begin with OTHER lines for the page's title, episode, scene and page number, if any.
- Go cut by cut in reading order, and write a CUT line whenever a new cut or panel begins.
- Keep the original language. Keep abbreviations and shorthand exactly as written (SE, \
BGM, OFF, M, N, PAN, T.U., T.B., F.I., F.O., O.L. and so on). Never translate, summarise \
or explain.
- One spoken line per DIALOGUE line. A name written before the line (also ナレ, N, M, \
MO) is the speaker: write it after DIALOGUE, with any mark such as (OFF) or (M), and \
leave it out of the line itself.
- Write [?] in place of any character you cannot read.
- If the page has no text at all, write only: (no text)
- When you have transcribed everything, write END-OF-PAGE on a line of its own."""

_STORYBOARD_NAMES: Final = re.compile(
    r"(?i)(絵コンテ|コンテ|storyboard|story[ _-]?board|ストーリーボード|ボード|"
    r"(^|[^a-z])sb([^a-z]|$)|(^|[^a-z])conte([^a-z]|$))"
)
_STORYBOARD_HEADINGS: Final = (
    re.compile(r"(?i)カット|\bcut\b|\bc\s?#|\bshot\b|\bpanel\b|コマ"),
    re.compile(r"(?i)画面|\bpicture\b|\bframe\b|\bimage\b|絵"),
    re.compile(r"(?i)内容|ト書き|\baction\b|演出|\bdirection\b"),
    re.compile(r"(?i)セリフ|台詞|せりふ|\bdialog(ue)?\b|\bline\b|\bvoice\b"),
    re.compile(r"(?i)秒|\btime\b|尺|\bsec\b|タイム"),
)


def looks_like_storyboard_name(filename: str) -> bool:
    return bool(_STORYBOARD_NAMES.search(filename))


def looks_like_storyboard_text(text: str) -> bool:
    """Whether a page read as a document has a storyboard's column headings."""
    head = text[:1500]
    return sum(1 for pattern in _STORYBOARD_HEADINGS if pattern.search(head)) >= 3


# -------------------------------------------------------------------------------- parsing
_FENCE: Final = re.compile(r"^```[a-zA-Z]*\s*$")
_HEADING: Final = re.compile(r"^(#{1,6})\s+(.*)$")
_TABLE_SEP: Final = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$")
_EMPH: Final = re.compile(r"(\*\*|__)(.+?)\1")
_IMAGE: Final = re.compile(r"^!\[[^\]]*\]\([^)]*\)$")
_BR: Final = re.compile(r"<br\s*/?>", re.IGNORECASE)
_NO_TEXT: Final = re.compile(r"^\(?\s*no text\s*\)?\.?$", re.IGNORECASE)
_CJK: Final = re.compile(r"[　-ヿ㐀-鿿豈-﫿＀-￯]")
ILLEGIBLE: Final = "[?]"


def _clean_line(text: str) -> str:
    text = _BR.sub("\n", text)
    text = _EMPH.sub(r"\2", text)
    return text.strip()


def _join(lines: Sequence[str]) -> str:
    """Lines of one paragraph: Japanese runs on without a space, other text with one."""
    out = ""
    for line in lines:
        if not out:
            out = line
        elif _CJK.match(out[-1]) and _CJK.match(line[0]):
            out += line
        elif out.endswith("-") and len(out) > 1 and out[-2].isalpha():
            out = out[:-1] + line  # a word hyphenated at the line end
        else:
            out += " " + line
    return out


def collapse_repeats(lines: list[str]) -> tuple[list[str], int]:
    """Drop runs of the same line repeated more than twice (a model stuck in a loop)."""
    out: list[str] = []
    dropped = 0
    run = 0
    for line in lines:
        if out and line.strip() and line == out[-1]:
            run += 1
            if run >= 2:
                dropped += 1
                continue
        else:
            run = 0
        out.append(line)
    return out, dropped


def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    cells = re.split(r"(?<!\\)\|", body)
    return [_clean_line(c.replace("\\|", "|")) for c in cells]


def _html_tables(text: str) -> tuple[str, list[list[list[str]]]]:
    """HTML ``<table>`` blocks (some pages come back that way) → rows; text keeps a
    placeholder line ``\\x00T<n>`` where each table was."""
    tables: list[list[list[str]]] = []

    def take(match: re.Match[str]) -> str:
        from lxml import html as lhtml

        try:
            node = lhtml.fragment_fromstring(match.group(0))
        except Exception:
            return match.group(0)
        rows = [
            [_clean_line(" ".join(cell.itertext())) for cell in row.xpath("./th|./td")]
            for row in node.iter("tr")
        ]
        tables.append([r for r in rows if r])
        return f"\n\x00T{len(tables) - 1}\n"

    return re.sub(r"(?is)<table\b.*?</table>", take, text), tables


def parse_markdown(text: str, page: int) -> list[dict[str, Any]]:
    """A page read in document mode → outline entries."""
    text, html_tables = _html_tables(text)
    lines = [ln.rstrip() for ln in text.split("\n") if not _FENCE.match(ln.strip())]
    lines, _ = collapse_repeats(lines)
    entries: list[dict[str, Any]] = []
    para: list[str] = []
    table: list[list[str]] = []

    def flush_para() -> None:
        if para:
            joined = _join(para)
            if joined and not _NO_TEXT.match(joined):
                marker, rest = split_marker(joined)
                if marker and rest and marker[0] in "・•●○◦■□▪▫◆◇‣∙":
                    entries.append(
                        {"kind": "list_item", "text": rest.strip(), "page": page, "marker": marker}
                    )
                else:
                    entries.append({"kind": "body", "text": joined, "page": page})
            para.clear()

    def flush_table() -> None:
        if table:
            width = max(len(r) for r in table)
            rows = [r + [""] * (width - len(r)) for r in table]
            entries.append({"kind": "table", "page": page, "rows": rows})
            table.clear()

    for raw in lines:
        line = raw.strip()
        if line.startswith("\x00T"):
            flush_para()
            flush_table()
            rows = html_tables[int(line[2:])]
            if rows:
                width = max(len(r) for r in rows)
                entries.append(
                    {"kind": "table", "page": page, "rows": [r + [""] * (width - len(r)) for r in rows]}
                )
            continue
        if line.startswith("|") and line.count("|") >= 2:
            flush_para()
            if not _TABLE_SEP.match(line):
                table.append(_split_row(line))
            continue
        flush_table()
        if not line or _IMAGE.match(line) or line in ("---", "***", "___"):
            flush_para()
            continue
        heading = _HEADING.match(line)
        if heading:
            flush_para()
            body = _clean_line(heading.group(2)).strip("# ")
            if body:
                entries.append(
                    {"kind": "heading", "text": body, "page": page, "level": min(3, len(heading.group(1)))}
                )
            continue
        bullet = re.match(r"^([-*+])\s+(.*)$", line)
        numbered = re.match(r"^(\d{1,3}[.)])\s+(.*)$", line)
        if bullet or numbered:
            flush_para()
            match = bullet or numbered
            assert match is not None
            body = _clean_line(match.group(2))
            if body:
                marker = "・" if bullet else match.group(1)
                entries.append({"kind": "list_item", "text": body, "page": page, "marker": marker})
            continue
        para.append(_clean_line(line))
    flush_para()
    flush_table()
    return entries


_TAG: Final = re.compile(
    r"^\s*(?:[-*]\s*)?(CUT|TIME|ACTION|DIALOGUE|SFX|TEXT|NOTE|OTHER)\b\s*([^:：]*)[:：]\s?(.*)$",
    re.IGNORECASE,
)
_ROLE_KIND: Final = {
    "ACTION": "action",
    "SFX": "sfx",
    "TEXT": "picture_text",
    "NOTE": "note",
    "OTHER": "body",
}
_NARRATOR: Final = re.compile(r"^(N|NA|Na|ナレ|ナレーション|ナレーター|narrat(or|ion))$", re.IGNORECASE)
_SPEAKER_MARK: Final = re.compile(r"\s*[（(]\s*([A-Za-z.]{1,4}|心|声|オフ|モノ)\s*[)）]\s*$")
_QUOTED: Final = re.compile(r"^[「『](.*)[」』]$", re.DOTALL)


def parse_storyboard(text: str, page: int) -> list[dict[str, Any]]:
    """A page read in storyboard mode → outline entries carrying cut, time and speaker."""
    lines = [ln.strip() for ln in text.split("\n") if not _FENCE.match(ln.strip())]
    lines, _ = collapse_repeats(lines)
    entries: list[dict[str, Any]] = []
    cut: str | None = None
    time: str | None = None
    for line in lines:
        if not line or _NO_TEXT.match(line):
            continue
        tagged = _TAG.match(line)
        if tagged is None:  # an untagged line: keep it, as plain text of the current cut
            entries.append(_entry("body", _clean_line(line), page, cut, time))
            continue
        tag, extra, body = tagged.group(1).upper(), tagged.group(2).strip(), _clean_line(tagged.group(3))
        if tag == "CUT":
            cut, time = (body or extra or None), None
            continue
        if tag == "TIME":
            time = body or None
            for entry in reversed(entries):  # the time belongs to the whole cut
                if entry.get("cut") != cut:
                    break
                entry["time"] = time
            continue
        if not body:
            continue
        if tag == "DIALOGUE":
            speaker = extra.strip() or None
            mark = None
            if speaker:
                found = _SPEAKER_MARK.search(speaker)
                if found:
                    mark = found.group(1)
                    speaker = speaker[: found.start()].strip() or None
            if speaker in ("?", "？", "-"):
                speaker = None
            quoted = _QUOTED.match(body)
            if quoted and "「" not in quoted.group(1) and "『" not in quoted.group(1):
                body = quoted.group(1).strip()
            kind = "narration" if speaker and _NARRATOR.match(speaker) else "dialogue"
            entry = _entry(kind, body, page, cut, time)
            if speaker:
                entry["speaker"] = speaker
            if mark:
                entry["mark"] = mark
            entries.append(entry)
            continue
        entries.append(_entry(_ROLE_KIND[tag], body, page, cut, time))
    return entries


def _entry(kind: str, text: str, page: int, cut: str | None, time: str | None) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": kind, "text": text, "page": page}
    if cut:
        entry["cut"] = cut
    if time:
        entry["time"] = time
    return entry


# ------------------------------------------------------------------------------ shorthand
#: Storyboard and production shorthand → what it means, for translators' notes.
SHORTHAND: Final[tuple[tuple[str, str], ...]] = (
    (r"(?<![A-Za-z])SE(?![A-Za-z])", "SE = sound effect"),
    (r"(?<![A-Za-z])BGM(?![A-Za-z])", "BGM = background music"),
    (r"(?<![A-Za-z])(OFF|ＯＦＦ|オフ)(?![A-Za-z])", "OFF = voice off-screen (speaker not in the frame)"),
    (r"(?<![A-Za-z])ON(?![A-Za-z])", "ON = voice on-screen"),
    (r"[（(]\s*(M|MO|モノ)\s*[)）]", "(M) = monologue, inner voice"),
    (r"[（(]\s*心\s*[)）]", "(心) = inner thought"),
    (r"[（(]\s*(N|NA)\s*[)）]|(?<![A-Za-z])NA(?![A-Za-z])", "N/NA = narration"),
    (r"(?<![A-Za-z])V\.?O\.?(?![A-Za-z])", "V.O. = voice-over"),
    (
        r"(?<![A-Za-z])(Q\.?)?T\.?U\.?(?![A-Za-z])",
        "T.U. = track up (camera moves in); Q.T.U. = quick track up",
    ),
    (r"(?<![A-Za-z])(Q\.?)?T\.?B\.?(?![A-Za-z])", "T.B. = track back (camera moves out)"),
    (r"(?<![A-Za-z])PAN(?![A-Za-z])", "PAN = camera pan"),
    (r"(?<![A-Za-z])(FIX|Fix)(?![A-Za-z])", "FIX = fixed camera"),
    (r"(?<![A-Za-z])F\.?I\.?(?![A-Za-z])", "F.I. = fade in"),
    (r"(?<![A-Za-z])F\.?O\.?(?![A-Za-z])", "F.O. = fade out"),
    (r"(?<![A-Za-z])W\.?I\.?(?![A-Za-z])", "W.I. = white in (fade from white)"),
    (r"(?<![A-Za-z])W\.?O\.?(?![A-Za-z])", "W.O. = white out (fade to white)"),
    (r"(?<![A-Za-z])O\.?L\.?(?![A-Za-z])", "O.L. = overlap (cross-dissolve)"),
    (r"(?<![A-Za-z])C\.?I\.?(?![A-Za-z])|カットイン", "C.I. / カットイン = cut-in (inserted close shot)"),
    (
        r"(?<![A-Za-z])(FR\.?\s?IN|FRAME\s?IN)(?![A-Za-z])|フレームイン|フレイン",
        "FR.IN = frame in (enters the shot)",
    ),
    (
        r"(?<![A-Za-z])(FR\.?\s?OUT|FRAME\s?OUT)(?![A-Za-z])|フレームアウト|フレアウ",
        "FR.OUT = frame out (leaves the shot)",
    ),
    (r"(?<![A-Za-z])BG(?![A-Za-z])", "BG = background art"),
    (r"(?<![A-Za-z])BOOK(?![A-Za-z])", "BOOK = background overlay layer"),
    (r"(?<![A-Za-z])S\.?L\.?(?![A-Za-z])|スライド", "SL = slide (layer slides across)"),
    (r"(?<![A-Za-z])(UP|ＵＰ)(?![A-Za-z])|アップ", "UP / アップ = close-up"),
    (r"ロング", "ロング = long shot"),
    (r"引き", "引き = wide shot / pull back"),
    (r"寄り", "寄り = closer shot / push in"),
    (r"ナメ", "ナメ = framed past a foreground object (over-the-shoulder)"),
    (r"同ポ", "同ポ = same framing as an earlier cut"),
    (r"兼用", "兼用 = reused cut / shared drawing"),
    (r"止め", "止め = hold (still frame)"),
    (r"口パク", "口パク = mouth flaps (lip animation)"),
    (r"目パチ", "目パチ = blink animation"),
    (r"(画面)?ブレ", "ブレ = camera shake"),
    (r"ト書き", "ト書き = stage direction"),
    (r"〃", "〃 = ditto (same as above)"),
    (r"(?<![\d+])\d{1,3}\+\d{1,2}(?![\d+])", "N+M timing = N seconds M frames (24 fps)"),
)
_SHORTHAND_RE: Final = tuple((re.compile(p), meaning) for p, meaning in SHORTHAND)


def shorthand_in(text: str) -> list[str]:
    """Explanations of the production shorthand found in ``text``, in table order."""
    folded = unicodedata.normalize("NFKC", text)
    return [meaning for pattern, meaning in _SHORTHAND_RE if pattern.search(text) or pattern.search(folded)]


# ----------------------------------------------------------------------- cross-check
#: The second, classic OCR engine: (name, read), where read(png bytes) returns its text or None.
_SECOND: list[tuple[str, Callable[[bytes], str | None]]] = []


def set_second_reader(read: Callable[[bytes], str | None] | None, name: str = "") -> None:
    """Install (or, with None, remove) the engine that cross-checks the model's reading.
    It lives outside this package (DayFrame's integrations), so the reader stays Qt-free and
    free of Windows calls."""
    _SECOND.clear()
    if read is not None:
        _SECOND.append((name, read))


def crosscheck_available() -> bool:
    """Whether a second reader is installed."""
    return bool(_SECOND)


def second_reader_name() -> str:
    return _SECOND[0][0] if _SECOND else ""


def _second_reading(png: bytes) -> str | None:
    if not _SECOND:
        return None
    try:
        return _SECOND[0][1](png)
    except Exception:  # noqa: BLE001 - the check is a help, never a reason to fail an import
        return None


_SKIP: Final = re.compile(r"[\s\W_]+", re.UNICODE)


def agreement(text: str, reference: str) -> int:
    """0-100: how much of ``text`` the second reader also saw (fuzzy, order-tolerant)."""
    from rapidfuzz import fuzz

    probe = _SKIP.sub("", unicodedata.normalize("NFKC", text)).replace("?", "")
    ref = _SKIP.sub("", unicodedata.normalize("NFKC", reference))
    if not probe or not ref:
        return 0
    return round(fuzz.partial_ratio(probe, ref)) if len(probe) <= len(ref) else round(fuzz.ratio(probe, ref))


#: Below this agreement (and long enough to judge), a line is marked "check".
CHECK_BELOW: Final = 55
_CHECK_MIN_CHARS: Final = 4


def _mark_disagreements(entries: list[dict[str, Any]], reference: str) -> int:
    marked = 0
    for entry in entries:
        texts = (
            [c for row in entry["rows"] for c in row] if entry["kind"] == "table" else [entry.get("text", "")]
        )
        scores = [agreement(t, reference) for t in texts if len(_SKIP.sub("", t)) >= _CHECK_MIN_CHARS]
        if not scores:
            continue
        score = min(scores)
        entry["agreement"] = score
        if score < CHECK_BELOW:
            marked += 1
    return marked


# ---------------------------------------------------------------------------- reading
def read_outline(
    data: bytes,
    filename: str,
    fmt: str,
    *,
    mode: Mode = "auto",
    crosscheck: bool = True,
    only: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Read every page (or the ``only`` ones):
    ``{"mode", "pages", "entries", "warnings", "crosscheck"}``."""
    ocr_engine.require()
    digest = hashlib.sha256(data).hexdigest()
    wanted = ",".join(str(n) for n in sorted(set(only))) if only else "*"
    key = (digest, f"{mode}:{int(crosscheck)}:{PROMPT_VERSION}:{wanted}:{filename}", MAX_SIDE)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    pages = pages_of(data, fmt, only=only)
    if not pages:
        raise ValidationError(f"{filename} has no pages to read")
    resolved: Literal["document", "storyboard"] = (
        "storyboard"
        if mode == "storyboard" or (mode == "auto" and looks_like_storyboard_name(filename))
        else "document"
    )
    check = crosscheck and crosscheck_available()
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    checked = 0
    for page in pages:
        _say(f"reading page {page.number} of {len(pages)} ({resolved})")
        reading = _read(page, resolved)
        if (
            mode == "auto"
            and resolved == "document"
            and page.number == pages[0].number
            and looks_like_storyboard_text(reading.text)
        ):
            resolved = "storyboard"
            _say("this looks like a storyboard: reading it cut by cut")
            reading = _read(page, resolved)
        found = (
            parse_storyboard(reading.text, page.number)
            if resolved == "storyboard"
            else parse_markdown(reading.text, page.number)
        )
        _, repeats = collapse_repeats(reading.text.split("\n"))
        if repeats:
            warnings.append(
                f"page {page.number}: the model repeated a line {repeats} "
                "time(s); the repeats were dropped, check the page"
            )
        if reading.truncated:
            warnings.append(
                f"page {page.number}: the page has more text than one reading holds; the end may be missing"
            )
        if check:
            reference = _second_reading(page.png)
            if reference is not None:
                checked += 1
                marked = _mark_disagreements(found, reference)
                if marked:
                    warnings.append(
                        f"page {page.number}: {marked} line(s) to check against "
                        "the page (the two OCR readers disagree)"
                    )
        entries.extend(found)
        _say(f"page {page.number} done in {reading.seconds:.0f} s: {len(found)} item(s)")
    unreadable = sum(1 for e in entries if ILLEGIBLE in _entry_text(e))
    if unreadable:
        warnings.append(f"{unreadable} item(s) contain [?] where the text could not be read")
    outline = {
        "mode": resolved,
        "pages": len(pages),
        "entries": entries,
        "warnings": warnings,
        "crosscheck": checked > 0,
    }
    _CACHE[key] = outline
    while len(_CACHE) > 4:
        _CACHE.popitem(last=False)
    return outline


def _entry_text(entry: dict[str, Any]) -> str:
    if entry["kind"] == "table":
        return " ".join(c for row in entry["rows"] for c in row)
    return str(entry.get("text", ""))


def _read(page: Page, mode: str) -> ocr_engine.Reading:
    prompt = STORYBOARD_PROMPT if mode == "storyboard" else DOCUMENT_PROMPT
    return ocr_engine.read_image(page.png, prompt)


# ------------------------------------------------------------------------- blocks, export
_ROLE_NAMES: Final = {
    "dialogue": "dialogue",
    "narration": "narration",
    "action": "action",
    "sfx": "sound effect",
    "picture_text": "text in the picture",
    "note": "handwritten / margin note",
}


def _notes(entry: dict[str, Any], mode: str, text: str) -> str:
    parts: list[str] = []
    where = f"page {entry.get('page', 1)}"
    if entry.get("cut"):
        where += f", cut {entry['cut']}"
    if entry.get("time"):
        where += f" ({entry['time']})"
    role = _ROLE_NAMES.get(str(entry.get("kind")))
    label = "Storyboard" if mode == "storyboard" else "OCR"
    parts.append(f"{label} {where}" + (f": {role}" if role else ""))
    if entry.get("mark"):
        parts.append(f"speaker mark ({entry['mark']})")
    found = shorthand_in(" ".join(filter(None, [text, str(entry.get("mark") or "")])))
    if found:
        parts.append("; ".join(found))
    if ILLEGIBLE in text:
        parts.append("[?] = could not be read; check the page")
    score = entry.get("agreement")
    if isinstance(score, int) and score < CHECK_BELOW:
        parts.append(
            f"check against the page: the second OCR reader saw this differently ({score}% agreement)"
        )
    return ". ".join(parts)


def blocks_of(outline: dict[str, Any]) -> list[Block]:
    mode = str(outline.get("mode") or "document")
    blocks: list[Block] = []
    counters: Counter[int] = Counter()
    tables = 0
    for n, entry in enumerate(outline.get("entries") or []):
        page = int(entry.get("page") or 1)
        if entry["kind"] == "table":
            tables += 1
            for r, row in enumerate(entry["rows"], start=1):
                for c, text in enumerate(row, start=1):
                    key = f"p{page}.t{tables}.r{r}c{c}"
                    blocks.append(
                        Block(
                            key,
                            text,
                            {"page": page, "block": key, "item": n},
                            "table_cell",
                            notes=_notes(entry, mode, text),
                        )
                    )
            continue
        counters[page] += 1
        key = f"p{page}.b{counters[page]}"
        text = str(entry["text"])
        extra = {"speaker": entry["speaker"]} if entry.get("speaker") else {}
        blocks.append(
            Block(
                key,
                text,
                {"page": page, "block": key, "item": n},
                str(entry["kind"]),
                notes=_notes(entry, mode, text),
                extra=extra,
            )
        )
    return blocks


def extract(
    data: bytes, filename: str, profile: FormatProfile, source_lang: str, *, fmt: str
) -> ExtractResult:
    outline = read_outline(data, filename, fmt, mode=profile.ocr_mode)
    segmentation = resolve_segmentation(profile.segmentation)
    if outline["mode"] == "storyboard" and profile.segmentation == "auto":
        segmentation = "paragraph"  # a spoken line stays one line
    segments = segments_from_blocks(blocks_of(outline), source_lang, segmentation)
    resolved = profile.to_dict()
    resolved.update(
        {
            "format": fmt,
            "source_lang": source_lang,
            "export_format": "docx",
            "reader": "ocr",
            "reader_version": ocr_engine.version(),
            "ocr_mode": outline["mode"],
            "ocr_prompt_version": PROMPT_VERSION,
            "ocr_crosscheck": outline["crosscheck"],
            "outline": outline["entries"],
            **profile_extras(segmentation),
        }
    )
    warnings = list(outline["warnings"])
    if not segments:
        warnings.append("the OCR reader found no text in the source language")
    return ExtractResult(fmt, segments, resolved, None, warnings)  # type: ignore[arg-type]


_LABELS: Final = {
    "en": ("Cut", "Time", "Type", "Speaker", "Original", "Translation", "Page"),
    "ja": ("カット", "秒数", "種別", "話者", "原文", "訳文", "ページ"),
}
_KIND_LABELS: Final = {
    "en": {
        "dialogue": "Dialogue",
        "narration": "Narration",
        "action": "Action",
        "sfx": "SFX",
        "picture_text": "On-screen text",
        "note": "Note",
        "body": "Text",
    },
    "ja": {
        "dialogue": "セリフ",
        "narration": "ナレーション",
        "action": "ト書き",
        "sfx": "SE・擬音",
        "picture_text": "画面内文字",
        "note": "メモ",
        "body": "その他",
    },
}


def render(profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    """A Word document: the document as read (document mode), or, for a storyboard, one
    bilingual table per page (cut, time, type, speaker, original, translation)."""
    entries: list[dict[str, Any]] = list(profile.get("outline") or [])
    outline = {"mode": profile.get("ocr_mode") or "document", "entries": entries}
    target_lang = target_lang_of(profile)
    by_block: dict[str, list[tuple[int, int, str]]] = {}
    for loc, text in targets:
        if "block" in loc:
            by_block.setdefault(str(loc["block"]), []).append(
                (int(loc.get("start", -1)), int(loc.get("end", -1)), text)
            )
    blocks = blocks_of(outline)
    texts = {b.key: apply_block(b.text, by_block.get(b.key, []), target_lang) for b in blocks}
    if outline["mode"] == "storyboard":
        return write_docx(_storyboard_items(blocks, entries, texts, by_block, target_lang), target_lang)
    items: list[OutItem] = []
    counters: Counter[int] = Counter()
    tables = 0
    page = 1
    for entry in entries:
        entry_page = int(entry.get("page") or 1)
        if entry_page != page:
            items.append(OutItem("page_break"))
            page = entry_page
        if entry["kind"] == "table":
            tables += 1
            rows = [
                [texts.get(f"p{entry_page}.t{tables}.r{r}c{c}", "") for c in range(1, len(row) + 1)]
                for r, row in enumerate(entry["rows"], start=1)
            ]
            items.append(OutItem("table", rows=rows))
            continue
        counters[entry_page] += 1
        kind = entry["kind"] if entry["kind"] in ("heading", "list_item", "caption") else "body"
        items.append(
            OutItem(
                kind,
                texts.get(f"p{entry_page}.b{counters[entry_page]}", ""),
                int(entry.get("level") or 0),
                entry.get("marker"),
            )
        )
    return write_docx(items, target_lang)


def _storyboard_items(
    blocks: list[Block],
    entries: list[dict[str, Any]],
    texts: dict[str, str],
    by_block: dict[str, list[tuple[int, int, str]]],
    target_lang: str,
) -> list[OutItem]:
    labels = _LABELS.get(target_lang, _LABELS["en"])
    kinds = _KIND_LABELS.get(target_lang, _KIND_LABELS["en"])
    items: list[OutItem] = []
    rows: list[list[str]] = []
    page = 0
    for block in blocks:
        entry = entries[int(block.ref["item"])]
        if int(block.ref["page"]) != page:
            if rows:
                items.append(OutItem("table", rows=rows))
                items.append(OutItem("page_break"))
            page = int(block.ref["page"])
            items.append(OutItem("heading", f"{labels[6]} {page}", 2))
            rows = [list(labels[:6])]
        translated = texts[block.key] if block.key in by_block else ""
        speaker = str(entry.get("speaker") or "")
        if entry.get("mark"):
            speaker = f"{speaker} ({entry['mark']})".strip()
        rows.append(
            [
                str(entry.get("cut") or ""),
                str(entry.get("time") or ""),
                kinds.get(str(entry["kind"]), str(entry["kind"])),
                speaker,
                block.text,
                translated,
            ]
        )
    if rows:
        items.append(OutItem("table", rows=rows))
    return items


def to_markdown(entries: Sequence[dict[str, Any]], mode: str) -> str:
    """What was read, as Markdown for people: tables as tables, storyboards cut by cut,
    lines to check marked with ⚠."""
    out: list[str] = []
    page = None
    cut: object = None
    for entry in entries:
        if entry.get("page") != page:
            page = entry.get("page")
            cut = None
            out.append(f"\n<!-- page {page} -->\n")
        score = entry.get("agreement")
        flag = " ⚠" if isinstance(score, int) and score < CHECK_BELOW else ""
        kind = entry["kind"]
        if kind == "table":
            rows = entry["rows"]
            out.append("| " + " | ".join(c.replace("|", "\\|") for c in rows[0]) + " |" + flag)
            out.append("|" + "---|" * len(rows[0]))
            out.extend("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |" for row in rows[1:])
            out.append("")
            continue
        text = str(entry.get("text", "")).replace("\n", " ")
        if mode == "storyboard" and entry.get("cut") != cut:
            cut = entry.get("cut")
            if cut:
                time = f" ({entry['time']})" if entry.get("time") else ""
                out.append(f"\n### CUT {cut}{time}")
        if kind == "heading":
            out.append("#" * int(entry.get("level") or 1) + f" {text}{flag}")
        elif kind == "list_item":
            out.append(f"- {text}{flag}")
        elif kind in ("dialogue", "narration"):
            who = entry.get("speaker") or "?"
            mark = f" ({entry['mark']})" if entry.get("mark") else ""
            out.append(f"- **{who}{mark}**: {text}{flag}")
        elif kind in _ROLE_NAMES:
            out.append(f"- [{_ROLE_NAMES[kind]}] {text}{flag}")
        else:
            out.append(f"{text}{flag}\n")
    return "\n".join(out).strip() + "\n"


__all__ = [
    "DOCUMENT_PROMPT",
    "MAX_SIDE",
    "PROMPT_VERSION",
    "SHORTHAND",
    "STORYBOARD_PROMPT",
    "Page",
    "agreement",
    "blocks_of",
    "collapse_repeats",
    "crosscheck_available",
    "extract",
    "looks_like_storyboard_name",
    "looks_like_storyboard_text",
    "pages_of",
    "parse_markdown",
    "parse_storyboard",
    "read_outline",
    "render",
    "reporting",
    "shorthand_in",
    "to_markdown",
]
