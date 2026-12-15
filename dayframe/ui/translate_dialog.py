"""New translation jobs: confirm what DayFrame worked out from the files (D-096).

One row per file with its title, direction, document type and size; the client, projects,
deadline and priority are shared. Estimates and the suggested work blocks follow every
change, so the owner sees what will be planned before saving.
"""

from __future__ import annotations

import time
from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
)

from ..core import domain as D
from ..core import translation as TR
from .widgets import FormDialog, combo, label

NEW_PROJECT = "__new__"
NEW_PROJECT_NAME = "Translation"
PRIORITY_NAMES = (("low", "Low"), ("medium", "Medium"), ("high", "High"), ("urgent", "Urgent"))
MAX_CHARACTERS = 50_000_000


def short_day(day_text):
    day = date.fromisoformat(day_text)
    return day.strftime("%a %b %d").replace(" 0", " ")


class JobIntakeDialog(FormDialog):
    """analyses: one dict per file from integrations.workbench.analyse_file; translation_projects: the
    translation workbench's projects; can_send: whether the jobs can be imported here."""

    def __init__(self, window, analyses, translation_projects=(), can_send=False, send_note=""):
        super().__init__(window, "New translation job" + ("s" if len(analyses) > 1 else ""))
        self.window = window
        self.analyses = analyses
        data = window.data
        self.tickets = data["ticket"]
        self.entries = data["entry"]
        self.zone = data["settings"]["timezone"]
        self.today = date.fromisoformat(D.day_key(self.zone))
        self.resize(860, 560)

        self.table = QTableWidget(len(analyses), 5)
        self.table.setAccessibleName("Files")
        self.table.setHorizontalHeaderLabels(
            ("Title", "Direction", "Document type", "Characters", "Estimate")
        )
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setMinimumSectionSize(60)
        self.rows = []
        for index, item in enumerate(analyses):
            title = QLineEdit(item["title"])
            title.setAccessibleName("Title of " + item["name"])
            title.setToolTip(item["path"])
            direction = combo([("", "Choose…"), *TR.DIRECTIONS], item["direction"])
            direction.setAccessibleName("Direction of " + item["name"])
            kind = combo([(k, n) for k, n, _ in TR.DOCUMENT_TYPES], item["document_type"])
            kind.setAccessibleName("Document type of " + item["name"])
            characters = QSpinBox()
            characters.setRange(0, MAX_CHARACTERS)
            characters.setGroupSeparatorShown(True)
            characters.setValue(min(MAX_CHARACTERS, item["characters"]))
            characters.setAccessibleName("Characters in " + item["name"])
            if item.get("note"):
                characters.setToolTip(item["note"])
            estimate = QTableWidgetItem("")
            estimate.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setCellWidget(index, 0, title)
            self.table.setCellWidget(index, 1, direction)
            self.table.setCellWidget(index, 2, kind)
            self.table.setCellWidget(index, 3, characters)
            self.table.setItem(index, 4, estimate)
            direction.currentIndexChanged.connect(self.update_plan)
            characters.valueChanged.connect(self.update_plan)
            self.rows.append(
                {
                    "title": title,
                    "direction": direction,
                    "type": kind,
                    "characters": characters,
                    "estimate": estimate,
                }
            )
        self.table.resizeRowsToContents()
        height = self.table.horizontalHeader().sizeHint().height() + 4
        height += sum(self.table.rowHeight(i) for i in range(min(6, len(analyses))))
        self.table.setFixedHeight(height + 2)
        self.layout.addWidget(self.table)
        notes = [item["note"] for item in analyses if item.get("note")]
        if notes:
            hint = label(" ".join(dict.fromkeys(notes)), "muted")
            hint.setWordWrap(True)
            self.layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(7)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.layout.addLayout(form)
        self.client = QComboBox()
        self.client.setEditable(True)
        self.client.setAccessibleName("Client")
        self.client.addItems(TR.clients(self.tickets))
        self.client.setCurrentText("")
        self.client.lineEdit().setPlaceholderText("Who the work is for")
        form.addRow("Client", self.client)
        projects = [(p["id"], p["name"]) for p in data["project"] if not p["archived"]]
        if not any(name.casefold() == NEW_PROJECT_NAME.casefold() for _, name in projects):
            projects.append((NEW_PROJECT, "New project “" + NEW_PROJECT_NAME + "”"))
        self.project = combo(projects)
        self.project.setAccessibleName("DayFrame project")
        form.addRow("DayFrame project", self.project)
        self.translation_project = QComboBox()
        self.translation_project.setEditable(True)
        self.translation_project.setAccessibleName("Translation project")
        self.translation_project.addItems([p["name"] for p in translation_projects])
        self.translation_project.lineEdit().setPlaceholderText("A new one starts with the starter library")
        self.project_touched = False
        self.translation_project.lineEdit().textEdited.connect(self.project_edited)
        self.translation_project.activated.connect(self.project_edited)
        form.addRow("Translation project", self.translation_project)
        self.has_due = QCheckBox("Deadline")
        self.due = QDateEdit(QDate(self.today.year, self.today.month, self.today.day).addDays(3))
        self.due.setDisplayFormat("yyyy-MM-dd")
        self.due.setCalendarPopup(True)
        self.due.setAccessibleName("Deadline")
        self.due.setEnabled(False)
        self.has_due.toggled.connect(self.due.setEnabled)
        self.has_due.toggled.connect(self.update_plan)
        self.due.dateChanged.connect(self.update_plan)
        form.addRow(self.has_due, self.due)
        self.priority = combo(PRIORITY_NAMES, "medium")
        self.priority.setAccessibleName("Priority")
        form.addRow("Priority", self.priority)
        self.plan = QCheckBox("Add work time to the calendar")
        self.plan.setChecked(True)
        self.plan.toggled.connect(self.update_plan)
        self.plan_text = label("", "muted")
        self.plan_text.setWordWrap(True)
        form.addRow(self.plan, self.plan_text)
        self.send = QCheckBox("Import and fill after saving")
        self.send.setChecked(can_send)
        self.send.setEnabled(can_send)
        if send_note:
            self.send.setToolTip(send_note)
        form.addRow("", self.send)
        self.speed_text = label("", "muted")
        self.speed_text.setWordWrap(True)
        self.layout.addWidget(self.speed_text)
        self.client.currentTextChanged.connect(self.client_changed)
        self.client_changed("")
        self.finish_form()
        self.slots = []
        self.update_plan()

    # Routing ---------------------------------------------------------------------------------

    def project_edited(self, *_):
        self.project_touched = True

    def client_changed(self, text):
        client = text.strip()
        if not self.project_touched:
            self.translation_project.setCurrentText(
                TR.project_for_client(self.tickets, client) or TR.safe_project_name(client, NEW_PROJECT_NAME)
            )
        # The client's last job decides the DayFrame project too, until the owner picks one.
        folded = client.casefold()
        last = next(
            (
                t
                for t in sorted(TR.jobs(self.tickets), key=lambda t: t.get("created_at") or 0, reverse=True)
                if folded and (t.get("details") or {}).get("client", "").strip().casefold() == folded
            ),
            None,
        )
        target = last["project_id"] if last else None
        if target is None:
            target = next(
                (
                    self.project.itemData(i)
                    for i in range(self.project.count())
                    if self.project.itemText(i).casefold() == NEW_PROJECT_NAME.casefold()
                ),
                NEW_PROJECT if self.project.findData(NEW_PROJECT) >= 0 else None,
            )
        if target is not None and self.project.findData(target) >= 0:
            self.project.setCurrentIndex(self.project.findData(target))

    def due_date(self):
        return self.due.date().toString("yyyy-MM-dd") if self.has_due.isChecked() else ""

    def estimates(self):
        result = []
        for r in self.rows:
            direction = r["direction"].currentData() or "ja>en"
            result.append(TR.estimate(r["characters"].value(), direction, self.tickets, self.entries))
        return result

    def update_plan(self, *_):
        estimates = self.estimates()
        for r, (minutes, _learned) in zip(self.rows, estimates):
            r["estimate"].setText(TR.duration(minutes))
        directions = {r["direction"].currentData() for r in self.rows if r["direction"].currentData()}
        lines = []
        for direction in sorted(directions):
            per_hour, learned = TR.speed(self.tickets, self.entries, direction)
            lines.append(
                "%s: %s characters an hour %s"
                % (
                    TR.DIRECTION_SHORT[direction],
                    format(per_hour, ","),
                    "from your finished jobs"
                    if learned
                    else "(a starting value until jobs with tracked time are done)",
                )
            )
        self.speed_text.setText("Estimates use " + "; ".join(lines) + "." if lines else "")
        self.slots = []
        if not self.plan.isChecked():
            self.plan_text.setText("No work blocks will be added.")
            return
        self.slots = TR.plan_slots(
            self.window.data, self.due_date(), [m for m, _ in estimates], self.zone, int(time.time() * 1000)
        )
        texts = []
        for r, slot in zip(self.rows, self.slots):
            name = r["title"].text().strip() or "Job"
            prefix = name + ": " if len(self.rows) > 1 else ""
            if slot:
                texts.append(prefix + short_day(slot[0]) + ", " + slot[1] + "–" + slot[2])
            else:
                texts.append(prefix + "no free time in work hours before the deadline")
        self.plan_text.setText("\n".join(texts))

    # Result ------------------------------------------------------------------------------------

    def accept(self):
        for r in self.rows:
            if not r["title"].text().strip():
                r["title"].setFocus()
                return
            if not r["direction"].currentData():
                r["direction"].setFocus()
                r["direction"].showPopup()
                return
        if self.send.isChecked() and not self.translation_project.currentText().strip():
            self.translation_project.setFocus()
            return
        due = self.due_date()
        if due and date.fromisoformat(due) < self.today:
            self.due.setFocus()
            self.due.setToolTip("The deadline has passed. Choose today or a later day.")
            return
        super().accept()

    def values(self):
        estimates = self.estimates()
        jobs = []
        for index, (item, r) in enumerate(zip(self.analyses, self.rows)):
            slot = self.slots[index] if self.plan.isChecked() and index < len(self.slots) else None
            jobs.append(
                {
                    "path": item["path"],
                    "title": r["title"].text().strip(),
                    "direction": r["direction"].currentData(),
                    "document_type": r["type"].currentData(),
                    "characters": r["characters"].value(),
                    "estimate": estimates[index][0],
                    "slot": slot,
                }
            )
        return {
            "jobs": jobs,
            "client": " ".join(self.client.currentText().split()),
            "project_id": self.project.currentData(),
            # The ticket detail keeps its LocForge-era key (D-130).
            "locforge_project": " ".join(self.translation_project.currentText().split()),
            "due_date": self.due_date(),
            "priority": self.priority.currentData(),
            "send": self.send.isChecked(),
        }
