"""Translate page widgets: the editor's line grid.

A table model over the rows FlagsMixin.rows() returns (dayframe/translate/workbench/flags.py),
so documents with thousands of lines open quickly. The view reads `window` only to tell it which
line was chosen; the page rebuilds the grid after every change.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from ..theme import CURRENT

COLUMNS = ("#", "Key", "Source", "Target", "Status")
STATUS_NAMES = {
    None: "Untranslated",
    "draft": "Draft",
    "needs_review": "Needs review",
    "approved": "Approved",
    "stale": "Stale",
    "blocked": "Blocked",
}
FLAG_NAMES = {
    "needs_translation": "needs translation",
    "mixed_language": "mixed languages",
    "partial": "partly translated",
    "source_changed": "source changed",
    "stale": "stale",
    "needs_context": "needs context",
    "query_open": "open question",
    "needs_review": "needs review",
    "blocked": "blocked",
}
# Theme colours for the status column: approved lines stay plain, blocked ones stand out.
STATUS_ROLES = {"blocked": "danger", "stale": "warning", "needs_review": "accent"}


def one_line(text, limit=160):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def status_text(row):
    text = STATUS_NAMES.get(row["status"], row["status"] or "Untranslated")
    attention = [FLAG_NAMES.get(f, f) for f in row["flags"] if f not in ("needs_translation", "needs_review")]
    if attention:
        text += " · " + ", ".join(attention)
    return text


class SegmentModel(QAbstractTableModel):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        column = index.column()
        if role == Qt.DisplayRole:
            if column == 0:
                return str(index.row() + 1)
            if column == 1:
                return one_line(row["key"], 60)
            if column == 2:
                return one_line(row["source"])
            if column == 3:
                return one_line(row["target"])
            return status_text(row)
        if role == Qt.ToolTipRole and column in (2, 3, 4):
            if column == 4:
                return status_text(row)
            return row["source"] if column == 2 else (row["target"] or "")
        if role == Qt.ForegroundRole and column == 4:
            colour = CURRENT.get(STATUS_ROLES.get(row["status"], ""), None)
            if "blocked" in row["flags"]:
                colour = CURRENT.get("danger")
            if colour:
                return QBrush(QColor(colour))
        if role == Qt.ForegroundRole and column == 3 and not row["target"]:
            return QBrush(QColor(CURRENT.get("muted", "#888888")))
        if role == Qt.UserRole:
            return row["id"]
        return None


class SegmentTable(QTableView):
    def __init__(self, window, rows, current=None):
        super().__init__()
        self.window = window
        self.setAccessibleName("Lines")
        self.setModel(SegmentModel(rows))
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setWordWrap(False)
        self.setAlternatingRowColors(True)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 8)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.resizeSection(1, 110)
        header.resizeSection(4, 120)
        position = next((i for i, r in enumerate(rows) if r["id"] == current), None)
        if position is not None:
            self.selectRow(position)
            QTimer.singleShot(
                0, lambda: self.scrollTo(self.model().index(position, 0), QAbstractItemView.PositionAtCenter)
            )
        self.selectionModel().currentRowChanged.connect(self.row_changed)

    def row_changed(self, index, _previous):
        if not index.isValid():
            return
        segment_id = self.model().rows[index.row()]["id"]
        # Choosing a line rebuilds the editor, which deletes this view; leave the signal first.
        QTimer.singleShot(0, lambda: self.window.select_segment(segment_id))
