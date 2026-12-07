"""Client for a local OpenAI-compatible model server, such as LLMLauncher's llama-server.

Only addresses on this computer are accepted, and requests never go through a proxy: work
data must not leave the machine (D-090, D-095). Calls block, so the window runs them in a
worker thread.
"""

from __future__ import annotations

import functools
import http.client
import io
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


class _Watched(io.RawIOBase):
    """Reads a socket in short waits, so abort() or the time limit ends a read that is waiting
    for the model. Closing or shutting down a socket from another thread does not wake a
    blocked read on every platform (Windows in particular), so nothing here ever blocks long."""

    def __init__(self, sock, client, timeout):
        self.sock, self.client, self.timeout = sock, client, timeout
        # A socket file keeps the connection open after http.client closes its own socket
        # object, which it does at once when the server answers "Connection: close" (as
        # llama-server does). Reading the bare socket would then fail.
        self.raw = sock.makefile("rb", buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer):
        deadline = time.monotonic() + self.timeout
        pending = getattr(self.sock, "pending", None)  # TLS keeps decrypted bytes of its own
        while not ((pending and pending()) or select.select([self.raw], [], [], WAIT_SLICE)[0]):
            if self.client.aborted:
                raise Aborted("Stopped.")
            if time.monotonic() > deadline:
                raise TimeoutError()
        return self.raw.readinto(buffer)

    def close(self):
        if not self.closed:
            self.raw.close()
        super().close()


class _Response(http.client.HTTPResponse):
    def __init__(self, sock, *args, client=None, timeout=CHAT_TIMEOUT, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(_Watched(sock, client, timeout))


class Client:
    """Talks straight to the local server with http.client: no proxy can be involved, and
    abort() from another thread ends a request within a fraction of a second."""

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
        """Stop the request in progress, if any; later requests fail with Aborted too. Every
        read waits in slices of WAIT_SLICE and looks at this flag in between."""
        with self.lock:
            self.aborted = True

    def _request(self, path, body=None, timeout=CHECK_TIMEOUT, on_delta=None):
        """The server's JSON answer. With on_delta the answer is streamed: on_delta(kind, text)
        gets each piece of "reasoning" and "content" as it arrives, from this thread, and the
        pieces come back assembled like an answer that was not streamed. Without streaming the
        server says nothing until the whole answer is ready, which can take minutes."""
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "text/event-stream" if on_delta else "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        kind = http.client.HTTPSConnection if self.secure else http.client.HTTPConnection
        connection = kind(self.host, self.port, timeout=timeout)
        connection.response_class = functools.partial(_Response, client=self, timeout=timeout)
        if self.aborted:
            raise Aborted("Stopped.")
        try:
            connection.request("POST" if data else "GET", self.base_path + path, data, headers)
            response = connection.getresponse()
            streamed = "event-stream" in (response.getheader("Content-Type") or "")
            if on_delta and streamed and response.status < 400:
                return self._read_events(response, on_delta)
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
            raise LocalModelError(
                "The local model answered with an error (%d)%s" % (status, _detail(payload))
            )
        return payload

    def _read_events(self, response, on_delta):
        content, reasoning, calls, size = [], [], {}, 0
        for line in response:
            if self.aborted:
                raise Aborted("Stopped.")
            size += len(line)
            if size > MAX_RESPONSE:
                raise LocalModelError("The local model's answer was too large.")
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            try:
                event = json.loads(data.decode("utf-8"))
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                raise LocalModelError("The local model answered with an error" + _detail(event))
            choices = event.get("choices") or [{}]
            delta = (choices[0] or {}).get("delta") or {}
            for key, parts, name in (
                ("reasoning_content", reasoning, "reasoning"),
                ("content", content, "content"),
            ):
                text = delta.get(key)
                if isinstance(text, str) and text:
                    parts.append(text)
                    on_delta(name, text)
            for call in delta.get("tool_calls") or []:
                slot = calls.setdefault(
                    call.get("index", len(calls)), {"id": "", "function": {"name": "", "arguments": ""}}
                )
                slot["id"] = call.get("id") or slot["id"]
                function = call.get("function") or {}
                for key in ("name", "arguments"):
                    if isinstance(function.get(key), str):
                        slot["function"][key] += function[key]
        if self.aborted:
            raise Aborted("Stopped.")
        message = {
            "content": "".join(content),
            "reasoning_content": "".join(reasoning),
            "tool_calls": [calls[index] for index in sorted(calls)],
        }
        return {"choices": [{"message": message}]}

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

    def chat(
        self, messages, tools=None, temperature=None, max_tokens=None, timeout=CHAT_TIMEOUT, on_delta=None
    ):
        """One completion; returns {"content", "tool_calls", "reasoning"}. With on_delta the
        answer is streamed and on_delta(kind, text) sees it arrive (see _request)."""
        body = {"messages": messages, "stream": bool(on_delta)}
        if self.model:
            body["model"] = self.model
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens:
            body["max_tokens"] = max_tokens
        payload = self._request("/chat/completions", body, timeout, on_delta)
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


def _detail(payload):
    error = payload.get("error") if isinstance(payload, dict) else None
    detail = error.get("message", "") if isinstance(error, dict) else str(error or "")
    return ": " + detail if detail else "."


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
