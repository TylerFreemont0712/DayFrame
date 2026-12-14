"""Text from pictures of pages, with an OCR engine already on this computer (D-115).

Tesseract is used when it is installed (it reads Japanese with its jpn data); otherwise Windows'
own OCR (Windows 10 and 11, in the languages Windows has installed) through PowerShell. Nothing
is downloaded and nothing leaves the computer. Calls are slow (about a second a page), so they
run off the GUI thread. No Qt.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TIMEOUT = 180
PAGE_BREAK = "\f"
# Windows OCR returns Japanese with a space between characters; these are taken out.
CJK = r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]"
CJK_SPACE = re.compile(r"(?<=%s) (?=%s)" % (CJK, CJK))
TESSERACT_PLACES = (
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe",
)
# Reads each picture named after it and prints its lines, pages split by form feeds.
WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$type) {
  $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
  $task.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 3 }
$first = $true
foreach ($path in $paths) {
  if (-not $first) { [Console]::Out.Write("`f") }
  $first = $false
  $file = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
  $stream = Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Wait-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $result = Wait-Op ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  foreach ($line in $result.Lines) { [Console]::Out.WriteLine($line.Text) }
  $stream.Dispose()
}
"""


class OcrError(ValueError):
    pass


def _hidden():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def tesseract():
    found = shutil.which("tesseract")
    if found:
        return found
    return next((str(p) for p in TESSERACT_PLACES if p.is_file()), "")


class Reader:
    """Reads pictures with the first engine this computer has; engine() names it, or ""."""

    def __init__(self, engine=None):
        # engine="Windows OCR" skips the search, for Translate's check of next-ocr (D-133).
        self._engine = engine
        self._languages = ""

    def engine(self):
        if self._engine is None:
            self._engine = ""
            program = tesseract()
            if program:
                self._engine = "Tesseract"
                self._languages = self._tesseract_languages(program)
            elif sys.platform == "win32" and shutil.which("powershell"):
                self._engine = "Windows OCR"
        return self._engine

    def _tesseract_languages(self, program):
        try:
            listed = subprocess.run(
                [program, "--list-langs"], capture_output=True, text=True, timeout=30, **_hidden()
            ).stdout.split()
        except (OSError, subprocess.SubprocessError):
            return "eng"
        wanted = [lang for lang in ("jpn", "eng") if lang in listed]
        return "+".join(wanted) or "eng"

    def read(self, pictures):
        """The text of each PNG picture, in order."""
        if not pictures:
            return []
        engine = self.engine()
        if not engine:
            raise OcrError("No OCR engine was found on this computer.")
        with tempfile.TemporaryDirectory(prefix="dayframe-ocr-") as folder:
            paths = []
            for index, data in enumerate(pictures):
                path = Path(folder) / ("page-%03d.png" % index)
                path.write_bytes(data)
                paths.append(str(path))
            if engine == "Tesseract":
                return [self._tesseract(path) for path in paths]
            return self._windows(paths)

    def _tesseract(self, path):
        try:
            done = subprocess.run(
                [tesseract(), path, "stdout", "-l", self._languages or "eng"],
                capture_output=True,
                timeout=TIMEOUT,
                **_hidden(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise OcrError("Tesseract could not read the page: " + str(exc)) from None
        if done.returncode:
            raise OcrError("Tesseract could not read the page.")
        return tidy(done.stdout.decode("utf-8", "replace"))

    def _windows(self, paths):
        names = ",".join("'" + p.replace("'", "''") + "'" for p in paths)
        script = "$paths = @(" + names + ")\n" + WINDOWS_SCRIPT
        command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        try:
            done = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                capture_output=True,
                timeout=TIMEOUT,
                **_hidden(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise OcrError("Windows OCR could not read the pages: " + str(exc)) from None
        if done.returncode == 3:
            raise OcrError("Windows OCR has no language installed for this user.")
        if done.returncode:
            raise OcrError("Windows OCR could not read the pages.")
        pages = done.stdout.decode("utf-8", "replace").split(PAGE_BREAK)
        return [tidy(p) for p in (pages + [""] * len(paths))[: len(paths)]]


def tidy(text):
    lines = (CJK_SPACE.sub("", " ".join(line.split())) for line in text.replace("\r", "").splitlines())
    return "\n".join(line for line in lines if line).strip()
