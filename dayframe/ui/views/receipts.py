"""Receipts page widgets: the list grouped by month and the editor with copy buttons.

Both read `window.data` and call ReceiptsPage methods (ui/window/receipts.py). Nothing here
talks to 楽楽精算: the list offers the original files for drag and drop, and the editor puts
text on the clipboard.
"""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QMimeData, Qt, QTimer, QUrl
from PySide6.QtGui import QDrag, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from ...core import receipts as RC
from ..theme import icon
from ..widgets import button, combo, row
from .files import owner_files

COLUMNS = ("Date", "Payee", "Amount", "Category", "Status", "Files")


def receipt_files(snapshot, receipt_id):
    return owner_files(snapshot, "receipt", receipt_id)


class ReceiptList(QTreeWidget):
    """Receipts grouped by month with totals. Drop files to add receipts; drag rows out to copy files."""

    def __init__(self, window, receipts):
        super().__init__()
        self.window = window
        self.setAccessibleName("Receipts")
        self.setColumnCount(len(COLUMNS))
        self.setHeaderLabels(COLUMNS)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        bold = QFont(self.font())
        bold.setBold(True)
        current = None
        for month, items, total in RC.by_month(receipts):
            group = QTreeWidgetItem(
                [
                    RC.month_name(month),
                    "%d receipt%s" % (len(items), "" if len(items) == 1 else "s"),
                    RC.amount_text(total),
                ]
            )
            group.setFlags(Qt.ItemIsEnabled)
            group.setFirstColumnSpanned(False)
            for column in range(3):
                group.setFont(column, bold)
            group.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            self.addTopLevelItem(group)
            for r in items:
                files = receipt_files(window.data, r["id"])
                item = QTreeWidgetItem(
                    group,
                    [
                        r["date"] or "—",
                        r["payee"] or ("(" + files[0]["name"] + ")" if files else "New receipt"),
                        RC.amount_text(r["amount"]),
                        r["category"],
                        RC.STATE_NAMES.get(r["state"], r["state"]),
                        str(len(files)) if files else "—",
                    ],
                )
                item.setData(0, Qt.UserRole, r["id"])
                item.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
                item.setIcon(0, icon("receipt"))
                item.setToolTip(1, "\n".join(f["name"] for f in files) or "No files yet")
                if r["id"] == window.receipt_id:
                    current = item
            group.setExpanded(True)
        if current:
            self.setCurrentItem(current)
            self.scrollToItem(current)
        self.currentItemChanged.connect(self.current_changed)
        self.itemDoubleClicked.connect(self.open_first_file)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.topLevelItemCount():
            painter = QPainter(self.viewport())
            painter.setPen(self.palette().placeholderText().color())
            painter.drawText(
                self.viewport().rect(),
                Qt.AlignCenter | Qt.TextWordWrap,
                "Drop receipt files here, or choose Add receipts.",
            )

    def selected_ids(self):
        return [i.data(0, Qt.UserRole) for i in self.selectedItems() if i.data(0, Qt.UserRole)]

    def current_changed(self, item, _previous):
        receipt_id = item.data(0, Qt.UserRole) if item else None
        if receipt_id and receipt_id != self.window.receipt_id:
            # Selecting rebuilds the page, which deletes this list; leave the signal first.
            QTimer.singleShot(0, lambda: self.window.select_receipt(receipt_id))

    def open_first_file(self, item, _column):
        files = receipt_files(self.window.data, item.data(0, Qt.UserRole) or "")
        if files:
            self.window.open_file(files[0]["id"])

    # Dragging out: every file of the selected receipts, as the operating system offers them. ----

    def startDrag(self, actions):
        ids = [f["id"] for r in self.selected_ids() for f in receipt_files(self.window.data, r)]
        paths = self.window.file_paths(ids) if ids else []
        if not paths:
            if not ids:
                self.window.toast.setText("These receipts have no files to drag.")
            return
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.setPixmap(icon("file-invoice").pixmap(24, 24))
        drag.exec(Qt.CopyAction)

    # Dropping in: each file becomes a receipt. -------------------------------------------------

    def local_paths(self, event):
        if event.source() is self or not event.mimeData().hasUrls():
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
        QTimer.singleShot(0, lambda: self.window.add_receipts(paths))

    def menu(self, pos):
        item = self.itemAt(pos)
        if not item or not item.data(0, Qt.UserRole):
            return
        if not item.isSelected():
            self.setCurrentItem(item)
        ids = self.selected_ids()
        window = self.window
        files = receipt_files(window.data, ids[0])
        m = QMenu(self)
        choices = {}
        if files:
            choices[m.addAction(icon("external-link-alt"), "Open file")] = lambda: window.open_file(
                files[0]["id"]
            )
            choices[m.addAction(icon("folder-open"), "Show in folder")] = lambda: window.show_file_in_folder(
                files[0]["id"]
            )
            m.addSeparator()
        for state, name in RC.STATE_NAMES.items():
            choices[m.addAction("Mark " + name.lower())] = lambda s=state: window.set_receipt_state(ids, s)
        m.addSeparator()
        choices[m.addAction(icon("trash-alt"), "Remove")] = lambda: window.remove_receipts(ids)
        chosen = m.exec(self.viewport().mapToGlobal(pos))
        if chosen in choices:
            QTimer.singleShot(0, choices[chosen])


