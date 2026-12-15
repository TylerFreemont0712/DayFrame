"""The next-ocr engine: a local vision-language OCR model run by llama.cpp.

`next-ocr <https://huggingface.co/thelamapi/next-ocr>`_ (Apache-2.0) is a Qwen3-VL 8B model
tuned for OCR in 30+ languages, Japanese included. It reads what classic OCR misses:
handwriting, vertical text, storyboards, stylised lettering, dense tables. DayFrame runs its
GGUF weights (Q8_0, near-lossless) with a pinned llama.cpp build, on the GPU when there is
one, as a short-lived child process per page: no server, no network, no Python ML stack.

The files live in one folder, by default ``E:\\LLM\\ocr`` beside the local AI's llama.cpp
(Settings > Integrations changes it; :func:`configure` sets it)::

    ocr/models/next-ocr/          next-ocr-q8_0.gguf, mmproj-next-ocr-F16.gguf, README.md
    ocr/runtime/llama.cpp-<tag>/  llama-mtmd-cli.exe and its DLLs, .variant (cuda or cpu)

DayFrame never downloads them. The model is greedy-decoded (temperature 0, fixed seed), so a
page gives the same text each time on the same machine. What it read is stored with the
document version, so export never runs the model again.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ..errors import ValidationError

DEFAULT_HOME: Final = r"E:\LLM\ocr"
MODEL_NAME: Final = "next-ocr"
MODEL_REPO: Final = "thelamapi/next-ocr"
#: The model repository commit the files below come from.
MODEL_REVISION: Final = "32609fe40837888675b173d293f6cca6dc6484e3"
MODEL_FILE: Final = "next-ocr-q8_0.gguf"
MMPROJ_FILE: Final = "mmproj-next-ocr-F16.gguf"
#: name -> (size in bytes, sha256); README.md (the model card and licence) is not pinned.
MODEL_FILES: Final[dict[str, tuple[int, str]]] = {
    MMPROJ_FILE: (1159029824, "ca524100ebf825c9a870db1c580d03879e0da0ab2541697e2458e64891cf9d38"),
    MODEL_FILE: (8709515840, "eda0525142197b2a808315c060c3b59d4c8e22751ad5224634f645a4be24ff3a"),
}
RUNTIME_TAG: Final = "b13132"
CLI_NAME: Final = "llama-mtmd-cli.exe" if os.name == "nt" else "llama-mtmd-cli"
SYSTEM_PROMPT: Final = "You are Next-OCR, an helpful AI assistant trained by Lamapi."

Progress = Callable[[str], None]


# ------------------------------------------------------------------------------ locations
_home: list[Path] = []


def configure(folder: str | Path | None) -> None:
    """Use ``folder`` for the model and runtime (None or empty: the default)."""
    _home.clear()
    if folder:
        _home.append(Path(folder))


def home() -> Path:
    return _home[0] if _home else Path(DEFAULT_HOME)


def models_dir() -> Path:
    return home() / "models" / MODEL_NAME


def runtime_dir() -> Path:
    return home() / "runtime" / f"llama.cpp-{RUNTIME_TAG}"


def cli_path() -> Path:
    return runtime_dir() / CLI_NAME


# --------------------------------------------------------------------------------- status
def runtime_ready() -> bool:
    return cli_path().is_file()


def runtime_variant() -> str | None:
    """``cuda`` or ``cpu`` (the runtime folder's ``.variant`` file), or None."""
    marker = runtime_dir() / ".variant"
    if not marker.is_file():
        return None
    return marker.read_text(encoding="utf-8").strip() or None


def models_ready() -> bool:
    folder = models_dir()
    return all(
        (folder / name).is_file() and (folder / name).stat().st_size == size
        for name, (size, _sha) in MODEL_FILES.items()
    )


def ready() -> bool:
    return runtime_ready() and models_ready()


def version() -> str:
    """What reads the pages, for the document profile: model commit and runtime build."""
    return f"{MODEL_NAME}@{MODEL_REVISION[:7]} q8_0, llama.cpp {RUNTIME_TAG}"


def status() -> dict[str, Any]:
    return {
        "name": "ocr",
        "model": MODEL_REPO,
        "home": str(home()),
        "runtime_ready": runtime_ready(),
        "runtime_variant": runtime_variant(),
        "models_ready": models_ready(),
        "ready": ready(),
        "version": version(),
    }


def require() -> None:
    if not ready():
        missing = [] if runtime_ready() else ["the llama.cpp runtime"]
        if not models_ready():
            missing.append("the next-ocr model")
        raise ValidationError(
            f"the OCR reader is not available ({' and '.join(missing)} missing in {home()}). "
            "Check the OCR folder in Settings > Integrations > Translation."
        )


# -------------------------------------------------------------------------------- running
@dataclass(frozen=True, slots=True)
class Reading:
    """What the model wrote for one image."""

    text: str
    #: Whether the model wrote :data:`END_MARK` (it often stops without it).
    complete: bool
    seconds: float
    #: No end mark and about as long as the token limit allows: the page may be cut off.
    truncated: bool = False


def estimate_tokens(text: str) -> int:
    """A rough token count: about one per Japanese/Chinese character, four other
    characters per token."""
    wide = sum(1 for ch in text if ord(ch) >= 0x2E80)
    return wide + (len(text) - wide + 3) // 4


#: The prompts ask for this line at the end, so a reading cut short can be told apart.
END_MARK: Final = "END-OF-PAGE"
#: Text generation limit per page, and the context it needs (image tokens + output).
MAX_TOKENS: Final = 6144
CONTEXT: Final = 12288
#: The most vision tokens one image may take (the model's maximum; each covers 32×32 px).
IMAGE_TOKENS: Final = 4096


def read_image(png: bytes, prompt: str, *, max_tokens: int = MAX_TOKENS, timeout: float = 900.0) -> Reading:
    """Run the model on one PNG image with ``prompt``; greedy decoding, so repeatable."""
    require()
    folder = models_dir()
    with tempfile.TemporaryDirectory(prefix="dayframe-ocr-") as tmp:
        image = Path(tmp) / "page.png"
        image.write_bytes(png)
        prompt_file = Path(tmp) / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        args = [
            str(cli_path()),
            "-m",
            str(folder / MODEL_FILE),
            "--mmproj",
            str(folder / MMPROJ_FILE),
            "--image",
            str(image),
            "-f",
            str(prompt_file),
            "-sys",
            SYSTEM_PROMPT,
            "--chat-template",
            "chatml",
            "--temp",
            "0",
            "--top-k",
            "1",
            "--seed",
            "0",
            "-n",
            str(max_tokens),
            "-c",
            str(CONTEXT),
            "--image-min-tokens",
            "1024",
            "--image-max-tokens",
            str(IMAGE_TOKENS),
            "--no-warmup",
            "--log-verbosity",
            "1",
        ]
        args += _gpu_args()
        started = time.monotonic()
        env = {**os.environ, "LLAMA_LOG_COLORS": "0"}
        try:
            done = subprocess.run(
                args,
                capture_output=True,
                timeout=timeout,
                check=False,
                cwd=str(runtime_dir()),
                env=env,
                creationflags=_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValidationError(f"the OCR model took longer than {timeout:.0f} s on one page") from exc
        except OSError as exc:
            raise ValidationError(f"could not start the OCR runtime: {exc}") from exc
    seconds = time.monotonic() - started
    if done.returncode != 0:
        stderr = done.stderr.decode("utf-8", errors="replace")
        tail = "\n".join(stderr.strip().splitlines()[-8:])
        raise ValidationError(f"the OCR runtime failed (exit {done.returncode}): {tail}")
    text = done.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n").strip()
    complete = END_MARK in text
    if complete:
        text = text[: text.rindex(END_MARK)].rstrip()
    truncated = not complete and estimate_tokens(text) >= max_tokens * 0.8
    return Reading(text, complete, seconds, truncated)


_NO_WINDOW: Final = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _gpu_args() -> list[str]:
    if runtime_variant() != "cuda":
        return ["-ngl", "0"]
    # Let llama.cpp fit as many layers as the free VRAM holds; the rest run on the CPU.
    return ["-ngl", "auto", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"]


__all__ = [
    "CLI_NAME",
    "DEFAULT_HOME",
    "END_MARK",
    "MODEL_FILES",
    "MODEL_REPO",
    "MODEL_REVISION",
    "RUNTIME_TAG",
    "Reading",
    "cli_path",
    "configure",
    "estimate_tokens",
    "home",
    "models_dir",
    "models_ready",
    "read_image",
    "ready",
    "require",
    "runtime_dir",
    "runtime_ready",
    "runtime_variant",
    "status",
    "version",
]
