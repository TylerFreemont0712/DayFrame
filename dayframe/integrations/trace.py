"""One answer of the local AI as a record (a *run*): its rounds, thoughts, tool calls and timings.

The worker thread feeds a Run with the stream events of llm.Client.chat (event()) and with the
tools it uses; the Assistant page asks changes() what is new since it last looked, on the GUI
thread, and keeps record() when the answer ends (Store.save_run). summary() is the short form
kept with the conversation; headline() titles a thought from its own words. No Qt here.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid

LEVELS = (("off", "Off"), ("quick", "Quick"), ("normal", "Normal"), ("deep", "Deep"))
LEVEL_NAMES = dict(LEVELS)
LEVEL_HELP = {
    "off": "No thinking: the quickest answers",
    "quick": "A short think (about %d tokens) before answering",
    "normal": "Thinks as long as the server allows",
    "deep": "Thinks longer (about %d tokens) for harder questions",
}
# Thinking tokens for Quick and Deep. Deep stays under the server's 8,192-token answer limit
# with room for the answer itself.
QUICK_BUDGET = 512
DEEP_BUDGET = 6144
LEVEL_HELP["quick"] %= QUICK_BUDGET
LEVEL_HELP["deep"] %= DEEP_BUDGET
# A kept run is at most this large; longer texts are cut in the middle with a note.
MAX_RUN_BYTES = 1_000_000
# Characters of one tool result kept in the run, and shown before "Show full".
MAX_RESULT = 40_000
PREVIEW = 400
CUT_NOTE = "\n\n…(cut here: this was too long to keep)…\n\n"
OUTCOMES = {
    "answered": "Answered",
    "stopped": "Stopped",
    "failed": "Failed",
    "interrupted": "Interrupted",
    "length": "Reached the answer length limit",
    "repeating": "Stopped when it began repeating itself",
    "closed": "Closed",
}
OPEN, CLOSE = "<think>", "</think>"
# How many tokens a character is worth, roughly, before the server says (mixed English and Japanese).
CHARS_PER_TOKEN = 3


def split_inline(raw):
    """(thinking, reply, thinking_open) for content that may begin with inline <think> text, as
    servers without a reasoning parser send it. A tag that has only partly arrived is held back,
    so both parts only ever grow while the content does."""
    text = raw.lstrip()
    if not text:
        return "", "", False
    if OPEN.startswith(text):
        return "", "", True
    if not text.startswith(OPEN):
        return "", raw, False
    body = text[len(OPEN) :]
    end = body.find(CLOSE)
    if end >= 0:
        return body[:end], body[end + len(CLOSE) :].lstrip(), False
    for n in range(len(CLOSE) - 1, 0, -1):
        if body.endswith(CLOSE[:n]):
            return body[:-n], "", True
    return body, "", True


# A small model can get caught in a loop and write the same piece again and again until its
# context is full. A thought or answer whose end repeats one piece of LOOP_PIECE to LOOP_LONGEST
# characters at least four times, over LOOP_CHARS characters or more, is stopped there. Checked
# every LOOP_CHECK characters.
LOOP_PIECE = 16
LOOP_LONGEST = 2000
LOOP_CHARS = 800
LOOP_CHECK = 300


def repeated_end(text):
    """(piece length, times) when text ends in one piece written over and over, else (0, 0)."""
    n = len(text)
    for size in range(LOOP_PIECE, min(LOOP_LONGEST, n // 4) + 1):
        piece = text[n - size :]
        if text[n - 2 * size : n - size] != piece:
            continue
        times = 2
        while (times + 1) * size <= n and text[n - (times + 1) * size : n - times * size] == piece:
            times += 1
        if times >= 4 and times * size >= LOOP_CHARS:
            return size, times
    return 0, 0


def without_loop(text):
    """text with a piece repeated at its end written once, ending where a word or sentence does."""
    size, times = repeated_end(text)
    if not size:
        return text
    # A short piece is found as two or more copies of itself.
    piece = text[len(text) - size :]
    for part in range(1, size):
        if size % part == 0 and piece == piece[:part] * (size // part):
            times, size = times * (size // part), part
            break
    # The loop may have been caught part way through its piece: find where it began.
    start = len(text) - times * size
    while start > 0 and text[start - 1] == text[start - 1 + size]:
        start -= 1
    end = start + size
    limit = min(len(text), end + size)
    stop = end
    while stop < limit and not text[stop].isspace():
        stop += 1
        if text[stop - 1] in "。！？":
            break
    return text[: stop if stop < limit else end]


def headline(text, limit=80):
    """A title for a thought from its own words: its first bold phrase or heading, else its first
    sentence, cut at about limit characters."""
    text = (text or "").strip()
    found = re.search(r"\*\*([^*\n]{3,}?)\*\*", text) or re.search(r"^#{1,6}\s+(.+)$", text, re.M)
    if found:
        title = found.group(1)
    else:
        first = re.split(r"\n\s*\n", text, maxsplit=1)[0]
        title = re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])", first, maxsplit=1)[0]
    title = " ".join(title.split()).strip(" *#:-")
    if len(title) > limit:
        title = title[: limit - 1].rstrip(" ,、") + "…"
    return title or "Thinking"


def live_headline(text, limit=80):
    """While a thought is written, its title follows the newest finished paragraph."""
    parts = [p for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    if len(parts) > 1:
        return headline(parts[-2], limit)
    return headline(text, limit)


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


class Run:
    """The record of one answer as it happens. The worker adds to it under its lock; the page
    reads with changes() and the answer is kept with record()."""

    def __init__(self, level="normal", budget=0, budget_message="", context=0, model="", cut_at=0):
        self.lock = threading.Lock()
        self.id = str(uuid.uuid4())
        self.started_at = int(time.time() * 1000)
        self.t0 = time.monotonic()
        self.version = 0
        self.level = level
        # Thinking tokens allowed in one round (0 when unknown) and the words the server adds
        # when they run out.
        self.budget = budget
        self.budget_message = budget_message
        # Quick on a server without a per-request budget: thinking is ended at this many tokens
        # and the answer asked for again without it.
        self.cut_at = cut_at
        self.context = context
        self.model = model
        self.build = ""
        self.loading = False
        self.sizes = {}
        self.rounds = []
        self.steps = []
        self.phase, self.detail, self.phase_at = "connecting", "", 0.0
        self.raw = ""  # this round's content, which may begin with inline <think> text
        self.reply = ""
        self.reasoned = False
        self.inline = None
        self.pieces = {"reasoning": 0, "content": 0}
        # Where each text of this round was last checked for a loop, and whether the answer was
        # stopped in one.
        self.looked = {}
        self.looped = False
        # Why the answer was asked for early: "owner" (Answer now), "budget" (Quick) or "repeat"
        # (the thinking was caught in a loop).
        self.answer_now = ""
        self.client = None
        self.outcome, self.error = "", ""
        self.ended = None
        self.inspect = None

    # Inside the lock ------------------------------------------------------------------------

    def _now(self):
        return round(time.monotonic() - self.t0, 2)

    def _phase(self, phase, detail=""):
        if (phase, detail) != (self.phase, self.detail):
            self.phase, self.detail, self.phase_at = phase, detail, self._now()

    def _round(self):
        return self.rounds[-1] if self.rounds else None

    def _step(self, step):
        step["v"] = self.version + 1
        self.steps.append(step)
        return step

    def _open_thought(self):
        n = len(self.rounds)
        for step in reversed(self.steps):
            if step["kind"] == "think" and step["round"] == n and not step.get("done"):
                return step
            if step["round"] != n:
                break
        return None

    def _close_thought(self, at):
        step = self._open_thought()
        if step:
            step.update(done=True, end=at, v=self.version + 1)

    def _think(self, text, at):
        step = self._open_thought()
        if step is None:
            step = self._step(
                {"kind": "think", "round": len(self.rounds), "text": "", "start": at, "tokens": 0}
            )
        step["text"] += text
        step["tokens"] += 1
        step["end"] = at
        step["v"] = self.version + 1
        return step

    def _looping(self, key, text):
        """Whether text (this round's thought or answer, by key) has ended up in a loop."""
        if len(text) - self.looked.get(key, 0) < LOOP_CHECK:
            return False
        self.looked[key] = len(text)
        return repeated_end(text)[0] > 0

    def _stop_thinking_loop(self, key, text):
        if not self.answer_now and self._looping(key, text):
            self.answer_now = "repeat"
            if self.client is not None:
                self.client.cut()

    # The worker -----------------------------------------------------------------------------

    def measure(self, system, history, sent, tools, notes=""):
        """Note what the request holds: characters of the system message, tool list and history
        sent, and the older messages left out to fit the context."""
        left = history[: len(history) - len(sent)] if len(sent) < len(history) else []
        with self.lock:
            self.sizes = {
                "system": len(system.get("content") or "") - len(notes or ""),
                "notes": len(notes or ""),
                "tools": len(json.dumps(tools, ensure_ascii=False)) if tools else 0,
                "history": sum(
                    len(m.get("content") or "") + len(json.dumps(m.get("tool_calls") or "")) for m in sent
                ),
                "messages": len(sent),
                "left_out": len(left),
                "left_titles": [
                    " ".join(str(m.get("content") or "").split())[:60]
                    for m in left
                    if m.get("role") == "user"
                ][-5:],
            }
            self.version += 1

    def begin_round(self, final=False):
        with self.lock:
            n = len(self.rounds) + 1
            self.rounds.append(
                {
                    "n": n,
                    "final": final,
                    "sent": self._now(),
                    "first_byte": None,
                    "first_thought": None,
                    "first_word": None,
                    "ended": None,
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "prompt_ms": 0,
                    "thinking_tokens": 0,
                    "answer_tokens": 0,
                    "predicted_ms": 0,
                    "speed": 0.0,
                    "finish": "",
                    "budget_hit": False,
                    "estimated": True,
                    "progress": None,
                    "calling": "",
                }
            )
            self.raw, self.reply, self.reasoned, self.inline = "", "", False, None
            self.pieces = {"reasoning": 0, "content": 0}
            self.looked, self.looped = {}, False
            self._phase("loading" if self.loading and n == 1 else "reading")
            self.version += 1

    def event(self, kind, data):
        """A stream event from llm.Client.chat (its on_event)."""
        with self.lock:
            r = self._round()
            if r is None:
                return
            at = self._now()
            if kind == "open":
                if isinstance(data, int) and data < 400 and r["first_byte"] is None:
                    r["first_byte"] = at
                return
            if r["first_byte"] is None:
                r["first_byte"] = at
            if kind == "progress":
                total, done = _number(data.get("total")), _number(data.get("processed"))
                r["progress"] = {"total": total, "processed": min(done, total) if total else done}
                self.loading = False
                if self.phase in ("connecting", "loading", "reading"):
                    self._phase("reading")
            elif kind == "reasoning":
                self.reasoned = True
                self.loading = False
                r["first_thought"] = r["first_thought"] if r["first_thought"] is not None else at
                self.pieces["reasoning"] += 1
                step = self._think(data, at)
                self._phase("thinking")
                self._stop_thinking_loop(id(step), step["text"])
                if self.cut_at and not self.answer_now and self.pieces["reasoning"] >= self.cut_at:
                    self.answer_now = "budget"
                    if self.client is not None:
                        self.client.cut()
            elif kind == "content":
                self.loading = False
                self.raw += data
                thought, reply, thinking = split_inline(self.raw)
                if thought and not self.reasoned:
                    if self.inline is None:
                        r["first_thought"] = at
                        self.inline = len(self.steps)
                        self._step({"kind": "think", "round": r["n"], "text": "", "start": at, "tokens": 0})
                    step = self.steps[self.inline]
                    if step["text"] != thought:
                        step.update(text=thought, end=at, v=self.version + 1)
                        self._stop_thinking_loop(id(step), thought)
                if reply.strip() or not (thought or thinking) or self.reasoned:
                    self.pieces["content"] += 1
                else:
                    self.pieces["reasoning"] += 1
                    if self.inline is not None:
                        self.steps[self.inline]["tokens"] += 1
                    self._phase("thinking")
                if reply.strip():
                    if r["first_word"] is None:
                        r["first_word"] = at
                        self._close_thought(at)
                    self.reply = reply
                    self._phase("answering")
                    if not self.looped and self._looping("reply", reply):
                        self.looped = True
                        if self.client is not None:
                            self.client.cut()
            elif kind == "tool_call":
                name = str((data or {}).get("name") or "")
                if not r["calling"]:
                    self._close_thought(at)
                r["calling"] = name
                self._phase("tool_call", name)
            elif kind in ("timings", "usage"):
                r[kind] = dict(data)
            elif kind == "finish":
                r["finish"] = str(data)
            elif kind == "model":
                self.model = self.model or str(data)
            self.version += 1

    def end_round(self, result=None, cut=False):
        """A model round ended: with the answer's result, or cut short (Answer now)."""
        result = result or {}
        with self.lock:
            r = self._round()
            if r is None:
                return
            at = self._now()
            r["ended"] = at
            content = (result.get("content") or self.reply or "").strip()
            if not self.reasoned and self.inline is None:
                text = re.sub(r"</?think>", "", result.get("reasoning") or "").strip()
                if text:
                    self._step(
                        {
                            "kind": "think",
                            "round": r["n"],
                            "text": text,
                            "start": r["sent"],
                            "end": at,
                            "tokens": max(1, len(text) // CHARS_PER_TOKEN),
                            "done": True,
                        }
                    )
                    self.pieces["reasoning"] += max(1, len(text) // CHARS_PER_TOKEN)
            self._close_thought(r["first_word"] if r["first_word"] is not None else at)
            self._numbers(r, result, at)
            r["finish"] = "cut" if cut else (result.get("finish_reason") or r["finish"] or "")
            thoughts = [s for s in self.steps if s["kind"] == "think" and s["round"] == r["n"]]
            if thoughts:
                if not r["estimated"]:
                    thoughts[-1]["tokens"] = max(
                        1, r["thinking_tokens"] - sum(s["tokens"] for s in thoughts[:-1])
                    )
                tail = thoughts[-1]["text"][-400:]
                r["budget_hit"] = bool(
                    (self.budget_message and self.budget_message in tail)
                    or (self.budget and r["thinking_tokens"] >= self.budget * 0.98)
                )
                thoughts[-1]["budget_hit"] = r["budget_hit"]
                if cut:
                    thoughts[-1]["cut"] = self.answer_now or "owner"
                thoughts[-1]["v"] = self.version + 1
            calls = result.get("tool_calls") or []
            if calls and content:
                self._step(
                    {
                        "kind": "note",
                        "round": r["n"],
                        "text": content,
                        "start": r["first_word"] if r["first_word"] is not None else at,
                        "end": at,
                    }
                )
            elif content and not cut and not calls:
                self.reply = content
                self._step(
                    {
                        "kind": "answer",
                        "round": r["n"],
                        "text": content,
                        "start": r["first_word"] if r["first_word"] is not None else at,
                        "end": at,
                        "tokens": r["answer_tokens"],
                        "finish": r["finish"],
                    }
                )
            self.version += 1

    def _numbers(self, r, result, at):
        timings = r.get("timings") or result.get("timings") or {}
        usage = r.get("usage") or result.get("usage") or {}
        prompt_n, cache_n = _number(timings.get("prompt_n")), _number(timings.get("cache_n"))
        details = usage.get("prompt_tokens_details") or {}
        r["prompt_tokens"] = int(
            (prompt_n + cache_n)
            or _number(usage.get("prompt_tokens"))
            or ((r["progress"] or {}).get("total") or 0)
        )
        r["cached_tokens"] = int(
            cache_n or _number(details.get("cached_tokens") if isinstance(details, dict) else 0)
        )
        r["prompt_ms"] = round(_number(timings.get("prompt_ms")))
        completion = int(_number(timings.get("predicted_n")) or _number(usage.get("completion_tokens")))
        thinking, answering = self.pieces["reasoning"], self.pieces["content"]
        reported = usage.get("completion_tokens_details") or {}
        reported = _number(reported.get("reasoning_tokens")) if isinstance(reported, dict) else 0
        if completion:
            share = round(completion * thinking / (thinking + answering)) if thinking + answering else 0
            r["thinking_tokens"] = int(min(reported or share, completion))
            r["answer_tokens"] = completion - r["thinking_tokens"]
            r["estimated"] = False
        else:
            r["thinking_tokens"], r["answer_tokens"] = thinking, answering
        r["predicted_ms"] = round(_number(timings.get("predicted_ms")))
        speed = _number(timings.get("predicted_per_second"))
        if not speed and r["predicted_ms"]:
            speed = (r["thinking_tokens"] + r["answer_tokens"]) / (r["predicted_ms"] / 1000)
        start = min(x for x in (r["first_thought"], r["first_word"], at) if x is not None)
        if not speed and at - start > 0.2:
            speed = (r["thinking_tokens"] + r["answer_tokens"]) / (at - start)
        r["speed"] = round(speed, 1)
        r.pop("timings", None)
        r.pop("usage", None)

    def tool_start(self, name, arguments, verb=""):
        """A tool call begins; returns its step number for tool_end."""
        with self.lock:
            at = self._now()
            self._close_thought(at)
            raw = arguments.get("_unreadable") if isinstance(arguments, dict) else None
            self._step(
                {
                    "kind": "tool",
                    "round": len(self.rounds),
                    "name": str(name or ""),
                    "arguments": {} if raw is not None else copy.deepcopy(arguments),
                    "raw": raw if isinstance(raw, str) else "",
                    "text": (verb or "Using " + str(name)) + "…",
                    "start": at,
                    "end": None,
                    "result": "",
                    "size": 0,
                    "error": "",
                    "proposals": [],
                }
            )
            self._phase("tool", verb or str(name))
            self.version += 1
            return len(self.steps) - 1

    def tool_end(self, index, line, output, proposals=()):
        text = json.dumps(output, ensure_ascii=False, default=str)
        with self.lock:
            step = self.steps[index]
            step.update(
                text=line,
                end=self._now(),
                size=len(text),
                result=text if len(text) <= MAX_RESULT else text[:MAX_RESULT] + CUT_NOTE.strip(),
                error=str(output.get("error") or "") if isinstance(output, dict) else "",
                proposals=list(proposals),
                v=self.version + 1,
            )
            self.version += 1

    def note(self, text, tone="info"):
        """Something the timeline should say, such as the round limit."""
        with self.lock:
            at = self._now()
            self._step(
                {
                    "kind": "event",
                    "round": len(self.rounds),
                    "text": text,
                    "tone": tone,
                    "start": at,
                    "end": at,
                }
            )
            self.version += 1

    def phase_now(self, phase, detail=""):
        with self.lock:
            self._phase(phase, detail)
            self.version += 1

    def request_answer_now(self, reason="owner"):
        """Ask for the answer from what was found and thought so far; False when it is too late
        or already asked. The request in progress is cut, and the worker asks again."""
        with self.lock:
            if self.answer_now or self.phase in ("finishing", "done"):
                return False
            self.answer_now = reason
            if self.client is not None:
                self.client.cut()
            self.version += 1
            return True

    def take_answer_now(self):
        """For the worker before each request: clears the client's cut and says whether the
        answer was asked for early."""
        with self.lock:
            if self.client is not None:
                self.client.cutting = False
            return self.answer_now

    def thinking_so_far(self, limit=6000):
        """The latest round's thinking, for asking again without it."""
        with self.lock:
            n = len(self.rounds)
            text = "\n\n".join(
                s["text"].strip() for s in self.steps if s["kind"] == "think" and s["round"] == n
            )
        return without_loop(text)[-limit:]

    def looped_reply(self):
        """The answer written before it was stopped in a loop, with the loop once; "" when it was
        not."""
        with self.lock:
            return without_loop(self.reply).strip() if self.looped else ""

    def elapsed(self):
        """Seconds since the answer began (until it ended), without waiting for the worker."""
        return self._now() if self.ended is None else self.ended

    def received(self):
        with self.lock:
            return any(r["first_byte"] is not None for r in self.rounds)

    def partial(self):
        """The answer text written before the answer ended early, or "" when the last round
        was asking for tools rather than answering."""
        with self.lock:
            r = self._round()
            if r is None or r["calling"] or self.outcome in ("answered", "length", "repeating"):
                return ""
            return self.reply.strip()

    def keep_capture(self, client):
        """Move what the client captured for the Inspector into the run."""
        captured = getattr(client, "capture", None)
        if self.inspect is None or captured is None:
            return
        with self.lock:
            self.inspect.setdefault("responses", []).append("\n".join(captured))
        client.capture = []

    def finish(self, outcome, error=""):
        with self.lock:
            if self.outcome:
                return
            at = self._now()
            self._close_thought(at)
            self.outcome, self.error, self.ended = outcome, error, at
            self._phase("done")
            self.version += 1

    # The page ------------------------------------------------------------------------------

    def changes(self, known=None):
        """What changed since the page last looked. known is {"version", "texts": [characters of
        each step's text shown]}; steps changed since then come with their new text only.

        Returns {"version", "seconds", "phase", "detail", "phase_seconds", "round", "thinking",
        "answering", "speed", "budget", "context", "context_used", "estimated", "progress",
        "steps": [(index, step without its text, text to add, is new)], "reply", "reply_round",
        "answer_now", "model", "loading", "left_out", "outcome"}."""
        known = known or {}
        since, texts = known.get("version", -1), known.get("texts", [])
        with self.lock:
            at = self._now() if self.ended is None else self.ended
            steps = []
            for index, step in enumerate(self.steps):
                if step.get("v", 0) <= since and index < len(texts):
                    continue
                meta = {
                    k: copy.deepcopy(v) if isinstance(v, (dict, list)) else v
                    for k, v in step.items()
                    if k != "text"
                }
                text = step.get("text", "")
                shown = texts[index] if index < len(texts) else 0
                if shown > len(text):
                    shown = 0
                # (index, step, text, replace): replace says to set the text, not to add it.
                steps.append((index, meta, text[shown:], index >= len(texts) or shown == 0))
            r = self._round() or {}
            thinking, answering = self.pieces["reasoning"], self.pieces["content"]
            timings = r.get("timings") or {}
            speed = _number(timings.get("predicted_per_second"))
            start = min(
                (x for x in (r.get("first_thought"), r.get("first_word")) if x is not None), default=None
            )
            if not speed and start is not None and at - start > 0.5:
                speed = (thinking + answering) / (at - start)
            progress = r.get("progress") or None
            prompt = _number(timings.get("prompt_n")) + _number(timings.get("cache_n"))
            prompt = prompt or (progress or {}).get("total") or 0
            estimated = not prompt
            if estimated:
                prompt = sum(_number(self.sizes.get(k)) for k in ("system", "notes", "tools", "history"))
                prompt //= CHARS_PER_TOKEN
            return {
                "version": self.version,
                "seconds": at,
                "phase": self.phase,
                "detail": self.detail,
                "phase_seconds": max(0.0, at - self.phase_at),
                "round": r.get("n", 0),
                "thinking": thinking,
                "answering": answering,
                "speed": round(speed, 1),
                "budget": self.budget,
                "context": self.context,
                "context_used": int(prompt + thinking + answering),
                "estimated": estimated,
                "progress": dict(progress) if progress else None,
                "steps": steps,
                "reply": self.reply,
                "reply_round": r.get("n", 0),
                "answer_now": self.answer_now,
                "model": self.model,
                "loading": self.loading,
                "left_out": self.sizes.get("left_out", 0),
                "outcome": self.outcome,
            }

    def view(self):
        """(version, steps, reply, seconds): the whole run as it stands, for simple readers."""
        with self.lock:
            steps = [{k: v for k, v in s.items() if k != "v"} for s in self.steps]
            at = self._now() if self.ended is None else self.ended
            return self.version, copy.deepcopy(steps), self.reply.strip(), at

    def record(self):
        """The whole run, to keep with the answer."""
        with self.lock:
            at = self._now() if self.ended is None else self.ended
            return {
                "version": 2,
                "id": self.id,
                "started_at": self.started_at,
                "ended_at": self.started_at + int(at * 1000),
                "seconds": round(at, 1),
                "outcome": self.outcome or "stopped",
                "error": self.error,
                "model": self.model,
                "build": self.build,
                "level": self.level,
                "budget": self.budget,
                "context": self.context,
                "answer_now": self.answer_now,
                "sizes": copy.deepcopy(self.sizes),
                "rounds": copy.deepcopy(
                    [{k: v for k, v in r.items() if k not in ("timings", "usage")} for r in self.rounds]
                ),
                "steps": [{k: copy.deepcopy(v) for k, v in s.items() if k != "v"} for s in self.steps],
                "inspect": copy.deepcopy(self.inspect),
            }


# Kept runs ----------------------------------------------------------------------------------


def step_seconds(step):
    start, end = step.get("start"), step.get("end")
    return max(0.0, end - start) if isinstance(start, (int, float)) and isinstance(end, (int, float)) else 0.0


def step_title(step):
    kind = step.get("kind")
    if kind == "think":
        return headline(step.get("text", ""))
    if kind == "answer":
        return "Wrote the answer"
    return " ".join(str(step.get("text") or "").split())[:200]


def row(step, index):
    """A step without its long parts, for the folded timeline kept with the conversation."""
    found = {
        "index": index,
        "kind": step.get("kind", "think"),
        "round": step.get("round", 1),
        "title": step_title(step),
        "seconds": round(step_seconds(step), 2),
        "tokens": step.get("tokens", 0),
    }
    for key in ("name", "error", "budget_hit", "cut", "tone", "proposals", "size"):
        if step.get(key):
            found[key] = step[key]
    return found


def summary(record):
    """The short form of a run kept with the conversation: totals and one row per step."""
    rounds, steps = record.get("rounds") or [], record.get("steps") or []
    thinking = sum(r.get("thinking_tokens", 0) for r in rounds)
    answering = sum(r.get("answer_tokens", 0) for r in rounds)
    timed = [r for r in rounds if r.get("speed")]
    speed = sum(r["speed"] for r in timed) / len(timed) if timed else 0
    first = next((r["first_word"] for r in rounds if r.get("first_word") is not None), None)
    return {
        "run": record.get("id", ""),
        "seconds": record.get("seconds", 0),
        "outcome": record.get("outcome", ""),
        "error": record.get("error", ""),
        "model": record.get("model", ""),
        "level": record.get("level", "normal"),
        "answer_now": record.get("answer_now", ""),
        "thoughts": sum(s.get("kind") == "think" for s in steps),
        "tools": sum(s.get("kind") == "tool" for s in steps),
        "rounds": len(rounds),
        "thinking_tokens": thinking,
        "answer_tokens": answering,
        "speed": round(speed, 1),
        "first_word": first,
        "estimated": any(r.get("estimated") for r in rounds),
        "budget_hit": any(r.get("budget_hit") for r in rounds),
        "left_out": (record.get("sizes") or {}).get("left_out", 0),
        "per_round": [
            {
                k: r.get(k)
                for k in (
                    "n",
                    "prompt_tokens",
                    "cached_tokens",
                    "prompt_ms",
                    "thinking_tokens",
                    "answer_tokens",
                    "speed",
                    "finish",
                    "sent",
                    "first_byte",
                    "first_word",
                    "ended",
                    "estimated",
                )
            }
            for r in rounds
        ],
        "rows": [row(s, i) for i, s in enumerate(steps)],
    }


def legacy_steps(steps):
    """Steps kept by DayFrame before runs (kind and text only) as steps of a run."""
    found = []
    for step in steps or []:
        kind = step.get("kind", "think")
        found.append({"kind": "tool" if kind == "tool" else kind, "round": 1, "text": step.get("text", "")})
    return found


def summary_steps(item):
    """A thinking item's steps from its kept summary (titles only), for when its run was
    removed or never kept."""
    return [{**r, "text": r.get("title", "")} for r in (item.get("summary") or {}).get("rows", [])]


def size(record):
    return len(json.dumps(record, ensure_ascii=False).encode("utf-8"))


def fit(record, limit=MAX_RUN_BYTES):
    """The run made small enough to keep: the Inspector's data goes first, then the longest
    texts are cut in the middle, with a note where."""
    record = copy.deepcopy(record)
    if size(record) <= limit:
        return record
    record["inspect"] = None
    while size(record) > limit:
        longest, field = None, ""
        for step in record["steps"]:
            for key in ("text", "result"):
                if isinstance(step.get(key), str) and (
                    longest is None or len(step[key]) > len(longest[field])
                ):
                    longest, field = step, key
        if longest is None or len(longest[field]) < 2000:
            break
        text = longest[field]
        keep = len(text) // 4
        longest[field] = text[:keep] + CUT_NOTE + text[-keep:]
        longest["cut_to_keep"] = True
    return record


def markdown(chat, runs=None, thinking=True, tools=True):
    """A conversation as Markdown, for Export and Copy: the owner's messages, the answers and,
    if asked, each answer's thinking as quoted blocks and its tool calls."""
    runs = runs or {}
    lines = ["# " + (chat.get("title") or "Conversation"), ""]
    for item in chat.get("items", []):
        kind = item.get("type")
        if kind == "user":
            lines += ["**You:**", "", item.get("text", ""), ""]
        elif kind == "assistant":
            lines += ["**Local AI:**", "", item.get("text", ""), ""]
        elif kind in ("note", "error"):
            lines += ["_" + item.get("text", "") + "_", ""]
        elif kind == "thinking" and (thinking or tools):
            run = runs.get(item.get("run")) if item.get("run") else None
            steps = (run or {}).get("steps") or legacy_steps(item.get("steps")) or summary_steps(item)
            lines += steps_markdown(steps, thinking, tools)
    return "\n".join(lines).rstrip() + "\n"


def steps_markdown(steps, thinking=True, tools=True):
    lines = []
    for step in steps:
        kind = step.get("kind")
        if kind == "think" and thinking:
            lines += ["> **Thought:** " + headline(step.get("text", "")), ">"]
            lines += ["> " + line if line else ">" for line in step.get("text", "").strip().splitlines()]
            lines.append("")
        elif kind == "tool" and tools:
            lines.append("- Tool `" + (step.get("name") or "") + "`: " + step.get("text", ""))
            if step.get("arguments"):
                lines.append("  - Asked: `" + json.dumps(step["arguments"], ensure_ascii=False) + "`")
            if step.get("error"):
                lines.append("  - Error: " + step["error"])
            lines.append("")
        elif kind == "note" and thinking:
            lines += ["> " + step.get("text", ""), ""]
    return lines