class ReceiptEditor(QWidget):
    """The details of one receipt, each with a copy button. `dirty()` reports unsaved typing."""

    def __init__(self, window, receipt):
        super().__init__()
        self.window = window
        self.receipt = receipt
        settings = window.data["settings"]
        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(6)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.editors = {}
        self.add_line("date", "Date", receipt["date"], "yyyy-mm-dd")
        self.add_line("amount", "Amount", RC.amount_text(receipt["amount"], symbol=False), "1200")
        self.add_line("payee", "Payee", receipt["payee"], "Shop or company")
        categories = list(settings.get("receiptCategories") or [])
        if receipt["category"] and receipt["category"] not in categories:
            categories.append(receipt["category"])
        self.add_choice("category", "Category", receipt["category"], categories)
        self.add_line("purpose", "Purpose", receipt["purpose"], "What it was for")
        self.add_line("invoice_number", "Invoice number", receipt["invoice_number"], "T1234567890123")
        self.editors["invoice_number"].setToolTip("Qualified invoice registration number: T and 13 digits.")
        self.add_choice("payment", "Payment", receipt["payment"], RC.PAYMENT_SUGGESTIONS)
        notes = QPlainTextEdit(receipt["notes"])
        notes.setPlaceholderText("Anything else to remember")
        notes.setFixedHeight(54)
        self.add_row("notes", "Notes", notes)
        self.link = combo(self.link_choices(), self.link_key(receipt))
        self.link.setAccessibleName("Linked to")
        self.link.setMaxVisibleItems(20)
        self.form.addRow("Linked to", self.link)
        self.state = combo(list(RC.STATE_NAMES.items()), receipt["state"])
        self.state.setAccessibleName("Status")
        self.form.addRow("Status", self.state)
        self.add_line("slip_number", "Slip number", receipt["slip_number"], "楽楽精算 slip number")
        self.add_line("submitted_on", "Submitted on", receipt["submitted_on"], "yyyy-mm-dd")
        self.initial = self.raw()

    # Building ------------------------------------------------------------------------------

    def add_row(self, key, title, editor):
        editor.setAccessibleName(title)
        self.editors[key] = editor
        if key in RC.COPY_NAMES:
            copy = button("", lambda: self.window.copy_receipt_field(self, key), "copy")
            copy.setToolTip("Copy " + title.lower())
            copy.setAccessibleName("Copy " + title.lower())
            copy.setFixedWidth(34)
            line = row(editor, copy)
            line.layout().setStretch(0, 1)
            self.form.addRow(title, line)
        else:
            self.form.addRow(title, editor)

    def add_line(self, key, title, value, placeholder=""):
        edit = QLineEdit(value)
        edit.setPlaceholderText(placeholder)
        self.add_row(key, title, edit)

    def add_choice(self, key, title, value, choices):
        box = QComboBox()
        box.setEditable(True)
        box.addItems([""] + [c for c in choices if c])
        box.setCurrentText(value)
        box.setInsertPolicy(QComboBox.NoInsert)
        self.add_row(key, title, box)

    def link_choices(self):
        data = self.window.data
        choices = [("", "Not linked")]
        choices += [
            ("project:" + p["id"], "Project · " + p["name"])
            for p in sorted(data["project"], key=lambda p: p["name"].casefold())
            if not p["archived"]
        ]
        choices += [
            ("ticket:" + t["id"], self.window.ticket_key(t) + "  " + t["title"])
            for t in data["ticket"]
            if not t["archived"] and t["status"] != "done"
        ]
        events = sorted(
            (e for e in data["event"] if not e["archived"]), key=lambda e: e["date"], reverse=True
        )
        choices += [("event:" + e["id"], "Event · " + e["date"] + "  " + e["title"]) for e in events]
        current = self.link_key(self.receipt)
        if current and current not in dict(choices):
            choices.append((current, "Linked record"))
        return choices

    @staticmethod
    def link_key(receipt):
        return receipt["link_kind"] + ":" + receipt["link_id"] if receipt["link_kind"] else ""

    # Reading -------------------------------------------------------------------------------

    def text(self, key):
        editor = self.editors[key]
        if isinstance(editor, QPlainTextEdit):
            return editor.toPlainText()
        if isinstance(editor, QComboBox):
            return editor.currentText()
        return editor.text()

    def raw(self):
        values = {key: self.text(key) for key in self.editors}
        values["link"] = self.link.currentData()
        values["state"] = self.state.currentData()
        return values

    def dirty(self):
        return self.raw() != self.initial

    def values(self):
        """The receipt fields to save; ValueError names the first field that is not valid."""
        result = {}
        for key in ("date", "submitted_on"):
            text = self.text(key).strip().replace("/", "-")
            if text:
                try:
                    text = date.fromisoformat(text).isoformat()
                except ValueError as exc:
                    name = "date" if key == "date" else "submitted date"
                    raise ValueError("Enter the " + name + " as yyyy-mm-dd.") from exc
            result[key] = text
        amount = RC.parse_amount(self.text("amount"))
        result["amount"] = amount or 0
        result["invoice_number"] = RC.check_invoice_number(self.text("invoice_number"))
        for key in ("payee", "category", "purpose", "payment", "slip_number"):
            result[key] = self.text(key).strip()
        result["notes"] = self.text("notes")
        kind, _, link_id = (self.link.currentData() or "").partition(":")
        result["link_kind"], result["link_id"] = kind, link_id
        result["state"] = self.state.currentData()
        return result

    def copy_value(self, key, separator):
        """A field as typed so far, formatted for pasting; text that does not parse is copied as typed."""
        text = self.text(key) if key == "notes" else self.text(key).strip()
        try:
            if key in ("date", "submitted_on") and text:
                text = date.fromisoformat(text.replace("/", "-")).isoformat()
            elif key == "amount":
                return RC.copy_value({"amount": RC.parse_amount(text) or 0}, key)
            elif key == "invoice_number":
                text = text.upper()
        except ValueError:
            return text
        return RC.copy_value({key: text}, key, separator)

    def payload(self):
        values = self.values()
        return {k: v for k, v in values.items() if self.receipt.get(k) != v}
