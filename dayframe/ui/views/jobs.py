"""Translate page widgets: the job list, which also takes dropped files as new jobs.

The list reads `window.data` and calls TranslatePage methods (ui/window/translate.py).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPainter
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QMenu, QTreeWidget, QTreeWidgetItem

from ...core import domain as D
from ...core import translation as TR
from ..theme import CURRENT, icon

COLUMNS = ("Job", "Client", "Direction", "Due", "Approved", "State")


def job_state(job, running=""):
    """A short word for where a job stands, for the list and the panel."""
    if running:
        return running
    details = job.get("details") or {}
    if job["status"] == "done":
        return "Delivered"
    if not details.get("locforge_document"):
        return "Not in LocForge"
    total = details.get("segments") or 0
    if total and details.get("approved", 0) >= total:
        return "Ready to export"
    if total and details.get("translated", 0) >= total:
        return "Reviewing"
    return "Translating"


class JobList(QTreeWidget):
    def __init__(self, window, jobs):
        super().__init__()
        self.window = window
        self.setAccessibleName("Translation jobs")
        self.setColumnCount(len(COLUMNS))
        self.setHeaderLabels(COLUMNS)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        today = D.day_key(window.data["settings"]["timezone"])
        running = window.translate_running
        current = None
        for job in jobs:
            details = job.get("details") or {}
            done = TR.progress(details)
            item = QTreeWidgetItem(
                [
                    job["title"],
                    details.get("client", ""),
                    TR.DIRECTION_SHORT.get(details.get("direction"), "—"),
                    job["due_date"] or "—",
                    "—" if done is None else "%d%%" % done,
                    job_state(job, running.get(job["id"], "")),
                ]
            )
            item.setData(0, Qt.UserRole, job["id"])
            item.setIcon(0, icon("language"))
            item.setTextAlignment(4, Qt.AlignRight | Qt.AlignVCenter)
            if details.get("segments"):
                item.setToolTip(
                    4,
                    "%d of %d lines translated, %d approved"
                    % (details.get("translated", 0), details["segments"], details.get("approved", 0)),
                )
            if job["due_date"] and job["status"] != "done" and job["due_date"] <= today:
                late = job["due_date"] < today
                item.setForeground(3, QBrush(QColor(CURRENT["danger" if late else "warning"])))
                item.setToolTip(3, "Overdue" if late else "Due today")
            if job["id"] == window.translate_job:
                current = item
            self.addTopLevelItem(item)
        if current:
            self.setCurrentItem(current)
            self.scrollToItem(current)
        self.currentItemChanged.connect(self.current_changed)
        self.itemDoubleClicked.connect(
            lambda item, _c: self.window.open_job_in_locforge(item.data(0, Qt.UserRole))
        )

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.topLevelItemCount():
            painter = QPainter(self.viewport())
            painter.setPen(self.palette().placeholderText().color())
            painter.drawText(
                self.viewport().rect().adjusted(16, 16, -16, -16),
                Qt.AlignCenter | Qt.TextWordWrap,
                "Drop files to translate here, or choose New job.",
            )

    def current_changed(self, item, _previous):
        job_id = item.data(0, Qt.UserRole) if item else None
        if job_id and job_id != self.window.translate_job:
            # Selecting rebuilds the page, which deletes this list; leave the signal first.
            QTimer.singleShot(0, lambda: self.window.select_job(job_id))

    # Dropping files in starts new jobs. ----------------------------------------------------------

    def local_paths(self, event):
        if not event.mimeData().hasUrls():
            return []
        return [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and u.toLocalFile()]

    def dragEnterEvent(self, event):
        if self.local_paths(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self.local_paths(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = self.local_paths(event)
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.window.new_jobs(paths))

    def menu(self, pos):
        item = self.itemAt(pos)
        job = self.window.find_ticket(item.data(0, Qt.UserRole)) if item else None
        if not job:
            return
        w = self.window
        menu = QMenu(self)
        sent = bool((job.get("details") or {}).get("locforge_document"))
        if sent:
            menu.addAction(
                icon("external-link-alt"), "Open in LocForge", lambda: w.open_job_in_locforge(job["id"])
            )
        else:
            menu.addAction(icon("paper-plane"), "Send to LocForge", lambda: w.send_job(job["id"]))
        menu.addAction(icon("file-alt"), "Open ticket", lambda: w.open_ticket_details(job["id"]))
        menu.addSeparator()
        if job["status"] == "done":
            menu.addAction(icon("undo"), "Reopen", lambda: w.reopen_job(job["id"]))
        else:
            menu.addAction(icon("check"), "Mark delivered", lambda: w.mark_delivered(job["id"]))
        menu.addAction(icon("archive"), "Archive", lambda: w.archive_job(job["id"]))
        menu.exec(self.viewport().mapToGlobal(pos))
