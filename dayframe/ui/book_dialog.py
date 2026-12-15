"""BookWorkDialog: check the codes before putting events and work blocks on the timesheet.

Each row is one meeting, appointment or work block with the PJCD and 業務CD its time will book.
Codes its ticket's rules leave unset start on a best guess (core/workcodes.guess) that the owner
can keep or change; whatever is chosen here becomes the ticket's own code (D-106, D-112).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QVBoxLayout,
    QWidget,
)

from ..core import workcodes as WC
from .views.workcodes import CodeField
from .widgets import button, label, row, scroll


class BookWorkDialog(QDialog):
    """rows: [{"key", "title", "when", "ticket", "guess", "missing"}] as the window builds them.
    After Book, chosen() lists (key, {"pj_code", "task_code"}) for the rows left ticked."""

    def __init__(self, window, rows, heading=""):
        super().__init__(window)
        self.window = window
        self.data = window.data
        self.rows = rows
        self.setWindowTitle("Put on the timesheet")
        self.setObjectName("bookWork")
        self.setWindowModality(Qt.WindowModal)
        self.resize(940, min(640, 220 + 46 * len(rows)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        missing = sum(1 for r in rows if r["missing"])
        intro = label(
            heading
            or (
                "Each item's time goes on the timesheet as a session of its ticket, and the ticket "
                "becomes Complete. "
                + (
                    "Codes its rules leave unset start on a best guess; check them. "
                    if missing
                    else "Every item already has its codes. "
                )
                + "A code chosen here becomes the ticket's own. Ctrl+Z undoes it."
            ),
            "muted",
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        content = QWidget()
        grid = QGridLayout(content)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        for column, text in enumerate(("", "When", "Item", "PJCD", "業務CD")):
            grid.addWidget(label(text, "section"), 0, column)
        self.lines = []
        for index, item in enumerate(rows, 1):
            check = QCheckBox()
            check.setChecked(item.get("checked", True))
            check.setAccessibleName("Book " + item["title"])
            when = label(item["when"], "muted")
            title = label(item["title"])
            title.setWordWrap(True)
            title.setToolTip(item["title"])
            guess = item["guess"]
            fields = []
            for key, code_type in (("pj", WC.PROJECT), ("task", WC.TASK)):
                own = key in item["missing"]
                code = WC.all_codes(self.data).get(guess[key])
                field = CodeField(
                    self,
                    code_type,
                    guess[key] if own else "",
                    (WC.label(code) + " (" + guess[key + "_why"] + ")")
                    if code and not own
                    else WC.HEADINGS[code_type][0] + " · not set",
                )
                field.setMinimumWidth(200)
                why = guess[key + "_why"] if own and code else ""
                field.setToolTip(
                    (why[:1].upper() + why[1:] + ". " if why else "")
                    + "Click to choose another code from the library."
                )
                if own and not code:
                    field.setProperty("missing", True)
                fields.append(field)
            fields[1].variant_of = lambda f=fields[0], g=guess: self.variant_of(f.value or g["pj"])
            grid.addWidget(check, index, 0)
            grid.addWidget(when, index, 1)
            grid.addWidget(title, index, 2)
            grid.addWidget(fields[0], index, 3)
            grid.addWidget(fields[1], index, 4)
            self.lines.append((item, check, fields))
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(3, 1)
        grid.setColumnStretch(4, 1)
        grid.setRowStretch(len(rows) + 1, 1)
        layout.addWidget(scroll(content), 1)
        self.note = label("", "muted")
        layout.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.book = buttons.addButton("Book", QDialogButtonBox.AcceptRole)
        self.book.setObjectName("accent")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        toggles = []
        if len(rows) > 1:
            toggles = [button("All", lambda: self.tick(True)), button("None", lambda: self.tick(False))]
        layout.addWidget(row(*toggles, None, buttons))
        for _, check, fields in self.lines:
            check.toggled.connect(self.update_note)
            for field in fields:
                field.changed.connect(self.update_note)
        self.update_note()

    def variant_of(self, code_id):
        code = WC.all_codes(self.data).get(code_id)
        return code["variant"] if code else ""

    def open_code_library(self, code_type=None):
        """The picker's Manage codes… button opens the window's library."""
        self.window.open_code_library(code_type)
        self.data = self.window.data

    def tick(self, on):
        for _, check, _ in self.lines:
            check.setChecked(on)

    def update_note(self, *_):
        chosen = [line for line in self.lines if line[1].isChecked()]
        unset = sum(
            1
            for item, _, fields in chosen
            for field, key in zip(fields, ("pj", "task"))
            if key in item["missing"] and not field.value
        )
        self.book.setText("Book %d" % len(chosen) if len(self.lines) > 1 else "Book it")
        self.book.setEnabled(bool(chosen))
        self.note.setText(
            "%d code%s still not set: that time shows as コード未設定 on the Timesheet until it is."
            % (unset, "" if unset == 1 else "s")
            if unset
            else ""
        )

    def chosen(self):
        result = []
        for item, check, fields in self.lines:
            if not check.isChecked():
                continue
            codes = {}
            for field, key in zip(fields, ("pj_code", "task_code")):
                if field.value:
                    codes[key] = field.value
            result.append((item["key"], codes))
        return result
