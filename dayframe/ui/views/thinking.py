"""The Assistant page's thinking section: the steps of an answer as a ladder.

While the model answers, the section is open and follows the answer's Trace (reasoning,
tools used, the reply being written). Once the reply is in, it folds to one line such as
"Thought for 14 s · 4 steps" and opens again on a click. Built by ui/window/assistant.py.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout

from ..theme import CURRENT, icon
from ..widgets import button

GLYPHS = {"think": "lightbulb", "tool": "search", "note": "comment-dots"}
# Reasoning is shown from its end while it is written, and cut after this many characters.
LIVE_TEXT = 1200
SHOWN_TEXT = 4000


def seconds_text(seconds):
    seconds = int(seconds or 0)
    if seconds < 60:
        return "%d s" % seconds
    return "%d min %02d s" % (seconds // 60, seconds % 60)


def step_text(step, live):
    text = step["text"].strip()
    if step["kind"] == "tool" and text.startswith("Proposed: "):
        return text
    if live and len(text) > LIVE_TEXT:
        return "…" + text[-LIVE_TEXT:].lstrip()
    if len(text) > SHOWN_TEXT:
        return text[:SHOWN_TEXT].rstrip() + "…"
    return text


class ThinkingSection(QFrame):
    def __init__(self, steps, seconds=0, opened=False, live=False, on_toggle=None, on_stop=None):
        super().__init__()
        self.live = live
        # The Trace version last shown (see DayFrame.follow_answer).
        self.version = -1
        self.on_toggle = on_toggle
        self.setObjectName("assistantLive" if live else "assistantThinking")
        self.setAccessibleName("What the local AI is doing" if live else "What the local AI did")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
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
        if live and on_stop:
            top.addWidget(button("Stop", on_stop, "stop"))
        layout.addLayout(top)
        self.ladder = QFrame()
        self.ladder.setObjectName("thinkingLadder")
        self.ladder.setStyleSheet(
            "#thinkingLadder { border: none; border-left: 2px solid %s; margin-left: 9px; }" % CURRENT["line"]
        )
        self.rungs = QVBoxLayout(self.ladder)
        self.rungs.setContentsMargins(12, 2, 0, 4)
        self.rungs.setSpacing(6)
        layout.addWidget(self.ladder)
        self.reply = QLabel()
        self.reply.setObjectName("thinkingReply")
        self.reply.setTextFormat(Qt.MarkdownText)
        self.reply.setWordWrap(True)
        self.reply.setVisible(False)
        layout.addWidget(self.reply)
        self.labels = []
        self.steps = []
        self.seconds = seconds
        self.ladder.setVisible(opened or live)
        self.show_steps(steps)
        self.update_title()

    def flip(self):
        self.ladder.setVisible(not self.ladder.isVisible())
        self.update_title()
        if self.on_toggle:
            self.on_toggle(self.ladder.isVisible())

    def update_title(self):
        count = len(self.steps)
        if self.live:
            text = "Thinking… " + seconds_text(self.seconds)
            if count:
                text += " · %d step%s" % (count, "" if count == 1 else "s")
        else:
            text = "Thought for %s · %d step%s" % (
                seconds_text(self.seconds),
                count,
                "" if count == 1 else "s",
            )
        self.toggle.setText(text)
        self.toggle.setIcon(icon("chevron-down" if self.ladder.isVisible() else "chevron-right"))

    def show_steps(self, steps):
        """Show these steps, changing only the rungs that differ."""
        if len(steps) < len(self.labels) or [s["kind"] for s in steps[: len(self.labels)]] != [
            s["kind"] for s in self.steps[: len(self.labels)]
        ]:
            while self.rungs.count():
                item = self.rungs.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self.labels = []
        for index, step in enumerate(steps):
            text = step_text(step, self.live)
            if index < len(self.labels):
                if self.labels[index].text() != text:
                    self.labels[index].setText(text)
                continue
            rung = QFrame()
            line = QHBoxLayout(rung)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            mark = QLabel()
            glyph = "pen" if step["text"].startswith("Proposed: ") else GLYPHS.get(step["kind"], "circle")
            mark.setPixmap(icon(glyph).pixmap(12, 12))
            line.addWidget(mark, 0, Qt.AlignTop)
            words = QLabel(text)
            words.setObjectName("thinkingStep")
            words.setWordWrap(True)
            words.setTextFormat(Qt.PlainText)
            words.setTextInteractionFlags(Qt.TextSelectableByMouse)
            words.setStyleSheet(
                "color: %s;%s" % (CURRENT["muted"], " font-style: italic;" if step["kind"] == "think" else "")
            )
            line.addWidget(words, 1)
            self.rungs.addWidget(rung)
            self.labels.append(words)
        self.steps = steps

    def follow(self, view):
        """Show the latest (version, steps, reply, seconds) from Trace.view()."""
        _, steps, reply, seconds = view
        self.seconds = seconds
        self.show_steps(steps)
        if reply:
            self.reply.setText(reply)
        self.reply.setVisible(bool(reply))
        self.update_title()
