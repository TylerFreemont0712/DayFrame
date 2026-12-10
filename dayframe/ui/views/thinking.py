"""The Assistant page's thinking: what an answer is doing now and what it did.

RunView shows one answer's run (integrations/trace.py). While the answer is written it has a
status line (the phase with its numbers), meters for the thinking budget and the context, and
Answer now and Stop; the timeline grows as the run's changes() arrive, and only new text is
added to what is shown. Afterwards it folds to one summary line. Each row of the timeline is a
thought, a tool call, a note, an event or the answer; it opens with a click, Enter or Space, and
its body is built only when it is first opened. Built by ui/window/assistant.py.
"""

from __future__ import annotations

import json
import re
from datetime import date

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
)

from ...integrations import trace as T
from ..theme import CURRENT, icon
from ..widgets import button, label

ICONS = {
    "think": "lightbulb",
    "tool": "search",
    "write": "pen",
    "note": "comment-dots",
    "answer": "pen-nib",
    "event": "info-circle",
    "warning": "exclamation-triangle",
}
KIND_NAMES = {"think": "Thought", "tool": "Tool", "note": "Note", "answer": "Answer", "event": "Note"}
PHASE_ICONS = {
    "connecting": "plug",
    "loading": "hourglass-half",
    "reading": "book-reader",
    "thinking": "lightbulb",
    "tool_call": "tools",
    "tool": "search",
    "answering": "pen-nib",
    "finishing": "check",
    "done": "check",
}
# A thought longer than this opens at its first and last paragraphs, with "Show all" between.
LONG_THOUGHT = 6000
# Characters of a tool result shown before "Show full".
RESULT_PREVIEW = 2000
# The live thought shows at most this many lines and scrolls inside; the live answer more.
LIVE_LINES = 12
REPLY_LINES = 30
CURSOR = "▍"
BUDGET_WARN = 0.85
CONTEXT_WARN = 0.85


# Words ------------------------------------------------------------------------------------


