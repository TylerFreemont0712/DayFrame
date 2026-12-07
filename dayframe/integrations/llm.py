"""Client for a local OpenAI-compatible model server, such as LLMLauncher's llama-server.

Only addresses on this computer are accepted, and requests never go through a proxy: work
data must not leave the machine (D-090, D-095). Calls block, so the window runs them in a
worker thread.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:9931/v1"
DEFAULT_LAUNCHER = r"E:\LLMLauncher"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_RESPONSE = 4 * 1024 * 1024
# A first request after the launcher's idle unload waits for the model to load.
CHAT_TIMEOUT = 600
CHECK_TIMEOUT = 4
# How often a waiting request looks at the stop flag, in seconds.
WAIT_SLICE = 0.2
THINKING = re.compile(r"<think>.*?</think>\s*", re.S)


class LocalModelError(Exception):
    pass


class Aborted(LocalModelError):
    pass


def check_address(url):
    """Return the address without a trailing slash, or raise ValueError when it is not local."""
    url = (url or "").strip() or DEFAULT_URL
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        raise ValueError("Enter an address such as " + DEFAULT_URL + ".")
    if parsed.hostname not in LOOPBACK:
        raise ValueError(
            "The local AI address must be on this computer (127.0.0.1 or localhost), "
            "so work data never leaves it."
        )
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("The port in the local AI address is not valid.") from exc
    return url.rstrip("/")


class Client:
    """Talks straight to the local server with http.client: no proxy can be involved, and
    abort() from another thread ends a request that is still waiting for the model."""

    def __init__(self, url=DEFAULT_URL, model="", api_key=""):
        self.url = check_address(url)
        parsed = urllib.parse.urlsplit(self.url)
        self.secure = parsed.scheme == "https"
        self.host = parsed.hostname
        self.port = parsed.port or (443 if self.secure else 80)
        self.base_path = parsed.path.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.lock = threading.Lock()
        self.aborted = False

    def abort(self):
        """Stop the request in progress, if any, within a fraction of a second; later requests
        fail with Aborted too. Closing a socket does not wake a blocked read on every platform,
        so the waiting request watches this flag instead."""
        with self.lock:
            self.aborted = True

    def _request(self, path, body=None, timeout=CHECK_TIMEOUT):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        kind = http.client.HTTPSConnection if self.secure else http.client.HTTPConnection
        connection = kind(self.host, self.port, timeout=timeout)
        if self.aborted:
            raise Aborted("Stopped.")
        try:
            connection.request("POST" if data else "GET", self.base_path + path, data, headers)
            # The server says nothing until the whole answer is ready, which can take minutes.
            deadline = time.monotonic() + timeout
            while not select.select([connection.sock], [], [], WAIT_SLICE)[0]:
                if self.aborted:
                    raise Aborted("Stopped.")
                if time.monotonic() > deadline:
                    raise TimeoutError()
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            status = response.status
        except (TimeoutError, socket.timeout) as exc:
            raise LocalModelError("The local model took too long to answer.") from exc
        except (OSError, http.client.HTTPException) as exc:
            if self.aborted:
                raise Aborted("Stopped.") from exc
            raise LocalModelError(
                "The local model is not running at " + self.url + ". Start LLMLauncher and try again."
            ) from exc
        finally:
            connection.close()
        if self.aborted:
            raise Aborted("Stopped.")
        if len(raw) > MAX_RESPONSE:
            raise LocalModelError("The local model's answer was too large.")
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except ValueError as exc:
            if status >= 400:
                raise LocalModelError("The local model answered with an error (%d)." % status) from exc
            raise LocalModelError("The local model's answer could not be read.") from exc
        if status >= 400:
            error = payload.get("error") if isinstance(payload, dict) else None
            detail = error.get("message", "") if isinstance(error, dict) else str(error or "")
            raise LocalModelError(
                "The local model answered with an error (%d)%s" % (status, ": " + detail if detail else ".")
            )
        return payload

    def models(self):
        """[(id, loaded)] the server offers; llama-server's router also lists models not loaded yet."""
        payload = self._request("/models")
        items = (payload.get("data") or payload.get("models") or []) if isinstance(payload, dict) else []
        found = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = item.get("id") or item.get("model") or item.get("name")
            state = item.get("status")
            state = state.get("value") if isinstance(state, dict) else state
            if isinstance(name, str) and name and name not in [n for n, _ in found]:
                found.append((name, state in (None, "loaded")))
        return found

    def status(self):
        """{"running", "models", "model", "error"} for the Assistant page and Settings. The model is
        the configured one when the server has it, otherwise one already in memory."""
        try:
            found = self.models()
        except LocalModelError as exc:
            return {"running": False, "models": [], "model": "", "error": str(exc)}
        names = [name for name, _ in found]
        loaded = [name for name, ready in found if ready]
        model = self.model if self.model in names else (loaded or names or [""])[0]
        return {"running": True, "models": names, "model": model, "error": ""}

    def chat(self, messages, tools=None, temperature=None, max_tokens=None, timeout=CHAT_TIMEOUT):
        """One completion; returns {"content", "tool_calls", "reasoning"}."""
        body = {"messages": messages, "stream": False}
        if self.model:
            body["model"] = self.model
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens:
            body["max_tokens"] = max_tokens
        payload = self._request("/chat/completions", body, timeout)
        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LocalModelError("The local model's answer had no message.") from exc
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        reasoning = message.get("reasoning_content") or ""
        # Servers without a reasoning parser leave the thinking in the text.
        found = THINKING.findall(content)
        if found:
            reasoning = reasoning or "".join(found)
            content = THINKING.sub("", content)
        calls = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            arguments = function.get("arguments") or "{}"
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments or "{}")
                except ValueError:
                    arguments = {"_unreadable": arguments}
            calls.append(
                {
                    "id": call.get("id") or "call-" + str(index),
                    "name": function.get("name") or "",
                    "arguments": arguments if isinstance(arguments, dict) else {},
                }
            )
        return {"content": content.strip(), "tool_calls": calls, "reasoning": reasoning.strip()}


def launcher_folder(folder):
    """The configured LLMLauncher folder, or its usual place on Windows."""
    if folder:
        return Path(folder)
    return Path(DEFAULT_LAUNCHER) if sys.platform == "win32" else None


def launcher_command(folder):
    """How to start LLMLauncher from its folder, or None when it is not there."""
    folder = launcher_folder(folder)
    if folder is None:
        return None
    script = folder / "launcher.pyw"
    if not script.is_file():
        return None
    if sys.platform == "win32":
        candidates = [
            folder / ".venv" / "Scripts" / "pythonw.exe",
            folder / ".venv" / "Scripts" / "python.exe",
        ]
    else:
        candidates = [folder / ".venv" / "bin" / "python3", folder / ".venv" / "bin" / "python"]
    python = next((c for c in candidates if c.is_file()), None)
    if python is None:
        return None
    return [str(python), str(script)]


def start_launcher(folder):
    """Start LLMLauncher detached from DayFrame; a second start just shows its window."""
    command = launcher_command(folder)
    if not command:
        raise ValueError(
            "LLMLauncher was not found in " + str(launcher_folder(folder) or "this computer") + ". "
            "Choose its folder in Settings > Integrations > Local AI."
        )
    options = {"cwd": str(Path(command[1]).parent), "close_fds": True}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if not k.startswith("QT_")},
        **options,
    )
    return command
