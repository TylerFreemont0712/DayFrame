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
# What the server sent while streaming, kept for the Inspector: at most this many characters a request.
MAX_CAPTURE = 256 * 1024
# Request fields llama-server reads to set the thinking budget of one answer, in the order tried.
BUDGET_FIELDS = ("reasoning_budget_tokens", "thinking_budget_tokens")
# The capability check asks this. It has to make the model think for a while (MiniCPM: 54 to
# 120 tokens), so a one-token thinking budget (about 10 tokens with the server's stop message)
# is clearly shorter; a quick sum sometimes thought too little to tell, and Deep went missing.
PROBE_QUESTION = "Is 221 a prime number? Check it step by step, then answer yes or no."


class LocalModelError(Exception):
    pass


class Aborted(LocalModelError):
    pass


class Cut(Aborted):
    """The owner asked for the answer now: the request in progress was ended on purpose, and the
    caller asks again without thinking."""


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
            self.client.check_stop()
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
        # llama-server answers /props and /slots beside /v1, not under it.
        self.root_path = self.base_path[:-3] if self.base_path.endswith("/v1") else self.base_path
        self.model = model
        self.api_key = api_key
        self.lock = threading.Lock()
        self.aborted = False
        self.cutting = False
        # llama.cpp's server: streamed answers also report prompt progress and timings per token.
        self.llama = False
        # A list to collect what the server sent (the Inspector), or None.
        self.capture = None

    def abort(self):
        """Stop the request in progress, if any; later requests fail with Aborted too. Every
        read waits in slices of WAIT_SLICE and looks at this flag in between."""
        with self.lock:
            self.aborted = True

    def cut(self):
        """End the request in progress with Cut, so the caller can ask again differently. The
        caller clears the flag before its next request."""
        with self.lock:
            self.cutting = True

    def check_stop(self):
        if self.aborted:
            raise Aborted("Stopped.")
        if self.cutting:
            raise Cut("Answer now.")

    def _request(self, path, body=None, timeout=CHECK_TIMEOUT, on_event=None, root=False):
        """The server's JSON answer. With on_event the answer is streamed: on_event(kind, data)
        sees each event as it arrives, from this thread (see _read_events), and the pieces come
        back assembled like an answer that was not streamed. Without streaming the server says
        nothing until the whole answer is ready, which can take minutes. root asks beside /v1."""
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "text/event-stream" if on_event else "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        kind = http.client.HTTPSConnection if self.secure else http.client.HTTPConnection
        connection = kind(self.host, self.port, timeout=timeout)
        connection.response_class = functools.partial(_Response, client=self, timeout=timeout)
        self.check_stop()
        try:
            connection.request(
                "POST" if data else "GET", (self.root_path if root else self.base_path) + path, data, headers
            )
            response = connection.getresponse()
            streamed = "event-stream" in (response.getheader("Content-Type") or "")
            if on_event:
                on_event("open", response.status)
            if on_event and streamed and response.status < 400:
                return self._read_events(response, on_event)
            raw = response.read(MAX_RESPONSE + 1)
            status = response.status
        except (TimeoutError, socket.timeout) as exc:
            raise LocalModelError("The local model took too long to answer.") from exc
        except (OSError, http.client.HTTPException) as exc:
            self.check_stop()
            raise LocalModelError(
                "The local model is not running at " + self.url + ". Start LLMLauncher and try again."
            ) from exc
        finally:
            connection.close()
        self.check_stop()
        if self.capture is not None and body is not None:
            self.capture.append(raw[:MAX_CAPTURE].decode("utf-8", "replace"))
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

    def _read_events(self, response, on_event):
        """Read a streamed answer. on_event(kind, data) gets, in order of arrival:
        "reasoning" and "content" text; "tool_call" {"index", "name", "arguments"} as a call is
        written (the arguments so far); "progress" {"total", "cache", "processed", "time_ms"}
        while the prompt is read; "timings" and "usage" dicts as the server reports them;
        "finish" with the reason (stop, length, tool_calls); and "model". Fields the server does
        not send are simply never reported, and unknown ones are ignored."""
        content, reasoning, calls, size, ended = [], [], {}, 0, False
        meta = {"finish_reason": "", "usage": {}, "timings": {}, "model": ""}
        captured = 0 if self.capture is not None else None
        for line in response:
            self.check_stop()
            size += len(line)
            if size > MAX_RESPONSE:
                raise LocalModelError("The local model's answer was too large.")
            if captured is not None and captured < MAX_CAPTURE and line.strip():
                text = line.decode("utf-8", "replace").rstrip()
                self.capture.append(text[: MAX_CAPTURE - captured])
                captured += len(text)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                ended = True
                break
            try:
                event = json.loads(data.decode("utf-8"))
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                raise LocalModelError("The local model answered with an error" + _detail(event))
            if isinstance(event.get("model"), str) and event["model"] and not meta["model"]:
                meta["model"] = event["model"]
                on_event("model", event["model"])
            progress = event.get("prompt_progress")
            if isinstance(progress, dict):
                on_event(
                    "progress", {k: progress.get(k, 0) for k in ("total", "cache", "processed", "time_ms")}
                )
            for key in ("timings", "usage"):
                if isinstance(event.get(key), dict):
                    meta[key] = event[key]
                    on_event(key, event[key])
            choices = event.get("choices") or [{}]
            choice = choices[0] if isinstance(choices[0], dict) else {}
            delta = choice.get("delta") or {}
            for key, parts, name in (
                ("reasoning_content", reasoning, "reasoning"),
                ("content", content, "content"),
            ):
                text = delta.get(key)
                if isinstance(text, str) and text:
                    parts.append(text)
                    on_event(name, text)
            for call in delta.get("tool_calls") or []:
                index = call.get("index", len(calls))
                slot = calls.setdefault(index, {"id": "", "function": {"name": "", "arguments": ""}})
                slot["id"] = call.get("id") or slot["id"]
                function = call.get("function") or {}
                for key in ("name", "arguments"):
                    if isinstance(function.get(key), str):
                        slot["function"][key] += function[key]
                on_event(
                    "tool_call",
                    {
                        "index": index,
                        "name": slot["function"]["name"],
                        "arguments": slot["function"]["arguments"],
                    },
                )
            if choice.get("finish_reason"):
                meta["finish_reason"] = choice["finish_reason"]
                on_event("finish", choice["finish_reason"])
        self.check_stop()
        # A chunked answer cut off mid-way reads like one that ended; servers end theirs with
        # [DONE] or at least a finish reason.
        if not ended and not meta["finish_reason"]:
            raise LocalModelError(
                "The connection to the local model was lost before the answer was complete."
            )
        message = {
            "content": "".join(content),
            "reasoning_content": "".join(reasoning),
            "tool_calls": [calls[index] for index in sorted(calls)],
        }
        return {
            "choices": [{"message": message, "finish_reason": meta["finish_reason"]}],
            "usage": meta["usage"],
            "timings": meta["timings"],
            "model": meta["model"],
        }

    def model_list(self):
        """[{"id", "state", "vision"}] for every model the server offers. llama-server's router
        (LLMLauncher) lists models that are not loaded too, each LLMLauncher mode as its own
        `model@mode`; state is "loaded", "loading", "unloaded", "sleeping" and so on, or "" when
        the server does not say (a single-model server, whose model is loaded). vision is True
        or False when the server says whether the model reads images, else None."""
        payload = self._request("/models")
        items = (payload.get("data") or payload.get("models") or []) if isinstance(payload, dict) else []
        found = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = item.get("id") or item.get("model") or item.get("name")
            state = item.get("status")
            state = state.get("value") if isinstance(state, dict) else state
            inputs = (item.get("architecture") or {}).get("input_modalities")
            if isinstance(name, str) and name and name not in [m["id"] for m in found]:
                found.append(
                    {
                        "id": name,
                        "state": state if isinstance(state, str) else "",
                        "vision": ("image" in inputs) if isinstance(inputs, list) else None,
                    }
                )
        return found

    def models(self):
        """[(id, loaded)] the server offers; llama-server's router also lists models not loaded yet."""
        return [(m["id"], m["state"] in ("", "loaded")) for m in self.model_list()]

    def load_model(self, model):
        """Ask llama-server's router to load a model (or mode) now, so the next answer does not
        wait for it; the router unloads the one in memory when only one fits. The load runs on
        in the server after this returns."""
        payload = self._request("/models/load", {"model": model}, root=True)
        if isinstance(payload, dict) and payload.get("success") is False:
            raise LocalModelError("The local server could not load " + model + ".")
        return True

    def unload_model(self, model):
        """Ask llama-server's router to take a model out of memory."""
        self._request("/models/unload", {"model": model}, root=True)
        return True

    def status(self):
        """{"running", "models", "model", "loaded", "states", "vision", "error"} for the Assistant
        page and Settings. The model is the chosen one when the server has it, otherwise one
        already in memory; loaded says whether it is in memory now (the first answer otherwise
        waits for it); states gives every model's state and vision whether each reads images."""
        try:
            found = self.model_list()
        except Aborted:
            raise
        except LocalModelError as exc:
            return {
                "running": False,
                "models": [],
                "model": "",
                "loaded": False,
                "states": {},
                "vision": {},
                "error": str(exc),
            }
        names = [m["id"] for m in found]
        loaded = [m["id"] for m in found if m["state"] in ("", "loaded")]
        model = self.model if self.model in names else (loaded or names or [""])[0]
        return {
            "running": True,
            "models": names,
            "model": model,
            "loaded": model in loaded,
            "states": {m["id"]: m["state"] for m in found},
            "vision": {m["id"]: m["vision"] for m in found},
            "error": "",
        }

    def chat(
        self,
        messages,
        tools=None,
        temperature=None,
        max_tokens=None,
        timeout=CHAT_TIMEOUT,
        on_delta=None,
        on_event=None,
        extra=None,
    ):
        """One completion: {"content", "tool_calls", "reasoning", "finish_reason", "usage",
        "timings", "model"}. With on_event (or the older on_delta(kind, text), which sees only
        the text) the answer is streamed and arrives piece by piece (see _read_events). extra
        holds request fields such as chat_template_kwargs or a thinking budget."""
        if on_delta and not on_event:

            def on_event(kind, data):
                if kind in ("reasoning", "content"):
                    on_delta(kind, data)

        body = {"messages": messages, "stream": bool(on_event)}
        if self.model:
            body["model"] = self.model
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens:
            body["max_tokens"] = max_tokens
        if on_event:
            body["stream_options"] = {"include_usage": True}
            if self.llama:
                body["timings_per_token"] = True
                body["return_progress"] = True
        body.update(extra or {})
        payload = self._request("/chat/completions", body, timeout, on_event)
        try:
            choice = payload["choices"][0]
            message = choice["message"]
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
        usage, timings = payload.get("usage"), payload.get("timings")
        return {
            "content": content.strip(),
            "tool_calls": calls,
            "reasoning": reasoning.strip(),
            "finish_reason": str(choice.get("finish_reason") or ""),
            "usage": usage if isinstance(usage, dict) else {},
            "timings": timings if isinstance(timings, dict) else {},
            "model": str(payload.get("model") or ""),
        }

    # What the server can do -------------------------------------------------------------------

    def _query(self):
        return "?model=" + urllib.parse.quote(self.model) if self.model else ""

    def props(self):
        """llama-server's /props for the model: context size, build and so on; {} elsewhere."""
        try:
            payload = self._request("/props" + self._query(), root=True)
        except Aborted:
            raise
        except LocalModelError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def slots(self):
        """llama-server's /slots, or [] when the server does not offer them."""
        try:
            payload = self._request("/slots" + self._query(), root=True)
        except Aborted:
            raise
        except LocalModelError:
            return []
        return [s for s in payload if isinstance(s, dict)] if isinstance(payload, list) else []

    def _probe(self, question, extra=None, max_tokens=48):
        """A tiny streamed answer: (result, kinds of events seen, thinking tokens), or
        (None, set(), 0) when the server refused the request."""
        seen, counted = set(), [0]

        def on_event(kind, data):
            seen.add(kind)
            if kind == "reasoning":
                counted[0] += 1

        try:
            result = self.chat(
                [{"role": "user", "content": question}],
                max_tokens=max_tokens,
                timeout=120,
                on_event=on_event,
                extra=extra,
            )
        except Aborted:
            raise
        except LocalModelError:
            return None, seen, 0
        details = result["usage"].get("completion_tokens_details") or {}
        tokens = details.get("reasoning_tokens") if isinstance(details, dict) else None
        return result, seen, tokens if isinstance(tokens, int) and tokens else counted[0]

    def capabilities(self, probe=True):
        """What this server and model support, for the Assistant to offer only what works.

        Reads /props and /slots. With probe, a few tiny answers (well under a minute on a
        local GPU) learn whether streamed answers report timings, token usage and prompt
        progress, whether thinking can be switched off for one answer, and which request field
        (if any) sets a thinking budget. The result is meant to be kept per server build and
        model."""
        caps = {
            "url": self.url,
            "model": self.model,
            "checked_at": int(time.time() * 1000),
            "server": "",
            "build": "",
            "context": 0,
            "slots": False,
            "probed": False,
            "streams": False,
            "timings": False,
            "usage": False,
            "progress": False,
            "thinks": False,
            "thinking_off": False,
            "budget_field": "",
        }
        props = self.props()
        settings = props.get("default_generation_settings") or {}
        if props:
            caps["server"] = "llama.cpp" if settings or "build_info" in props else "other"
            caps["build"] = str(props.get("build_info") or "")[:80]
            context = settings.get("n_ctx") or props.get("n_ctx") or 0
            caps["context"] = int(context) if isinstance(context, (int, float)) else 0
        slots = self.slots()
        if slots:
            caps["slots"] = True
            if not caps["context"] and isinstance(slots[0].get("n_ctx"), int):
                caps["context"] = slots[0]["n_ctx"]
        if not probe:
            return caps
        caps["probed"] = True
        self.llama = caps["server"] == "llama.cpp"
        base, seen, thought = self._probe(PROBE_QUESTION, max_tokens=120)
        if base is None:
            return caps
        caps["streams"] = bool(seen & {"reasoning", "content"})
        caps["timings"] = "timings" in seen
        caps["usage"] = "usage" in seen
        caps["progress"] = "progress" in seen
        caps["thinks"] = bool(thought)
        if not caps["thinks"]:
            return caps
        off, _, off_thought = self._probe(
            "Reply with the word OK.", {"chat_template_kwargs": {"enable_thinking": False}}, 24
        )
        caps["thinking_off"] = off is not None and not off_thought and not off["reasoning"]
        for field in BUDGET_FIELDS:
            cut, _, cut_thought = self._probe(PROBE_QUESTION, {field: 1}, 120)
            # One token of budget, plus the server's few words saying thinking has to stop.
            if cut is not None and cut_thought < min(40, max(thought // 2, 2)):
                caps["budget_field"] = field
                break
        return caps


def _detail(payload):
    error = payload.get("error") if isinstance(payload, dict) else None
    detail = error.get("message", "") if isinstance(error, dict) else str(error or "")
    return ": " + detail if detail else "."


def launcher_presets(folder, model=""):
    """LLMLauncher's server options for a model, from the models.ini it writes ({} when there
    is none): such as reasoning-budget, reasoning-budget-message, n-predict and fit-ctx. Only
    read, to show the thinking budget and the answer limit the server was started with."""
    folder = launcher_folder(folder)
    if folder is None:
        return {}
    try:
        lines = (folder / "models.ini").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    sections, current = {}, None
    for line in lines:
        line = line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1].strip(), {})
        elif current is not None and "=" in line:
            key, _, value = line.partition("=")
            current[key.strip()] = value.strip()
    found = dict(sections.get("*", {}))
    found.update(sections.get(model, {}) if model else {})
    return found


def launcher_models(folder):
    """{name: note} for the models and modes LLMLauncher's config.json describes, such as
    {"Qwen4-35B": "Default: 128K context…", "Qwen4-35B@fast": "32K context…"}; {} when there is
    none. Only the notes are read, to explain each choice in the Assistant's model list."""
    folder = launcher_folder(folder)
    if folder is None:
        return {}
    try:
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    models = config.get("models") if isinstance(config, dict) else None
    found = {}
    for name, entry in models.items() if isinstance(models, dict) else ():
        if not isinstance(entry, dict):
            continue
        found[name] = str(entry.get("note") or "")
        for mode in entry.get("modes") or ():
            if isinstance(mode, dict) and mode.get("name"):
                found[name + "@" + str(mode["name"])] = str(mode.get("note") or "")
    return found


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