def seconds_text(seconds):
    seconds = float(seconds or 0)
    if seconds < 10:
        return ("%.1f s" % seconds).replace(".0 s", " s")
    seconds = int(seconds)
    if seconds < 60:
        return "%d s" % seconds
    return "%d min %02d s" % (seconds // 60, seconds % 60)


def count_text(number):
    return "{:,}".format(int(number or 0))


def plural(number, word, many=None):
    return "%s %s" % (count_text(number), word if number == 1 else many or word + "s")


def size_text(size):
    size = int(size or 0)
    if size < 1024:
        return "%d B" % size
    if size < 1024 * 1024:
        return "%.1f KB" % (size / 1024)
    return "%.1f MB" % (size / 1024 / 1024)


def phase_text(c, model=""):
    """What the live status line says, from a run's changes()."""
    phase, timer = c["phase"], seconds_text(c["phase_seconds"])
    speed = " · %s tok/s" % count_text(round(c["speed"])) if c.get("speed") else ""
    if c.get("answer_now") and phase in ("connecting", "loading", "reading", "thinking"):
        return "Answering now from what it has so far… " + timer
    if phase == "connecting":
        return "Connecting to the local AI… " + timer
    if phase == "loading":
        return "Loading %s… %s" % (model or "the model", timer)
    if phase == "reading":
        progress = c.get("progress") or {}
        if progress.get("total"):
            share = int(100 * progress["processed"] / progress["total"])
            return "Reading the conversation · %s tokens · %d%%" % (count_text(progress["total"]), share)
        return "Reading the conversation… " + timer
    if phase == "thinking":
        tokens = c["thinking"]
        amount = (
            "%s of %s tokens" % (count_text(tokens), count_text(c["budget"]))
            if c.get("budget")
            else plural(tokens, "token")
        )
        return "Thinking · %s%s · %s" % (amount, speed, timer)
    if phase == "tool_call":
        return "Preparing to use %s… %s" % (c.get("detail") or "a tool", timer)
    if phase == "tool":
        return "%s… %s" % (c.get("detail") or "Using a tool", timer)
    if phase == "answering":
        return "Writing the answer · %s%s" % (plural(c["answering"], "token"), speed)
    if phase == "finishing":
        return "Finishing…"
    return ""


def summary_text(s):
    """The folded line: "Thought for 41 s · 3 thoughts · 2 tools · 1,820 thinking tokens · 14 tok/s"."""
    outcome = s.get("outcome") or "answered"
    took = seconds_text(s.get("seconds"))
    lead = {
        "stopped": "Stopped after ",
        "failed": "Failed after ",
        "interrupted": "Interrupted after ",
        "closed": "Closed after ",
    }.get(outcome)
    if lead is None:
        lead = "Thought for " if s.get("thoughts") else "Worked for "
    parts = [lead + took]
    if s.get("legacy"):
        parts.append(plural(len(s.get("rows") or []), "step"))
        return " · ".join(parts)
    if s.get("thoughts"):
        parts.append(plural(s["thoughts"], "thought"))
    if s.get("tools"):
        parts.append(plural(s["tools"], "tool"))
    if s.get("thinking_tokens"):
        parts.append(
            ("≈" if s.get("estimated") else "") + count_text(s["thinking_tokens"]) + " thinking tokens"
        )
    if s.get("speed"):
        parts.append("%s tok/s" % count_text(round(s["speed"])))
    if s.get("budget_hit"):
        parts.append("cut at the thinking budget")
    return " · ".join(parts)


def footer_text(s):
    """The muted line under an answer: "Qwen3.8-27B · 41 s · first word after 6 s · 310 tokens"."""
    parts = []
    if s.get("model"):
        parts.append(s["model"])
    if s.get("level") and s["level"] != "normal":
        parts.append(T.LEVEL_NAMES.get(s["level"], s["level"]) + " thinking")
    parts.append(seconds_text(s.get("seconds")))
    if s.get("first_word") is not None:
        parts.append("first word after " + seconds_text(s["first_word"]))
    if s.get("answer_tokens"):
        parts.append(plural(s["answer_tokens"], "token"))
    return " · ".join(parts)


def footer_details(s):
    """The footer's tooltip: the numbers of each round."""
    lines = []
    for r in s.get("per_round") or []:
        bits = ["Round %d" % r["n"]]
        if r.get("prompt_tokens"):
            text = "read %s tokens" % count_text(r["prompt_tokens"])
            if r.get("cached_tokens"):
                text += " (%s cached)" % count_text(r["cached_tokens"])
            if r.get("prompt_ms"):
                text += " in " + seconds_text(r["prompt_ms"] / 1000)
            bits.append(text)
        if r.get("thinking_tokens"):
            bits.append("thought %s tokens" % count_text(r["thinking_tokens"]))
        if r.get("answer_tokens"):
            bits.append("wrote %s tokens" % count_text(r["answer_tokens"]))
        if r.get("speed"):
            bits.append("%s tok/s" % count_text(round(r["speed"])))
        if r.get("finish"):
            bits.append(
                {
                    "tool_calls": "used tools",
                    "stop": "done",
                    "cut": "cut short",
                    "repeat": "stopped repeating",
                }.get(r["finish"], r["finish"])
            )
        lines.append(" · ".join(bits))
    if s.get("left_out"):
        lines.append(plural(s["left_out"], "older message") + " left out to fit the context")
    return "\n".join(lines)


def step_meta(step):
    """The meta line of a row: duration, tokens and marks."""
    kind = step.get("kind")
    seconds = step.get("seconds")
    if seconds is None:
        seconds = T.step_seconds(step)
    bits = []
    if kind != "event" and (seconds or kind == "tool") and ("start" in step or "seconds" in step):
        bits.append(seconds_text(seconds))
    if kind in ("think", "answer") and step.get("tokens"):
        bits.append(plural(step["tokens"], "token"))
    if kind == "tool" and step.get("size"):
        bits.append(size_text(step["size"]))
    if step.get("budget_hit"):
        bits.append("cut at the thinking budget")
    if step.get("cut") == "owner":
        bits.append("cut short: Answer now")
    elif step.get("cut") == "budget":
        bits.append("ended at Quick's budget")
    elif step.get("cut") == "repeat":
        bits.append("cut: it began repeating itself")
    if step.get("error"):
        bits.append("failed")
    return " · ".join(bits)


def row_title(step, live=False):
    kind = step.get("kind")
    if "title" in step and not live:
        return step["title"]
    if kind == "think":
        return (
            T.live_headline(step.get("text", ""))
            if live and not step.get("done")
            else T.headline(step.get("text", ""))
        )
    return T.step_title(step)


def caps_text(caps, levels=None):
    """What a capability check found, in words, for Settings."""
    if not caps:
        return (
            "Not checked yet. DayFrame checks what the local server supports after the first "
            "answer from a model, or with Check what it supports."
        )
    server = caps.get("server")
    lines = [
        ("llama.cpp" + (" (" + caps["build"] + ")" if caps.get("build") else ""))
        if server == "llama.cpp"
        else "An OpenAI-compatible server"
    ]
    if caps.get("model"):
        lines[0] += " with " + caps["model"]
    if caps.get("context"):
        lines.append("context of %s tokens" % count_text(caps["context"]))
    if caps.get("probed"):
        lines.append("streams its thinking" if caps.get("thinks") else "does not stream thinking")
        lines.append("can switch thinking off" if caps.get("thinking_off") else "cannot switch thinking off")
        lines.append(
            "takes a thinking budget per answer (%s)" % caps["budget_field"]
            if caps.get("budget_field")
            else "no thinking budget per answer (LLMLauncher's settings set it)"
        )
        reports = [k for k in ("progress", "timings", "usage") if caps.get(k)]
        if reports:
            lines.append("reports " + ", ".join({"progress": "prompt progress"}.get(k, k) for k in reports))
    else:
        lines.append("the full check runs after the first answer")
    text = "; ".join(lines) + "."
    if levels:
        text += " Thinking levels: " + ", ".join(T.LEVEL_NAMES[k] for k in levels) + "."
    return text


def live_plain(text):
    """A thought being written, shown as plain text without Markdown's bold and heading marks.
    A mark still being written at the end is held back, so the shown text only grows."""
    text = re.sub(r"\*\*|__", "", text)
    text = re.sub(r"(?m)^#{1,6}[ \t]+", "", text)
    return text.rstrip("*#")


# Code, existing links and web addresses stay as written; ticket keys and dates outside them
# become links.
_CODE = re.compile(r"(```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|`[^`\n]+`)", re.S)
_LINKABLE = re.compile(
    r"(?P<link>!?\[[^\]\n]*\]\([^)\n]*\)|<[a-z]+:[^>\s]+>|https?://[^\s)>\]]+)"
    r"|(?<![\w-])(?P<key>[A-Za-z0-9_]{1,16}-[0-9A-Fa-f]{6})(?![\w-])"
    r"|(?<![\w-])(?P<day>\d{4}-\d{2}-\d{2})(?![\w-])"
)


def link_answer(text, keys):
    """An answer's Markdown with ticket keys (keys: {"WRK-1A2B3C": ticket id}) and ISO dates
    turned into dayframe:ticket/<id> and dayframe:day/<date> links, outside code and links."""

    def swap(match):
        if match["key"]:
            ticket = keys.get(match["key"].upper())
            return "[%s](dayframe:ticket/%s)" % (match["key"], ticket) if ticket else match[0]
        if match["day"]:
            try:
                date.fromisoformat(match["day"])
            except ValueError:
                return match[0]
            return "[%s](dayframe:day/%s)" % (match["day"], match["day"])
        return match[0]

    parts = _CODE.split(text or "")
    return "".join(part if index % 2 else _LINKABLE.sub(swap, part) for index, part in enumerate(parts))


def pretty(text):
    """A tool's JSON, indented, or the text as it is when it is not JSON."""
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(text or "")


def legacy_summary(item):
    """A summary for thinking kept before runs (steps of kind and text only)."""
    steps = T.legacy_steps(item.get("steps"))
    found = T.summary({"steps": steps, "seconds": item.get("seconds", 0), "outcome": "answered"})
    found["legacy"] = True
    for row in found["rows"]:
        row.pop("seconds", None)
    return found, steps


# Widgets ----------------------------------------------------------------------------------


class TextView(QTextBrowser):
    """Read-only text, as tall as its text up to max_height, then scrolling inside. add() puts
    text at the end without setting the whole text again; with cursor a mark shows where the
    text is being written."""

    def __init__(self, text="", markdown=True, max_height=0, name="thinkingText", cursor=False, mono=False):
        super().__init__()
        self.setObjectName(name)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setTextInteractionFlags(Qt.TextBrowserInteraction | Qt.TextSelectableByKeyboard)
        self.document().setDocumentMargin(2)
        if mono:
            font = self.font()
            font.setFamily(CURRENT["mono"])
            font.setStyleHint(QFont.Monospace)
            self.setFont(font)
        self.max_height = max_height
        self.cursor_mark = cursor
        self.marked = False
        self.following = True
        self.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        self.set_text(text, markdown)

    def _scrolled(self, value):
        bar = self.verticalScrollBar()
        self.following = value >= bar.maximum() - 4

    def set_text(self, text, markdown=False):
        self.marked = False
        if markdown:
            self.setMarkdown(text)
        else:
            self.setPlainText(text)
        if self.cursor_mark:
            self.add("")
        self.fit()
        if self.following:
            bar = self.verticalScrollBar()
            bar.setValue(bar.maximum())

    def add(self, text):
        follow = self.following
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.End)
        if self.marked:
            cursor.deletePreviousChar()
        # Only the new text is laid out; the height follows through documentSizeChanged.
        cursor.insertText(text + (CURSOR if self.cursor_mark else ""))
        self.marked = self.cursor_mark
        if follow:
            bar = self.verticalScrollBar()
            bar.setValue(bar.maximum())

    def finish(self):
        """Take the writing mark away."""
        if self.marked:
            cursor = QTextCursor(self.document())
            cursor.movePosition(QTextCursor.End)
            cursor.deletePreviousChar()
            self.marked = False
        self.cursor_mark = False

    def fit(self, size=None):
        # A view as tall as its text never needs its own scroll bar; one that came and went
        # would change the width the text wraps at, and with it the height.
        bar = Qt.ScrollBarAsNeeded if self.max_height else Qt.ScrollBarAlwaysOff
        if self.verticalScrollBarPolicy() != bar:
            self.setVerticalScrollBarPolicy(bar)
        document = self.document()
        width = self.viewport().width()
        # Setting the width lays the whole text out again, so only when it changed.
        if width > 20 and abs(document.textWidth() - width) > 0.5:
            document.setTextWidth(width)
        # Not the size documentSizeChanged passes in: Qt lays a long text out in stages and
        # reports the height of the part done so far. Going by it the view shrank, its scroll
        # bar came, the text wrapped again and the view grew back, over and over, and the
        # window stopped responding. document.size() finishes the layout first.
        height = int(document.size().height()) + 4
        if self.max_height:
            height = min(height, self.max_height)
        if height != self.height():
            self.setFixedHeight(max(height, self.fontMetrics().height() + 4))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self._refit)

    def _refit(self):
        try:
            self.fit()
        except RuntimeError:
            pass

    def lines(self, count):
        return count * self.fontMetrics().lineSpacing() + 8

    def mark_found(self, text):
        """Highlight every place the text occurs (case ignored) and show the first; returns how
        many there are. An empty text clears the marks."""
        marks = []
        if text:
            color = QColor(CURRENT["accent"])
            color.setAlpha(90)
            cursor = self.document().find(text, 0)
            while not cursor.isNull():
                mark = QTextEdit.ExtraSelection()
                mark.cursor = cursor
                mark.format.setBackground(color)
                marks.append(mark)
                cursor = self.document().find(text, cursor)
        self.setExtraSelections(marks)
        place = QTextCursor(marks[0].cursor) if marks else self.textCursor()
        place.clearSelection()
        self.setTextCursor(place)
        if marks:
            self.ensureCursorVisible()
        return len(marks)


