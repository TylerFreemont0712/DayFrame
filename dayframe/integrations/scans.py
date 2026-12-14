"""Scans and pictures in Translate (D-133). No Qt.

next-ocr reads them: a Qwen3-VL 8B model run by llama.cpp from a folder on this computer, by
default E:\\LLM\\ocr beside the local AI (Settings > Integrations > Translation changes it).
Windows OCR reads each page a second time, and lines where the two disagree are flagged to check
against the page. next-ocr and the local AI's model do not both fit on the graphics card, so the
models LLMLauncher has in memory are unloaded while next-ocr reads and loaded again after.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from ..translate.formats import ocr_engine, ocrfmt
from . import llm
from . import ocr as OCR

DEFAULT_FOLDER = ocr_engine.DEFAULT_HOME
CHECK_NAME = "Windows OCR"
# How long to wait for LLMLauncher to free the graphics card before next-ocr starts anyway.
UNLOAD_WAIT = 20.0


def setup(folder="", check=True):
    """Point next-ocr at its folder ("" = the default) and install Windows OCR as the reader
    that checks it. Called on the GUI thread before an import starts; both are module state."""
    ocr_engine.configure(folder or None)
    if check and sys.platform == "win32":
        ocrfmt.set_second_reader(windows_page, CHECK_NAME)
    else:
        ocrfmt.set_second_reader(None)


def windows_page(png):
    """One page read by Windows OCR; a failure means no check for that page, never a failed import."""
    return OCR.Reader(CHECK_NAME).read([png])[0]


def ready():
    return ocr_engine.ready()


def describe():
    """One line for Settings about next-ocr in the folder now configured."""
    s = ocr_engine.status()
    if s["ready"]:
        where = "on the graphics card" if s["runtime_variant"] == "cuda" else "on the processor"
        line = "next-ocr is ready in %s and runs %s." % (s["home"], where)
    else:
        missing = [] if s["runtime_ready"] else ["the llama.cpp runtime"]
        if not s["models_ready"]:
            missing.append("the model")
        line = "next-ocr is not ready in %s (%s missing)." % (s["home"], " and ".join(missing))
    if ocrfmt.crosscheck_available():
        line += " %s checks each page." % ocrfmt.second_reader_name()
    return line


def needs_ocr(path):
    """Whether importing this file runs next-ocr (pictures, and PDFs without a text layer)."""
    from ..translate.formats.registry import planned_reader

    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return planned_reader(data, path.name, None) == "ocr"


def missing_message():
    return (
        "next-ocr is not in %s. Move its models and runtime folders there, or choose its folder in "
        "Settings > Integrations > Translation." % ocr_engine.home()
    )


class ModelAside:
    """Unloads the models LLMLauncher's router has in memory while next-ocr reads, and loads them
    again after. A server that is not running, or a single model llama-server cannot unload, is
    left as it is: next-ocr then shares the card and runs slower."""

    def __init__(self, client, wait=UNLOAD_WAIT):
        self.client = client
        self.wait = wait
        self.models = []

    def __enter__(self):
        try:
            status = self.client.status()
        except llm.LocalModelError:
            return self
        loaded = [m for m, state in status["states"].items() if state == "loaded"]
        for model in loaded:
            try:
                self.client.unload_model(model)
                self.models.append(model)
            except llm.LocalModelError:
                pass
        deadline = time.monotonic() + self.wait
        while self.models and time.monotonic() < deadline:
            try:
                states = self.client.status()["states"]
            except llm.LocalModelError:
                break
            if not any(states.get(m) == "loaded" for m in self.models):
                break
            time.sleep(0.5)
        return self

    def __exit__(self, *_exc):
        for model in self.models:
            try:
                self.client.load_model(model)
            except llm.LocalModelError:
                pass
        return False
