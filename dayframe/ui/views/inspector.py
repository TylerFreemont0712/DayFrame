"""The Assistant's Inspector: exactly what one answer sent to the local model and got back.

Shown only when the owner turned the Inspector on (Settings > Integrations > Assistant thinking,
D-101); the run record (integrations/trace.py) then carries the system message, the history
after trimming, the tool list's size, the per-answer request fields and the server's raw
responses. The Context tab estimates where the prompt went from the sizes the run measured and
the prompt tokens each round reported. Opened from an answer's Copy menu in
ui/window/assistant.py; nothing here writes anything.
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHeaderView,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...integrations import trace as T
from ..theme import CURRENT
from ..widgets import button, error, label, row
from .thinking import copy_text, count_text, seconds_text, size_text

PARTS = (
    ("system", "System message", "who the assistant is, the date and its rules"),
    ("notes", "Proposal notes", "what became of earlier proposals"),
    ("tools", "Tool list", "the tools it may call, with their parameters"),
    ("history", "Conversation", "the messages sent after trimming"),
)
FINISH_NAMES = {
    "stop": "answered",
    "length": "length limit",
    "tool_calls": "tool calls",
    "cut": "Answer now",
    "repeat": "stopped repeating",
    "": "",
}


def context_rows(record):
    """[(part, what, characters, estimated tokens)] for the first round's prompt. Tokens are
    the prompt tokens the server reported, shared out by size, or a rough count by characters
    when the server reported none."""
    sizes = record.get("sizes") or {}
    total = sum(sizes.get(key, 0) for key, _, _ in PARTS)
    rounds = record.get("rounds") or []
    prompt = (rounds[0].get("prompt_tokens") or 0) if rounds else 0
    rows = []
    for key, name, what in PARTS:
        chars = sizes.get(key, 0)
        if key == "notes" and not chars:
            continue
        if key == "history":
            sent = sizes.get("messages", 0)
            what = "%d message%s sent" % (sent, "" if sent == 1 else "s")
            if sizes.get("left_out"):
                what += ", %d older left out" % sizes["left_out"]
        tokens = round(prompt * chars / total) if prompt and total else chars // T.CHARS_PER_TOKEN
        rows.append((name, what, chars, tokens))
    return rows


def round_rows(record):
    """[(round, prompt, cached, thinking, answer, read time, speed, ended by)] per model round."""
    rows = []
    for r in record.get("rounds") or []:
        rows.append(
            (
                ("Final " if r.get("final") else "") + str(r.get("n", "")),
                count_text(r.get("prompt_tokens")),
                count_text(r.get("cached_tokens")),
                count_text(r.get("thinking_tokens")),
                count_text(r.get("answer_tokens")),
                seconds_text((r.get("prompt_ms") or 0) / 1000) if r.get("prompt_ms") else "",
                "%.1f tok/s" % r["speed"] if r.get("speed") else "",
                FINISH_NAMES.get(r.get("finish") or "", r.get("finish") or ""),
            )
        )
    return rows


def history_text(messages):
    """The messages sent, one block each, with tool calls as indented JSON."""
    blocks = []
    for message in messages or []:
        role = message.get("role", "")
        head = "── " + role + (" (%s)" % message["tool_call_id"] if message.get("tool_call_id") else "")
        parts = [head]
        if message.get("content"):
            parts.append(str(message["content"]))
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            arguments = function.get("arguments") or ""
            try:
                arguments = json.dumps(json.loads(arguments), ensure_ascii=False, indent=2)
            except (TypeError, ValueError):
                pass
            parts.append("→ %s %s" % (function.get("name", ""), arguments))
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def responses_text(responses):
    return "\n\n".join(
        "── Round %d\n%s" % (index, text) for index, text in enumerate(responses or [], start=1)
    )


def inspector_text(record):
    """{tab name: text} for the plain-text tabs and Copy."""
    inspect = record.get("inspect") or {}
    tools = inspect.get("tool_names") or []
    request = inspect.get("extra") or {}
    return {
        "System message": inspect.get("system", ""),
        "Conversation sent": history_text(inspect.get("history")),
        "Tools and request": "%d tools, %s as sent:\n%s\n\nFields added to each request:\n%s"
        % (
            len(tools),
            size_text(inspect.get("tools") or 0),
            "\n".join("  " + name for name in tools),
            json.dumps(request, ensure_ascii=False, indent=2) if request else "  none",
        ),
        "Responses": responses_text(inspect.get("responses")),
    }


def table(headings, rows, stretch=0):
    made = QTableWidget(len(rows), len(headings))
    made.setHorizontalHeaderLabels(headings)
    made.verticalHeader().setVisible(False)
    made.setEditTriggers(QTableWidget.NoEditTriggers)
    made.setSelectionBehavior(QTableWidget.SelectRows)
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            item = QTableWidgetItem(value if isinstance(value, str) else count_text(value))
            if not isinstance(value, str) or c:
                item.setTextAlignment(
                    Qt.AlignVCenter | (Qt.AlignLeft if isinstance(value, str) else Qt.AlignRight)
                )
            made.setItem(r, c, item)
    header = made.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.Stretch)
    return made


class InspectorDialog(QDialog):
    def __init__(self, parent, record, title=""):
        super().__init__(parent)
        self.record = record
        self.setWindowTitle("Inspector" + (": " + title if title else ""))
        self.setObjectName("assistantInspector")
        self.setSizeGripEnabled(True)
        self.resize(760, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        rounds = record.get("rounds") or []
        facts = [
            record.get("model") or "",
            "thinking: " + T.LEVEL_NAMES.get(record.get("level"), record.get("level") or ""),
            "%d round%s" % (len(rounds), "" if len(rounds) == 1 else "s"),
            seconds_text(record.get("seconds")),
        ]
        if record.get("context"):
            facts.append("context of %s tokens" % count_text(record["context"]))
        heading = label(" · ".join(f for f in facts if f), "muted")
        heading.setObjectName("inspectorFacts")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("What the answer sent and received")
        self.tabs.addTab(self.context_tab(), "Context")
        self.texts = inspector_text(record)
        for name, text in self.texts.items():
            self.tabs.addTab(self.text_tab(text), name)
        layout.addWidget(self.tabs, 1)
        note = label(
            "This is kept on this device for the latest answers only and can quote your work.", "muted"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addWidget(
            row(
                button("Copy this tab", self.copy_tab, "copy"),
                button("Save as JSON…", self.save, "file-export"),
                None,
                button("Close", self.accept, "times", True),
            )
        )

    def context_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)
        parts = context_rows(self.record)
        layout.addWidget(label("Where the first round's prompt went", "section"))
        self.parts = table(
            ["Part", "What it holds", "Characters", "About tokens"],
            [(name, what, chars, tokens) for name, what, chars, tokens in parts],
            1,
        )
        self.parts.setAccessibleName("Where the prompt went")
        layout.addWidget(self.parts)
        layout.addWidget(label("Each round", "section"))
        self.rounds = table(
            ["Round", "Prompt", "Cached", "Thinking", "Answer", "Read in", "Speed", "Ended by"],
            round_rows(self.record),
            7,
        )
        self.rounds.setAccessibleName("Each round's numbers")
        layout.addWidget(self.rounds, 1)
        return page

    def text_tab(self, text):
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        font = view.font()
        font.setFamily(CURRENT["mono"])
        font.setStyleHint(QFont.Monospace)
        view.setFont(font)
        return view

    def tab_text(self):
        name = self.tabs.tabText(self.tabs.currentIndex())
        if name in self.texts:
            return self.texts[name]
        lines = ["\t".join(("Part", "What it holds", "Characters", "About tokens"))]
        lines += ["\t".join(str(v) for v in values) for values in context_rows(self.record)]
        lines += [
            "",
            "\t".join(("Round", "Prompt", "Cached", "Thinking", "Answer", "Read in", "Speed", "Ended by")),
        ]
        lines += ["\t".join(values) for values in round_rows(self.record)]
        return "\n".join(lines)

    def copy_tab(self):
        copy_text(self.tab_text())

    def save(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Save the Inspector's data", "answer.json", "JSON (*.json)"
        )
        if not path:
            return
        data = {k: self.record.get(k) for k in ("model", "level", "seconds", "sizes", "rounds", "inspect")}
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
        except OSError as exc:
            error(self, exc)