class Meter(QProgressBar):
    """A thin bar for the thinking budget or the context; amber near its end."""

    def __init__(self, name):
        super().__init__()
        self.setObjectName("thinkingMeter")
        self.setAccessibleName(name)
        self.setTextVisible(False)
        self.setFixedHeight(4)
        self.setRange(0, 1000)
        self.warned = None

    def show_share(self, share, warn):
        self.setValue(int(1000 * max(0.0, min(1.0, share))))
        warned = share >= warn
        if warned != self.warned:
            self.warned = warned
            color = CURRENT["warning"] if warned else CURRENT["accent"]
            self.setStyleSheet(
                "QProgressBar { background:%s; border:0; border-radius:2px; } "
                "QProgressBar::chunk { background:%s; border-radius:2px; }" % (CURRENT["raised"], color)
            )


class StatusLine(QFrame):
    """The live answer's phase with its numbers, and the budget and context meters."""

    def __init__(self):
        super().__init__()
        self.setObjectName("thinkingStatusLine")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 2)
        layout.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.mark = QLabel()
        top.addWidget(self.mark, 0, Qt.AlignTop)
        self.text = QLabel()
        self.text.setObjectName("thinkingStatus")
        self.text.setWordWrap(True)
        self.text.setAccessibleName("What the local AI is doing now")
        top.addWidget(self.text, 1)
        layout.addLayout(top)
        meters = QHBoxLayout()
        meters.setSpacing(10)
        self.budget_label = label("Thinking budget", "muted")
        self.budget = Meter("Thinking budget used")
        self.context_label = label("Context", "muted")
        self.context = Meter("Context used")
        for word, meter in ((self.budget_label, self.budget), (self.context_label, self.context)):
            meters.addWidget(word)
            meters.addWidget(meter, 1)
        layout.addLayout(meters)
        self.left_out = label("", "warning")
        self.left_out.setWordWrap(True)
        self.left_out.setVisible(False)
        layout.addWidget(self.left_out)
        self.phase = None

    def show_changes(self, c, model="", sizes=None):
        if c["phase"] != self.phase:
            self.phase = c["phase"]
            self.mark.setPixmap(icon(PHASE_ICONS.get(c["phase"], "circle"), CURRENT["accent"]).pixmap(12, 12))
        self.text.setText(phase_text(c, model))
        budget = c.get("budget") or 0
        shown = bool(budget) and c["thinking"] > 0
        self.budget_label.setVisible(shown)
        self.budget.setVisible(shown)
        if shown:
            self.budget.show_share(c["thinking"] / budget, BUDGET_WARN)
            self.budget.setToolTip(
                "%s of %s thinking tokens" % (count_text(c["thinking"]), count_text(budget))
            )
        context = c.get("context") or 0
        self.context_label.setVisible(bool(context))
        self.context.setVisible(bool(context))
        if context:
            share = c["context_used"] / context
            self.context.show_share(share, CONTEXT_WARN)
            tip = "%s%s of %s tokens of context" % (
                "About " if c.get("estimated") else "",
                count_text(c["context_used"]),
                count_text(context),
            )
            if share >= CONTEXT_WARN:
                tip += (
                    "\nThe conversation is close to what the model can read; older messages will be left out."
                )
            self.context.setToolTip(tip)
        left = c.get("left_out") or 0
        self.left_out.setVisible(bool(left))
        if left:
            self.left_out.setText(plural(left, "older message") + " left out so the conversation fits")
            titles = (sizes or {}).get("left_titles") or []
            self.left_out.setToolTip("\n".join("· " + t for t in titles))


