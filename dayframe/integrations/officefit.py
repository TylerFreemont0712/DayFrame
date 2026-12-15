"""Measuring translated documents in Office for the fit run (D-139). Windows only; no Qt.

PowerPoint, Word and Excel open temporary copies through COM, lay the text out with their own
fonts and line breaking, and report sizes in points as JSON: each slide's shapes with the room
their text has and the room it needs, each Word text box (and whether its text overflows), the
lines and pages of each marked Word paragraph, and each Excel cell's width and the width or height
its text needs. The same session draws the pictures the review shows. Office never saves the
copies and never shows a window; PowerPoint is left running when the owner has it open, as for the
Exact preview (exact.py, whose runner this module shares).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from . import exact

FORMATS = exact.FORMATS
# The bookmarks the fit run puts round each translated Word paragraph in its measuring copy.
MARK = "dfK"

# Shared by the three scripts: read the job, write the answer as UTF-8 JSON.
_HEAD = r"""
$job = Get-Content -LiteralPath $jobFile -Encoding UTF8 -Raw | ConvertFrom-Json
$answer = New-Object System.Collections.ArrayList
function Save-Answer {
  $text = ConvertTo-Json -InputObject $answer -Depth 12 -Compress
  [IO.File]::WriteAllText($answerFile, $text, (New-Object Text.UTF8Encoding $false))
}
"""

POWERPOINT = r"""
$app = New-Object -ComObject PowerPoint.Application
function Measure-Frame($tf) {
  $r = $tf.TextRange
  $lines = 0
  $count = $r.Paragraphs().Count
  for ($i = 1; $i -le $count; $i++) { $lines += $r.Paragraphs($i).Lines().Count }
  @{ autosize = [int]$tf.AutoSize; wrap = [int]$tf.WordWrap; lines = $lines;
     margins = @($tf.MarginLeft, $tf.MarginTop, $tf.MarginRight, $tf.MarginBottom);
     need = @($r.BoundWidth, $r.BoundHeight); size = $r.Runs(1).Font.Size;
     spacing = $r.Paragraphs(1).ParagraphFormat.SpaceWithin }
}
function Measure-Shape($shape, $into) {
  if ($shape.Type -eq 6) {
    foreach ($member in $shape.GroupItems) { Measure-Shape $member $into }
    return
  }
  $row = @{ id = [int]$shape.Id; rect = @($shape.Left, $shape.Top, $shape.Width, $shape.Height); kind = 'other' }
  if ($shape.HasTable -eq -1) {
    $row.kind = 'table'
    $cells = New-Object System.Collections.ArrayList
    $table = $shape.Table
    for ($r = 1; $r -le $table.Rows.Count; $r++) {
      for ($c = 1; $c -le $table.Columns.Count; $c++) {
        $cell = $table.Cell($r, $c).Shape
        if ($cell.TextFrame2.HasText -eq -1) {
          $frame = Measure-Frame $cell.TextFrame2
          $frame.row = $r - 1; $frame.col = $c - 1; $frame.rect = @($cell.Left, $cell.Top, $cell.Width, $cell.Height)
          [void]$cells.Add($frame)
        }
      }
    }
    $row.cells = $cells
  } elseif ($shape.HasTextFrame -eq -1 -and $shape.TextFrame2.HasText -eq -1) {
    $row.kind = 'text'
    $tf = $shape.TextFrame2
    $autosize = [int]$tf.AutoSize
    # A shape that shrinks its text keeps the scale saved with the file; measure it at full size.
    if ($autosize -eq 2) { $tf.AutoSize = 0 }
    $row.frame = Measure-Frame $tf
    $row.frame.autosize = $autosize
  } elseif ($shape.HasTextFrame -eq -1 -and ($shape.Type -eq 14 -or ($shape.Fill.Visible -eq 0 -and $shape.Line.Visible -eq 0))) {
    # An empty placeholder or an invisible empty box: nothing is drawn there.
    $row.kind = 'empty'
  }
  [void]$into.Add($row)
}
try {
  foreach ($file in $job) {
    $deck = $app.Presentations.Open($file.path, 0, 0, 0)
    try {
      $w = $deck.PageSetup.SlideWidth
      $h = $deck.PageSetup.SlideHeight
      # Pictures first: measuring switches off a shape's shrinking.
      foreach ($picture in $file.pictures) {
        $deck.Slides.Item([int]$picture.slide).Export($picture.path, 'PNG', $width, [int]($width * $h / $w))
      }
      $slides = New-Object System.Collections.ArrayList
      if ($file.measure) {
        $numbers = if ($file.slides) { $file.slides } else { 1..$deck.Slides.Count }
        foreach ($n in $numbers) {
          $shapes = New-Object System.Collections.ArrayList
          foreach ($shape in $deck.Slides.Item([int]$n).Shapes) { Measure-Shape $shape $shapes }
          [void]$slides.Add(@{ number = [int]$n; shapes = $shapes })
        }
      }
      [void]$answer.Add(@{ size = @($w, $h); count = $deck.Slides.Count; slides = $slides })
    } finally {
      $deck.Close()
    }
  }
  Save-Answer
} finally {
  if ($app.Presentations.Count -eq 0) { $app.Quit() }
}
"""

WORD = r"""
$app = New-Object -ComObject Word.Application
$app.Visible = $false
$app.DisplayAlerts = 0
try {
  foreach ($file in $job) {
    $doc = $app.Documents.Open($file.path, $false, $true, $false)
    try {
      # Pictures first: measuring lets overflowing boxes grow.
      foreach ($picture in $file.pictures) {
        $doc.ExportAsFixedFormat($picture.path, 17, $false, 0, 3, [int]$picture.page, [int]$picture.page)
      }
      $pages = [int]$doc.ComputeStatistics(2)
      $marks = New-Object System.Collections.ArrayList
      $boxes = New-Object System.Collections.ArrayList
      if ($file.measure) {
        foreach ($story in $doc.StoryRanges) {
          $range = $story
          while ($range -ne $null) {
            foreach ($bm in $range.Bookmarks) {
              if (-not $bm.Name.StartsWith($mark)) { continue }
              $r = $bm.Range
              $row = @{ name = $bm.Name; story = [int]$r.StoryType; page = [int]$r.Information(3);
                        lines = [int]$r.ComputeStatistics(1); size = $r.Font.Size; table = $false }
              if ($r.Information(12)) {
                $cell = $r.Cells.Item(1)
                $row.table = $true
                $row.rule = [int]$cell.HeightRule
                $row.cell = @($cell.Width, $cell.Height)
                $row.spacing = $r.ParagraphFormat.LineSpacing
              }
              [void]$marks.Add($row)
            }
            $range = $range.NextStoryRange
          }
        }
        foreach ($shape in $doc.Shapes) {
          $tf = $shape.TextFrame
          if (-not $tf.HasText) { continue }
          $names = @($tf.TextRange.Bookmarks | ForEach-Object { $_.Name } | Where-Object { $_.StartsWith($mark) })
          if (-not $names) { continue }
          $row = @{ name = $shape.Name; rect = @($shape.Left, $shape.Top, $shape.Width, $shape.Height);
                    margins = @($tf.MarginLeft, $tf.MarginTop, $tf.MarginRight, $tf.MarginBottom);
                    over = [bool]$tf.Overflowing; autosize = [int]$tf.AutoSize; marks = $names; size = $tf.TextRange.Font.Size }
          if ($row.over) {
            # The copy is never saved: let the box grow to its text to learn the height it needs.
            $tf.AutoSize = -1
            $row.need = $shape.Height
          }
          [void]$boxes.Add($row)
        }
      }
      [void]$answer.Add(@{ pages = $pages; marks = $marks; boxes = $boxes })
    } finally {
      $doc.Close(0)
    }
  }
  Save-Answer
} finally {
  $app.Quit()
}
"""

EXCEL = r"""
$app = New-Object -ComObject Excel.Application
$app.Visible = $false
$app.DisplayAlerts = $false
$app.ScreenUpdating = $false
$scratchBook = $app.Workbooks.Add()
$scratch = $scratchBook.Worksheets.Item(1)
try {
  foreach ($file in $job) {
    $book = $app.Workbooks.Open($file.path, 0, $true)
    try {
      $cells = New-Object System.Collections.ArrayList
      foreach ($want in $file.cells) {
        $sheet = $book.Worksheets.Item([string]$want.sheet)
        $c = $sheet.Cells.Item([int]$want.row, [int]$want.col)
        $area = $c.MergeArea
        $next = $sheet.Cells.Item([int]$want.row, $area.Column + $area.Columns.Count)
        $row = @{ sheet = [string]$want.sheet; row = [int]$want.row; col = [int]$want.col;
                  room = @($area.Width, $area.Height); wrap = [bool]$c.WrapText; shrink = [bool]$c.ShrinkToFit;
                  size = $c.Font.Size; chars = $c.ColumnWidth; width = $c.Width; free = ([string]$next.Formula -eq '') }
        # The text alone in a scratch cell with the same font: its width on one line, then its
        # height when wrapped at the cell's width.
        $t = $scratch.Cells.Item(1, 1)
        $t.Clear()
        $t.Font.Name = $c.Font.Name
        $t.Font.Size = $c.Font.Size
        $t.Font.Bold = $c.Font.Bold
        $t.Value2 = $c.Value2
        $t.WrapText = $false
        [void]$scratch.Columns.Item(1).AutoFit()
        $row.one = $t.Width
        $scratch.Columns.Item(1).ColumnWidth = [Math]::Max(0.5, [Math]::Min(255, $c.ColumnWidth * $area.Width / [Math]::Max(1, $c.Width)))
        $t.WrapText = $true
        [void]$scratch.Rows.Item(1).AutoFit()
        $row.wrapped = $t.Height
        [void]$cells.Add($row)
      }
      foreach ($picture in $file.pictures) {
        $sheet = $book.Worksheets.Item([string]$picture.sheet)
        $first = [Math]::Max(1, [int]$picture.row - 3)
        $area = $sheet.Range($sheet.Cells.Item($first, 1), $sheet.Cells.Item([int]$picture.row + 3, [int]$picture.col + 1))
        $sheet.PageSetup.PrintArea = $area.Address()
        $sheet.PageSetup.Zoom = $false
        $sheet.PageSetup.FitToPagesWide = 1
        $sheet.PageSetup.FitToPagesTall = 1
        $sheet.PageSetup.PrintGridlines = $true
        $sheet.PageSetup.PrintHeadings = $true
        $sheet.ExportAsFixedFormat(0, $picture.path)
      }
      [void]$answer.Add(@{ cells = $cells })
    } finally {
      $book.Close($false)
    }
  }
  Save-Answer
} finally {
  $scratchBook.Close($false)
  $app.Quit()
}
"""

SCRIPTS = {"pptx": POWERPOINT, "docx": WORD, "xlsx": EXCEL}


def available(fmt):
    return exact.available(fmt)


def run(fmt, files):
    """Measure and draw ``files`` in one Office session. Each file is a dict: ``data`` (the
    document's bytes) and, by format, ``measure`` and ``slides`` (PowerPoint), ``measure``
    (Word) or ``cells`` [(sheet, row, col), 1-based] (Excel), with ``pictures``: slide numbers,
    page numbers or (sheet, row, col) cells to draw. Returns one answer per file, each with
    ``pictures`` as PNG bytes in the order asked."""
    if not available(fmt):
        raise exact.ExactError("Fitting needs Windows with %s." % FORMATS.get(fmt, "Office"))
    with tempfile.TemporaryDirectory(prefix="dayframe-fit-") as folder:
        folder = Path(folder)
        job, drawn = [], []
        for n, file in enumerate(files):
            path = folder / ("doc%d.%s" % (n, fmt))
            path.write_bytes(file["data"])
            entry = {"path": str(path), "measure": bool(file.get("measure", True)), "pictures": []}
            outs = []
            for k, where in enumerate(file.get("pictures") or ()):
                out = folder / ("doc%d-%d.%s" % (n, k, "png" if fmt == "pptx" else "pdf"))
                outs.append(out)
                if fmt == "pptx":
                    entry["pictures"].append({"slide": int(where), "path": str(out)})
                elif fmt == "docx":
                    entry["pictures"].append({"page": int(where), "path": str(out)})
                else:
                    sheet, row, col = where
                    entry["pictures"].append(
                        {"sheet": str(sheet), "row": int(row), "col": int(col), "path": str(out)}
                    )
            if fmt == "pptx":
                entry["slides"] = [int(s) for s in file.get("slides") or ()]
            if fmt == "xlsx":
                entry["cells"] = [
                    {"sheet": str(s), "row": int(r), "col": int(c)} for s, r, c in file.get("cells") or ()
                ]
            job.append(entry)
            drawn.append(outs)
        job_file, answer_file = folder / "job.json", folder / "answer.json"
        job_file.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        values = {"jobFile": job_file, "answerFile": answer_file, "width": exact.WIDTH, "mark": MARK}
        header = "$ErrorActionPreference = 'Stop'\n" + "".join(
            "$%s = %s\n" % (k, v if isinstance(v, int) else exact._literal(v)) for k, v in values.items()
        )
        exact._run(header + _HEAD + SCRIPTS[fmt], FORMATS[fmt])
        if not answer_file.exists():
            raise exact.ExactError("%s did not measure the document." % FORMATS[fmt])
        answers = json.loads(answer_file.read_text(encoding="utf-8-sig"))
        if isinstance(answers, dict):  # PowerShell writes a one-item list as the item
            answers = [answers]
        for answer, outs in zip(answers, drawn):
            pictures = []
            for out in outs:
                if not out.exists():
                    pictures.append(None)
                elif fmt == "pptx":
                    pictures.append(out.read_bytes())
                else:
                    pictures.append(exact._pdf_picture(out.read_bytes(), crop=fmt == "xlsx"))
            answer["pictures"] = pictures
        return answers
