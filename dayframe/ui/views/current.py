"""The Tickets page's Current view: one row per ticket that is being worked on or comes next.

Each row shows the stage symbol, key and title, the project and the next checklist step, a
progress meter (translated lines, checklist steps or tracked time against the estimate),
the due date and the everyday actions: start the timer, move to the next stage, open. One
click shows the ticket in the inspector and a double click opens its page, as on the board.
Built by ui/window/tickets.py; the window does the work.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QGridLayout, QSizePolicy, QWidget

from ...core import domain as D
from ...core import ticket_stats as S
from ..status import status_icon
from ..theme import CURRENT as C
from ..widgets import ElidingLabel, button, label

DUE_STYLE = {"overdue": "warning", "today": "warning", "soon": "count", "later": "muted"}


class Meter(QWidget):
    """A slim progress bar in the theme's colors; None draws an empty track."""

    def __init__(self, fraction):
        super().__init__()
        self.fraction = fraction
        self.setFixedHeight(6)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Progress" if fraction is None else "Progress %d%%" % round(fraction * 100))

    def sizeHint(self):
        return QSize(120, 6)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        track = QRectF(self.rect())
        p.setBrush(QColor(C["line"]))
        p.drawRoundedRect(track, 3, 3)
        if self.fraction:
            done = QRectF(track.left(), track.top(), max(6.0, track.width() * self.fraction), track.height())
            p.setBrush(QColor(C["accent"]))
            p.drawRoundedRect(done, 3, 3)
        p.end()


class CurrentRow(QFrame):
    def __init__(self, window, ticket, today, running=False):
        super().__init__()
        self.window, self.ticket = window, ticket
        t = ticket
        self.setObjectName("panel")
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(window.ticket_key(t) + " " + t["title"])
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 7, 8, 7)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        stage = label("")
        stage.setPixmap(status_icon(t["status"]).pixmap(16, 16))
        stage.setToolTip(D.STATUS_NAMES[t["status"]])
        grid.addWidget(stage, 0, 0, Qt.AlignTop)
        title = ElidingLabel(window.ticket_key(t) + "  " + t["title"], "section")
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        grid.addWidget(title, 0, 1)
        tone, due = S.due_text(t["due_date"], today)
        due_label = label(due or "No due date", DUE_STYLE.get(tone, "muted"))
        grid.addWidget(due_label, 0, 2, Qt.AlignRight)
        tracked = window.tracked_ms(t["id"])
        fraction, amount = S.progress(t, tracked)
        step = S.next_step(t)
        note = window.blocked_note(t) if window.blocked(t) else ""
        if not note and S.is_waiting(t):
            note = "Waiting on a reply"
        parts = [window.project_name(t["project_id"]), D.STATUS_NAMES[t["status"]]]
        if running:
            parts.insert(0, "Timer running")
        if note:
            parts.append(note)
        if step:
            parts.append("Next: " + step)
        info = ElidingLabel(" · ".join(parts), "muted")
        info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        grid.addWidget(info, 1, 1, 1, 2)
        meter = Meter(fraction)
        grid.addWidget(meter, 2, 1)
        over = t["estimate_min"] and tracked > t["estimate_min"] * 60000 and not t["checklist"]
        amount_label = label(amount or "No estimate", "warning" if over else "muted")
        if over:
            amount_label.setToolTip("More time tracked than estimated")
        grid.addWidget(amount_label, 2, 2, Qt.AlignRight)
        actions = QWidget()
        al = QGridLayout(actions)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(4)
        track = button("", self.track, "pause" if running else "play")
        track.setToolTip("Pause the timer" if running else "Start the timer on this ticket")
        track.setAccessibleName(track.toolTip())
        index = D.STATUSES.index(t["status"])
        forward = button("", self.advance, "arrow-right")
        later = D.STATUS_NAMES[D.STATUSES[min(index + 1, len(D.STATUSES) - 1)]]
        forward.setToolTip("Move to " + later)
        forward.setAccessibleName("Move to " + later)
        page = button("", self.open_page, "external-link-alt")
        page.setToolTip("Open the ticket page")
        page.setAccessibleName("Open the ticket page")
        for column, widget in enumerate((track, forward, page)):
            widget.setFixedWidth(30)
            al.addWidget(widget, 0, column)
        grid.addWidget(actions, 0, 3, 3, 1, Qt.AlignVCenter)
        grid.setColumnStretch(1, 1)
        self.mark(window.selected == t["id"])

    def mark(self, selected):
        self.setStyleSheet("QFrame#panel { border-color: %s; }" % C["accent"] if selected else "")

    def track(self):
        w, t = self.window, self.ticket
        timer = next((x for x in w.data["timer"] if x["id"] == "active"), None)
        if timer and timer["ticket_id"] == t["id"] and timer["start_at"]:
            w.execute("timer.action", {"action": "pause"})
        else:
            w.execute("timer.action", {"action": "start", "ticket_id": t["id"]})

    def advance(self):
        index = D.STATUSES.index(self.ticket["status"])
        if index + 1 < len(D.STATUSES):
            QTimer.singleShot(0, lambda: self.window.set_ticket_status(self.ticket, D.STATUSES[index + 1]))

    def open_page(self):
        QTimer.singleShot(0, lambda: self.window.open_ticket_details(self.ticket["id"]))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            ticket_id = self.ticket["id"]

            def select():
                self.window.select_ticket(ticket_id)
                for other in self.window.findChildren(CurrentRow):
                    other.mark(other.ticket["id"] == self.window.selected)

            QTimer.singleShot(0, select)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.open_page()