class StepRow(QFrame):
    """One row of the timeline: icon, title and meta, and a body that opens and closes."""

    def __init__(self, view, index, step, text="", live=False):
        super().__init__()
        self.view, self.index, self.step, self.text, self.live = view, index, dict(step), text, live
        self.setObjectName("stepRow")
        self.body = None
        self.live_text = None
        self.shown = ""
        self.opened = False
        self.drawn = self.chevron_drawn = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.chevron = QLabel()
        head.addWidget(self.chevron, 0, Qt.AlignTop)
        self.mark = QLabel()
        head.addWidget(self.mark, 0, Qt.AlignTop)
        self.title = QLabel()
        self.title.setObjectName("stepTitle")
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.PlainText)
        head.addWidget(self.title, 1)
        self.meta = QLabel()
        self.meta.setObjectName("stepMeta")
        head.addWidget(self.meta, 0, Qt.AlignTop)
        layout.addLayout(head)
        self.holder = QVBoxLayout()
        self.holder.setContentsMargins(36, 0, 0, 4)
        layout.addLayout(self.holder)
        if self.has_body():
            self.setFocusPolicy(Qt.StrongFocus)
            self.setCursor(Qt.PointingHandCursor)
        self.refresh()

    def kind(self):
        return self.step.get("kind", "think")

    def has_body(self):
        if self.kind() in ("think", "note"):
            return True
        return self.kind() == "tool"

    def refresh(self):
        step = {**self.step, "text": self.text} if self.live else self.step
        kind = self.kind()
        glyph = ICONS.get(kind, "circle")
        color = None
        if kind == "tool" and (
            self.step.get("proposals") or str(self.step.get("title", "")).startswith("Proposed")
        ):
            glyph = ICONS["write"]
        if self.step.get("error") or self.step.get("tone") == "warning":
            glyph, color = ICONS["warning"], CURRENT["warning"]
        if (glyph, color) != self.drawn:
            self.drawn = (glyph, color)
            self.mark.setPixmap(icon(glyph, color).pixmap(12, 12))
        self.title.setText(row_title(step, self.live))
        self.title.setStyleSheet("font-style: italic;" if kind == "think" else "")
        meta = step_meta(self.step)
        self.meta.setText(meta)
        self.meta.setStyleSheet("color:%s;" % CURRENT["warning"] if self.step.get("error") else "")
        self.update_chevron()
        name = "%s: %s" % (KIND_NAMES.get(kind, "Step"), self.title.text())
        self.setAccessibleName(name + (", " + meta if meta else ""))

    def update_chevron(self):
        if self.has_body():
            if self.chevron_drawn == self.opened:
                return
            self.chevron_drawn = self.opened
            self.chevron.setPixmap(icon("chevron-down" if self.opened else "chevron-right").pixmap(10, 10))
        else:
            self.chevron.setFixedWidth(10)

    def follow(self, meta, add, replace):
        """New data for a live row: its step without the text, and the text to add or set."""
        self.step.update(meta)
        self.text = add if replace else self.text + add
        if self.body is not None and isinstance(self.live_text, TextView):
            shown = live_plain(self.text)
            if shown.startswith(self.shown):
                if len(shown) > len(self.shown):
                    self.live_text.add(shown[len(self.shown) :])
            else:
                self.live_text.set_text(shown)
            self.shown = shown
        self.refresh()

    def toggle(self):
        self.set_open(not self.opened)

    def set_open(self, opened):
        if not self.has_body() or opened == self.opened:
            return
        self.opened = opened
        if opened and self.body is None:
            self.build_body()
        if self.body is not None:
            self.body.setVisible(opened)
        self.update_chevron()

    def build_body(self):
        self.body = QFrame()
        self.body.setObjectName("stepBody")
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.live_text = None
        if self.live:
            step = {**self.step, "text": self.text}
        else:
            step = self.view.full_step(self.index)
        if step is None:
            note = label("The full thinking of this answer was removed to save space.", "muted")
            note.setWordWrap(True)
            layout.addWidget(note)
        elif self.kind() == "tool":
            self.tool_body(layout, step)
        elif self.live and self.kind() == "think":
            self.shown = live_plain(self.text)
            self.live_text = TextView(self.shown, markdown=False)
            self.live_text.max_height = self.live_text.lines(LIVE_LINES)
            self.live_text.fit()
            layout.addWidget(self.live_text)
        else:
            self.text_body(layout, step.get("text", ""))
        self.holder.addWidget(self.body)

    def text_body(self, layout, text):
        paragraphs = [p for p in text.strip().split("\n\n") if p.strip()]
        if len(text) > LONG_THOUGHT and len(paragraphs) > 6:
            head = TextView("\n\n".join(paragraphs[:2]))
            tail = TextView("\n\n".join(paragraphs[-2:]))
            more = button("Show all (%s)" % plural(len(paragraphs), "paragraph"), None, "angle-double-down")

            def show_all():
                full = TextView(text)
                layout.replaceWidget(head, full)
                for widget in (head, more, tail):
                    widget.hide()
                    widget.deleteLater()

            more.clicked.connect(show_all)
            layout.addWidget(head)
            layout.addWidget(more, 0, Qt.AlignLeft)
            layout.addWidget(tail)
        else:
            layout.addWidget(TextView(text))

    def tool_body(self, layout, step):
        if step.get("raw"):
            layout.addWidget(label("The request could not be read as JSON:", "warning"))
            layout.addWidget(
                TextView(step["raw"], markdown=False, max_height=160, name="thinkingData", mono=True)
            )
        elif step.get("arguments") is not None:
            layout.addWidget(label("Asked", "muted"))
            asked = json.dumps(step.get("arguments") or {}, ensure_ascii=False, indent=2)
            layout.addWidget(TextView(asked, markdown=False, max_height=160, name="thinkingData", mono=True))
        result = step.get("result") or ""
        if result:
            layout.addWidget(label("Got back · " + size_text(step.get("size") or len(result)), "muted"))
            text = pretty(result)
            data = TextView(
                text[:RESULT_PREVIEW], markdown=False, max_height=220, name="thinkingData", mono=True
            )
            layout.addWidget(data)
            if len(text) > RESULT_PREVIEW:
                full = button("Show full", None, "angle-double-down")

                def show_full():
                    data.set_text(text)
                    data.max_height = 480
                    data.fit()
                    full.hide()

                full.clicked.connect(show_full)
                layout.addWidget(full, 0, Qt.AlignLeft)
        if step.get("error"):
            problem = label(step["error"], "warning")
            problem.setWordWrap(True)
            layout.addWidget(problem)
        actions = []
        for proposal in step.get("proposals") or []:
            go = button(
                "Go to proposal", lambda _=False, p=proposal: self.view.show_proposal(p), "arrow-right"
            )
            actions.append(go)
        copy = button("Copy", lambda: copy_text(tool_text(step)), "copy")
        copy.setToolTip("Copy what was asked and what came back")
        actions.append(copy)
        line = QHBoxLayout()
        for widget in actions:
            line.addWidget(widget)
        line.addStretch()
        layout.addLayout(line)

    def full(self):
        """This step with its long parts (None when its thinking was removed)."""
        return {**self.step, "text": self.text} if self.live else self.view.full_step(self.index)

    def mark_found(self, text):
        """Open the row and highlight the text in it."""
        self.set_open(True)
        found = 0
        for view in self.findChildren(TextView):
            found += view.mark_found(text)
        return found

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        step = self.full()
        what = {"think": "thought", "tool": "tool call"}.get(self.kind(), "step")
        one = menu.addAction(icon("copy"), "Copy this " + what)
        one.setEnabled(step is not None)
        one.triggered.connect(
            lambda: copy_text(tool_text(step) if self.kind() == "tool" else (step or {}).get("text", ""))
        )
        menu.addAction(icon("copy"), "Copy all thinking", self.view.copy_all)
        menu.exec(event.globalPos())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.toggle()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.position().y() <= self.title.geometry().bottom() + 4:
            self.toggle()
            event.accept()
            return
        super().mousePressEvent(event)


