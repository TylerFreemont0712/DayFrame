"""The Exact preview (D-135): the document with a line's text written in, drawn by PowerPoint,
Word or Excel themselves through COM, so fonts, autofit and line breaking are Office's own.
Windows only; runs in a worker through PowerShell, as the Outlook import does. No Qt.

PowerPoint exports the line's slide as a picture. Word exports the page the text is on as PDF and
Excel a few rows around the cell; PDFium draws that page. Office opens a temporary copy read-only
and never shows a window. PowerPoint has one process per user, so when the owner has it open the
copy is opened there and closed again, and PowerPoint is left running.
"""

from __future__ import annotations

import base64
import io
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FORMATS = {"pptx": "PowerPoint", "docx": "Word", "xlsx": "Excel"}
TIMEOUT = 180
# The picture's width in pixels.
WIDTH = 1600

POWERPOINT = r"""
$app = New-Object -ComObject PowerPoint.Application
$deck = $app.Presentations.Open($source, -1, 0, 0)
try {
  $slide = $deck.Slides.Item($slideNumber)
  $height = [int]($width * $deck.PageSetup.SlideHeight / $deck.PageSetup.SlideWidth)
  $slide.Export($picture, 'PNG', $width, $height)
} finally {
  $deck.Close()
  if ($app.Presentations.Count -eq 0) { $app.Quit() }
}
"""

WORD = r"""
$app = New-Object -ComObject Word.Application
$app.Visible = $false
$app.DisplayAlerts = 0
$doc = $app.Documents.Open($source, $false, $true, $false)
try {
  $needle = (Get-Content -LiteralPath $needleFile -Encoding UTF8 -Raw).Trim()
  $page = 1
  if ($needle) {
    foreach ($story in $doc.StoryRanges) {
      $range = $story.Duplicate
      $find = $range.Find
      $find.ClearFormatting()
      if ($find.Execute($needle)) { $page = $range.Information(3); break }
    }
  }
  # 17: PDF; 3: from page to page.
  $doc.ExportAsFixedFormat($pdf, 17, $false, 0, 3, $page, $page)
} finally {
  $doc.Close(0)
  $app.Quit()
}
"""

EXCEL = r"""
$app = New-Object -ComObject Excel.Application
$app.Visible = $false
$app.DisplayAlerts = $false
$book = $app.Workbooks.Open($source, 0, $true)
try {
  $sheet = $book.Worksheets.Item($sheetName)
  $first = [Math]::Max(1, $row - 3)
  $last = $row + 3
  $area = $sheet.Range($sheet.Cells.Item($first, 1), $sheet.Cells.Item($last, $column + 1))
  $sheet.PageSetup.PrintArea = $area.Address()
  $sheet.PageSetup.Zoom = $false
  $sheet.PageSetup.FitToPagesWide = 1
  $sheet.PageSetup.FitToPagesTall = 1
  $sheet.PageSetup.PrintGridlines = $true
  $sheet.PageSetup.PrintHeadings = $true
  $sheet.ExportAsFixedFormat(0, $pdf)
} finally {
  $book.Close($false)
  $app.Quit()
}
"""


class ExactError(ValueError):
    pass


def available(fmt):
    return fmt in FORMATS and sys.platform == "win32" and bool(shutil.which("powershell"))


def _literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def picture(data, fmt, locator, needle=""):
    """PNG bytes of where the line lands in ``data`` (the document with the text written in)."""
    if not available(fmt):
        raise ExactError("The Exact preview needs Windows with %s." % FORMATS.get(fmt, "Office"))
    with tempfile.TemporaryDirectory(prefix="dayframe-exact-") as folder:
        folder = Path(folder)
        source = folder / ("line." + fmt)
        source.write_bytes(data)
        out_png, out_pdf = folder / "line.png", folder / "line.pdf"
        values = {"source": source, "picture": out_png, "pdf": out_pdf}
        if fmt == "pptx":
            values.update(slideNumber=int(locator["slide"]), width=WIDTH)
            script = POWERPOINT
        elif fmt == "docx":
            needle_file = folder / "needle.txt"
            # Word's Find reads ^ as a code and takes at most 255 characters.
            first = next((ln for ln in needle.splitlines() if ln.strip()), "")
            needle_file.write_text(first.strip()[:60].replace("^", "^^"), encoding="utf-8")
            values["needleFile"] = needle_file
            script = WORD
        else:
            values.update(sheetName=str(locator["sheet"]), row=int(locator["row"]) + 1)
            column = locator.get("col")
            values["column"] = int(column if column is not None else locator.get("source_col") or 0) + 2
            script = EXCEL
        header = "$ErrorActionPreference = 'Stop'\n" + "".join(
            "$%s = %s\n" % (k, v if isinstance(v, int) else _literal(v)) for k, v in values.items()
        )
        _run(header + script, FORMATS[fmt])
        if out_png.exists():
            return out_png.read_bytes()
        if out_pdf.exists():
            return _pdf_picture(out_pdf.read_bytes(), crop=fmt == "xlsx")
    raise ExactError("%s did not draw the page." % FORMATS[fmt])


def _run(script, app):
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT,
            **flags,
        )
    except subprocess.TimeoutExpired:
        raise ExactError("%s did not answer within %d seconds." % (app, TIMEOUT)) from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise ExactError("%s could not be started: %s" % (app, exc)) from None
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        reason = next((ln for ln in detail if ln.strip() and not ln.startswith(("At line", "+", " "))), "")
        raise ExactError("%s could not draw the page%s" % (app, (": " + reason) if reason else "."))


def _pdf_picture(pdf, crop=False):
    import pypdfium2 as pdfium
    from PIL import ImageOps

    document = pdfium.PdfDocument(pdf)
    try:
        page = document[0]
        scale = WIDTH / page.get_width()
        image = page.render(scale=min(scale, 4)).to_pil().convert("RGB")
    finally:
        document.close()
    if crop:
        bounds = ImageOps.invert(image).getbbox()
        if bounds:
            left, top, right, bottom = bounds
            image = image.crop((max(0, left - 12), max(0, top - 12), right + 12, bottom + 12))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
