"""New tickets from a template: pick a built-in or saved template, fill in its blanks
(document, client, subject…), choose the project and due date, and create the ticket with
any child tickets in one step. The window does the saving (create_from_template)."""

from __future__ import annotations

from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QWidget,
)

from ..core import domain as D
from ..core import kinds as K
from ..core import templates as TP
from .theme import icon
from .widgets import FormDialog, combo, label

GROUP_GLYPHS = {"Translation": "language", "Admin": "envelope", "General": "tasks", "Saved": "bookmark"}


class TemplateDialog(FormDialog):
    def __init__(self, window, project_id=None, parent_ticket=None, values=None, group=None, chosen=None):
        super().__init__(window, "New from template" if not parent_ticket else "Add follow-up tickets")
        self.window = window
        self.snapshot = window.data
        self.parent_ticket = parent_ticket
        self.values = dict(values or {})
        self.fields = {}
        self.resize(760, 520)
        projects = [p for p in self.snapshot["project"] if not p["archived"]]
        if parent_ticket:
            project_id = parent_ticket["project_id"]
        self.templates = TP.all_templates(self.snapshot, project_id or "")
        body = QWidget()
        layout = QHBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.list = QListWidget()
        self.list.setObjectName("projectTree")
        self.list.setAccessibleName("Templates")
        self.list.setMinimumWidth(230)
        self.list.setMaximumWidth(280)
        self.list.setMinimumHeight(380)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        first = None
        for name in TP.GROUPS:
            members = [t for t in self.templates if t["group"] == name]
            if not members:
                continue
            heading = QListWidgetItem(name.upper())
            heading.setFlags(Qt.NoItemFlags)
            self.list.addItem(heading)
            for template in members:
                item = QListWidgetItem(icon(GROUP_GLYPHS.get(name, "tasks")), template["name"])
                item.setData(Qt.UserRole, template["key"])
                item.setToolTip(template.get("help", ""))
                self.list.addItem(item)
                if (chosen and template["key"] == chosen) or (first is None and (not group or name == group)):
                    first = item
        layout.addWidget(self.list)
        right = QWidget()
        self.form = QFormLayout(right)
        self.form.setSpacing(6)
        layout.addWidget(right, 1)
        self.layout.addWidget(body, 1)
        self.project = combo([(p["id"], p["name"]) for p in projects], project_id)
        self.project.setAccessibleName("Project")
        self.project.setEnabled(not parent_ticket)
        self.due_on = QCheckBox("Due")
        self.due = QDateEdit()
        self.due.setDisplayFormat("yyyy-MM-dd")
        self.due.setCalendarPopup(True)
        self.due_on.toggled.connect(self.due.setEnabled)
        self.list.currentItemChanged.connect(lambda *_: self.show_template())
        self.finish_form()
        self.buttons.button(QDialogButtonBox.Save).setText("Create")
        if first is not None:
            self.list.setCurrentItem(first)
        self.result_ids = []

    def template(self):
        item = self.list.currentItem()
        key = item.data(Qt.UserRole) if item else None
        return next((t for t in self.templates if t["key"] == key), None)

    def show_template(self):
        for name, edit in self.fields.items():
            self.values[name] = edit.text()
        while self.form.rowCount():
            # Keep the shared controls alive while the rows around them are rebuilt.
            row = self.form.takeRow(0)
            for part in (row.labelItem, row.fieldItem):
                widget = part.widget() if part else None
                if widget is not None and widget not in (self.project, self.due, self.due_on):
                    widget.deleteLater()
                elif widget is not None:
                    widget.setParent(None)
        self.fields = {}
        t = self.template()
        if not t:
            return
        heading = label(t["name"], "section")
        self.form.addRow(heading)
        about = label(t.get("help", ""), "muted")
        about.setWordWrap(True)
        self.form.addRow(about)
        kind = K.ticket_kind(t.get("ticket_type"))
        made = ["a " + kind.name.lower() + " ticket"]
        if t.get("checklist"):
            made.append("%d checklist steps" % len(t["checklist"]))
        if t.get("children"):
            made.append(
                "%d child tickets: " % len(t["children"]) + "; ".join(c["title"] for c in t["children"])
            )
        what = label("Creates " + ", ".join(made) + ".", "muted")
        what.setWordWrap(True)
        self.form.addRow(what)
        self.form.addRow("Project", self.project)
        if self.parent_ticket:
            self.form.addRow(
                "Under",
                label(self.window.ticket_key(self.parent_ticket) + "  " + self.parent_ticket["title"]),
            )
        for name in TP.placeholders(t):
            edit = QLineEdit(self.values.get(name, ""))
            edit.setAccessibleName(TP.field_name(name))
            edit.setPlaceholderText(TP.field_name(name))
            self.fields[name] = edit
            self.form.addRow(TP.field_name(name), edit)
        today = date.fromisoformat(D.day_key(self.snapshot["settings"]["timezone"]))
        days = t.get("due_in_days")
        self.due_on.setChecked(days is not None)
        self.due.setEnabled(days is not None)
        when = today + timedelta(days=days or 0)
        self.due.setDate(QDate(when.year, when.month, when.day))
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.due_on)
        row.addWidget(self.due, 1)
        self.form.addRow("Deadline", holder)
        for widget in (self.project, self.due_on, self.due):
            widget.show()
        if self.fields:
            next(iter(self.fields.values())).setFocus()

    def accept(self):
        t = self.template()
        if not t or self.project.currentData() is None:
            return
        values = {name: edit.text().strip() for name, edit in self.fields.items()}
        due = self.due.date().toString("yyyy-MM-dd") if self.due_on.isChecked() else ""
        created = self.window.create_from_template(
            t,
            values,
            self.project.currentData(),
            due,
            self.parent_ticket["id"] if self.parent_ticket else "",
            no_due=not self.due_on.isChecked(),
        )
        if created:
            self.result_ids = [c["id"] for c in created]
            super().accept()