def tool_text(step):
    parts = ["Tool: " + (step.get("name") or "")]
    if step.get("raw"):
        parts.append("Asked (unreadable): " + step["raw"])
    else:
        parts.append("Asked: " + json.dumps(step.get("arguments") or {}, ensure_ascii=False, indent=2))
    if step.get("result"):
        parts.append("Got back: " + pretty(step["result"]))
    if step.get("error"):
        parts.append("Error: " + step["error"])
    return "\n".join(parts)


def copy_text(text):
    QGuiApplication.clipboard().setText(text)


class RunView(QFrame):
    """One answer's thinking: live (fed by follow()) or finished (from its summary's rows, with
    bodies loaded through loader() when first opened)."""

    def __init__(
        self,
        summary=None,
        live=False,
        opened=False,
        loader=None,
        on_toggle=None,
        on_stop=None,
        on_answer_now=None,
        on_proposal=None,
        model="",
        can_answer_now=True,
    ):
        super().__init__()
        self.summary = summary or {}
        self.live = live
        self.loader = loader
        self.loaded = None
        self.on_toggle = on_toggle
        self.on_proposal = on_proposal
        self.model = model
        self.version = -1
        self.seconds = 0.0
        self.texts = []
        self.rows = []
        self.round = 0
        self.reply_round = 0
        self.reply_text = ""
        self.sizes = {}
        self.setObjectName("assistantLive" if live else "assistantThinking")
        self.setAccessibleName("What the local AI is doing" if live else "What the local AI did")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.toggle = QToolButton()
        self.toggle.setObjectName("thinkingToggle")
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.setAutoRaise(True)
        self.toggle.setCursor(Qt.PointingHandCursor)
        self.toggle.clicked.connect(self.flip)
        top.addWidget(self.toggle)
        top.addStretch()
        self.answer_now = None
        self.stop = None
        if live and on_answer_now:
            self.answer_now = button("Answer now", on_answer_now, "forward")
            self.answer_now.setObjectName("answerNow")
            self.answer_now.setToolTip("End the thinking and answer from what it has so far")
            self.answer_now.setVisible(can_answer_now)
            top.addWidget(self.answer_now)
        if live and on_stop:
            self.stop = button("Stop", on_stop, "stop")
            self.stop.setToolTip("Stop the answer (Esc)")
            top.addWidget(self.stop)
        layout.addLayout(top)
        self.status = StatusLine() if live else None
        if self.status:
            layout.addWidget(self.status)
        self.timeline = QFrame()
        self.timeline.setObjectName("thinkingTimeline")
        self.timeline.setStyleSheet(
            "#thinkingTimeline { border: none; border-left: 2px solid %s; margin-left: 9px; }"
            % CURRENT["line"]
        )
        self.steps_layout = QVBoxLayout(self.timeline)
        self.steps_layout.setContentsMargins(8, 2, 0, 4)
        self.steps_layout.setSpacing(1)
        layout.addWidget(self.timeline)
        self.reply = None
        if live:
            self.reply = TextView("", markdown=False, name="thinkingReply", cursor=True)
            self.reply.max_height = self.reply.lines(REPLY_LINES)
            self.reply.setVisible(False)
            layout.addWidget(self.reply)
        self.timeline.setVisible(opened or live)
        if not live:
            for row in self.summary.get("rows") or []:
                self.add_row(row["index"] if "index" in row else len(self.rows), row)
        self.update_title()

    # The timeline ---------------------------------------------------------------------

    def add_row(self, index, step, text=""):
        n = step.get("round", 1) or 1
        if n > self.round:
            if self.round and (self.live or (self.summary.get("rounds") or 0) > 1):
                divider = QLabel("Round %d" % n)
                divider.setObjectName("roundDivider")
                divider.setStyleSheet("color:%s; margin-top:4px;" % CURRENT["muted"])
                self.steps_layout.addWidget(divider)
            self.round = n
        row = StepRow(self, index, step, text, self.live)
        self.steps_layout.addWidget(row)
        self.rows.append(row)
        return row

    def all_steps(self):
        """Every step with its long parts as far as they are kept (titles only when removed)."""
        steps = []
        for row in self.rows:
            step = row.full()
            steps.append(step if step is not None else {**row.step, "text": row.step.get("title", "")})
        return steps

    def copy_all(self):
        copy_text("\n".join(T.steps_markdown(self.all_steps())).strip())

    def full_step(self, index):
        """A finished step with its long parts, loaded with the run the first time it is asked for."""
        if self.loaded is None:
            self.loaded = (self.loader() if self.loader else None) or {}
        steps = self.loaded.get("steps") if isinstance(self.loaded, dict) else self.loaded
        if not steps or index >= len(steps):
            return None
        return steps[index]

    def show_proposal(self, proposal_id):
        if self.on_proposal:
            self.on_proposal(proposal_id)

    def is_open(self):
        # isHidden, not isVisible: the view may not be on screen yet.
        return not self.timeline.isHidden()

    def set_open(self, opened):
        if opened != self.is_open():
            self.flip()

    def flip(self):
        self.timeline.setVisible(not self.is_open())
        self.update_title()
        if self.on_toggle:
            self.on_toggle(self.is_open())

    def update_title(self):
        if self.live:
            thoughts = sum(r.kind() == "think" for r in self.rows)
            tools = sum(r.kind() == "tool" for r in self.rows)
            parts = ["Thinking… " + seconds_text(self.seconds)]
            if thoughts:
                parts.append(plural(thoughts, "thought"))
            if tools:
                parts.append(plural(tools, "tool"))
            text = " · ".join(parts)
        else:
            text = summary_text(self.summary)
        self.toggle.setText(text)
        self.toggle.setIcon(icon("chevron-down" if self.is_open() else "chevron-right"))

    # Following a live answer ---------------------------------------------------------------

    def known(self):
        return {"version": self.version, "texts": self.texts}

    def follow(self, c, sizes=None):
        """Show a run's changes() since this view last looked."""
        self.version = c["version"]
        self.seconds = c["seconds"]
        self.model = c.get("model") or self.model
        if self.status:
            self.status.show_changes(c, self.model, sizes)
        for index, meta, add, replace in c["steps"]:
            if index >= len(self.rows):
                row = self.add_row(index, meta, add)
                row.set_open(meta.get("kind") == "think" and self.is_open())
                self.texts.append(len(add))
            else:
                self.rows[index].follow(meta, add, replace)
                self.texts[index] = len(add) if replace else self.texts[index] + len(add)
        if self.reply is not None:
            reply = c.get("reply") or ""
            if c.get("reply_round") != self.reply_round or not reply.startswith(self.reply_text):
                self.reply_round = c.get("reply_round")
                self.reply.set_text(reply.lstrip())
                self.reply_text = reply
            elif len(reply) > len(self.reply_text):
                added = reply[len(self.reply_text) :]
                if not self.reply_text.strip():
                    added = added.lstrip()
                    self.reply.set_text(added)
                else:
                    self.reply.add(added)
                self.reply_text = reply
            self.reply.setVisible(bool(reply.strip()))
        if self.answer_now is not None:
            self.answer_now.setEnabled(not c.get("answer_now") and c["phase"] not in ("finishing", "done"))
        self.update_title()


class JumpChip(QPushButton):
    """ "Jump to latest" over the bottom of a scroll area while the owner reads above a live answer."""

    def __init__(self, area, on_click):
        super().__init__("Jump to latest", area)
        self.setObjectName("jumpLatest")
        self.setIcon(icon("arrow-down", CURRENT["accent_text"]))
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(
            "QPushButton#jumpLatest { background:%s; color:%s; border-radius:11px; padding:3px 12px; }"
            % (CURRENT["accent"], CURRENT["accent_text"])
        )
        self.clicked.connect(on_click)
        self.area = area
        area.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        if watched is self.area and event.type() == QEvent.Resize:
            self.place()
        return False

    def place(self):
        self.adjustSize()
        self.move((self.area.width() - self.width()) // 2, self.area.height() - self.height() - 12)
        self.raise_()

    def show_if(self, wanted):
        if wanted != self.isVisible():
            self.setVisible(wanted)
            if wanted:
                self.place()
