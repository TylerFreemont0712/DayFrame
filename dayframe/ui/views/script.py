"""The Scene view's script (D-138): a scene's lines read in order, each with its speaker in the
speaker's colour, the source and the translation in place. Clicking a line opens it in the line
panel beside the script; clicking a speaker's name opens their character profile.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..theme import CURRENT
from .segments import STATUS_NAMES


class ScriptLine(QFrame):
    def __init__(self, line, current, colour, choose, open_profile):
        super().__init__()
        self.line_id = line["id"]
        self.choose = choose
        self.setObjectName("scriptLine")
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Line %s" % line["key"])
        edge = CURRENT["accent"] if current else "transparent"
        fill = CURRENT.get("hover_fill", CURRENT["panel"]) if current else "transparent"
        self.setStyleSheet(
            "QFrame#scriptLine { border-left: 3px solid %s; background: %s; border-radius: 3px; }"
            % (edge, fill)
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(10)
        who = QLabel(line["speaker"] or "")
        who.setFixedWidth(110)
        who.setAlignment(Qt.AlignRight | Qt.AlignTop)
        who.setWordWrap(True)
        if line["speaker"]:
            who.setStyleSheet("color: %s; font-weight: 600;" % colour)
            who.setCursor(Qt.PointingHandCursor)
            who.setToolTip("Open %s's character profile" % line["speaker"])
            who.mousePressEvent = lambda _event, name=line["speaker"]: open_profile(name)
        elif line["class"] and line["class"] != "dialogue":
            who.setText("(%s)" % line["class"].replace("_", " "))
            who.setStyleSheet("color: %s; font-style: italic;" % CURRENT["muted"])
        layout.addWidget(who)
        words = QVBoxLayout()
        words.setSpacing(1)
        source = QLabel(line["source"])
        source.setWordWrap(True)
        source.setTextInteractionFlags(Qt.NoTextInteraction)
        words.addWidget(source)
        target = QLabel(line["target"] or "—")
        target.setWordWrap(True)
        status = STATUS_NAMES.get(line["status"], "Untranslated")
        target.setToolTip(status)
        ink = CURRENT["text"] if line["status"] == "approved" else CURRENT["muted"]
        target.setStyleSheet("color: %s;" % ink)
        words.addWidget(target)
        layout.addLayout(words, 1)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.choose(self.line_id)


class ScriptView(QWidget):
    def __init__(self, lines, current, colours, choose, open_profile):
        super().__init__()
        self.setAccessibleName("Scene script")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.rows = []
        for line in lines:
            colour = colours.get(line["speaker"] or "", CURRENT["accent"])
            row = ScriptLine(line, line["id"] == current, colour, choose, open_profile)
            self.rows.append(row)
            layout.addWidget(row)
        layout.addStretch()
