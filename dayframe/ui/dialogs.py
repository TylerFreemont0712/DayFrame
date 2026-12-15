"""Compact native modal forms with type-specific layouts and fixed actions."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo
from PySide6.QtCore import QDate, QTime, Qt, QTimer
from PySide6.QtWidgets import (
    QFormLayout,
    QLineEdit,
    QPlainTextEdit,
    QCheckBox,
    QSpinBox,
    QDateEdit,
    QTimeEdit,
    QToolButton,
    QWidget,
    QDialogButtonBox,
    QTabWidget,
    QVBoxLayout,
    QComboBox,
)
from ..core import domain as D, kinds as K, planning as P, workcodes as WC
from .details_form import DetailsForm
from .widgets import FormDialog, label, combo, row, button, column
from PySide6.QtGui import QShortcut, QKeySequence
from .theme import CURRENT as C
from .labels import LabelsEditor, label_choices
from .status import add_status_icons
from .reminder_picker import ReminderPicker
from .views.workcodes import CodeField


def form_layout():
    form = QFormLayout()
    form.setContentsMargins(0, 0, 0, 0)
    form.setHorizontalSpacing(10)
    form.setVerticalSpacing(7)
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.WrapLongRows)
    return form


class AddDialog(FormDialog):
    """Add a ticket or an event from one form. The Type list holds every kind of ticket and
    every event type; choosing one shows the fields it needs. Work events are tickets too
    (D-110), so they share the ticket's project, stage, priority, labels, codes, description
    and checklist. Details holds everything an item needs; Advanced holds presets, grouping,
    Map placement, planned time and the calendar's appearance options."""

    def __init__(self, parent, snapshot, kind="ticket", project_id=None, existing=None, defaults=None):
        super().__init__(parent, "Event details" if existing else "Add")
        self.resize(560, 420)
        self.snapshot = snapshot
        # CodeField reads the library from .data and opens its picker over this dialog.
        self.data = snapshot
        self.existing = existing or {}
        self.archive_requested = False
        self.delete_requested = False
        # Set when an existing event's dialog closes to open, or make, the ticket it is (D-110).
        self.open_ticket_requested = False
        self.make_ticket_requested = False
        # Set when Complete event saved the dialog: put the event's time on the timesheet (D-112).
        self.complete_requested = False
        self.submit_handler = None
        self.saved_count = 0
        self.preset_label = ""
        self.syncing = False
        self.projects = snapshot["project"]
        values = {**(defaults or {}), **self.existing}
        self.values = values
        # The hidden ticket/event switch and event type behind the Type list; callers and
        # tests may still set either one, and the Type list follows.
        self.kind = combo([(k, k.title()) for k in ("ticket", "event")], kind)
        self.kind.hide()
        self.kind.setParent(self.content)
        self.kind.setAccessibleName("Item type")
        self.event_type = combo(
            [(k, n) for k, n, color in P.EVENT_TYPES],
            values.get("event_type", "appointment"),
        )
        self.event_type.hide()
        self.event_type.setParent(self.content)
        self.event_type.setAccessibleName("Event type")
        self.heading = label("", "captureHeading")
        self.item_type = QComboBox()
        self.item_type.setObjectName("itemType")
        self.item_type.setAccessibleName("Type")
        self.fill_types()
        self.layout.addWidget(row(self.heading, None, label("Type", "muted"), self.item_type))
        self.title = QLineEdit(values.get("title", ""))
        self.title.setObjectName("captureTitle")
        self.title.setAccessibleName("Title")
        self.layout.addWidget(self.title)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("addTabs")
        self.tabs.tabBar().setDrawBase(False)
        self.layout.addWidget(self.tabs)
        main = QWidget()
        self.form = form_layout()
        main.setLayout(self.form)
        self.form.setContentsMargins(2, 8, 2, 2)
        self.tabs.addTab(main, "Details")
        advanced = QWidget()
        self.advanced = form_layout()
        advanced.setLayout(self.advanced)
        self.advanced.setContentsMargins(2, 8, 2, 2)
        self.tabs.addTab(advanced, "Advanced")
        # Kept for callers that open the advanced fields with a toggle.
        self.more = QToolButton(self.content)
        self.more.setCheckable(True)
        self.more.hide()
        self.more.toggled.connect(lambda on: self.tabs.setCurrentIndex(1 if on else 0))
        self.tabs.currentChanged.connect(self.tab_changed)

        # Ownership: project, stage, priority and labels --------------------------------------
        self.project = combo(
            [(p["id"], p["name"]) for p in self.projects if not p["archived"] and not p.get("deleted_at")],
            values.get("project_id", project_id),
        )
        self.project.setAccessibleName("Project")
        self.form.addRow("Project", self.project)
        # A work event is also a ticket (D-110), in the Calendar project unless another is chosen.
        # The event's dialog edits that ticket's project, stage, priority and labels (D-112).
        live = [p for p in self.projects if not p["archived"] and not p.get("deleted_at")]
        live.sort(key=lambda p: p["id"] != D.CALENDAR_PROJECT)
        owner_id = self.existing.get("ticket_id")
        self.event_owner = next(
            (t for t in snapshot.get("ticket", []) if owner_id and t["id"] == owner_id), None
        )
        if self.event_owner and self.event_owner.get("archived"):
            self.event_owner = None
        if self.event_owner:
            choices = [(p["id"], p["name"]) for p in live]
            if self.event_owner["project_id"] not in [c[0] for c in choices]:
                choices.insert(0, (self.event_owner["project_id"], "Current project"))
            chosen = self.event_owner["project_id"]
        else:
            calendar = next((p for p in self.projects if p["id"] == D.CALENDAR_PROJECT), None)
            choices = [] if calendar else [("", "Calendar (a new project)")]
            choices += [(p["id"], p["name"]) for p in live]
            choices.append(("none", "No ticket, calendar only"))
            chosen = values.get("event_project", choices[0][0])
        self.event_project = combo(choices, chosen)
        self.event_project.setAccessibleName("Ticket project")
        self.event_project.setToolTip(
            "Meetings, appointments, work sessions and other events are also tickets, so time, "
            "comments, files and codes work on them as on any ticket."
        )
        self.form.addRow("Project", self.event_project)
        owner = self.event_owner or {}
        self.status = add_status_icons(
            combo(
                [(k, D.STATUS_NAMES[k]) for k in D.STATUSES],
                owner.get("status") or values.get("status", "inbox"),
            )
        )
        self.status.setAccessibleName("Status")
        self.priority = combo(
            [(x, x.title()) for x in D.PRIORITIES], owner.get("priority") or values.get("priority", "medium")
        )
        self.priority.setAccessibleName("Priority")
        self.workflow_row = row(self.status, label("Priority", "muted"), self.priority)
        self.form.addRow("Status", self.workflow_row)
        labels = owner.get("labels") if self.event_owner else values.get("labels", [])
        self.labels = LabelsEditor(", ".join(labels or []), label_choices(snapshot))
        self.labels.setAccessibleName("Labels")
        self.labels.labelsChanged.connect(
            lambda _: QTimer.singleShot(0, self.fit_to_contents) if self.isVisible() else None
        )
        self.form.addRow("Labels", self.labels)
        # One set of ticket fields serves tickets and the tickets events are.
        self.event_status, self.event_priority, self.event_labels = self.status, self.priority, self.labels
        self.event_workflow = self.workflow_row

        # When ------------------------------------------------------------------------------
        self.dated = QCheckBox("Deadline")
        self.dated.setChecked(bool(values.get("due_date")))
        day = values.get("date") or values.get("due_date") or D.day_key(snapshot["settings"]["timezone"])
        self.date = QDateEdit(QDate.fromString(day, "yyyy-MM-dd"))
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setAccessibleName("Start date")
        today = button("Today", lambda: self.set_date_offset(0))
        tomorrow = button("Tomorrow", lambda: self.set_date_offset(1))
        today.setToolTip("Use today's date")
        tomorrow.setToolTip("Use tomorrow's date")
        self.date_row = row(self.dated, self.date, None, today, tomorrow)
        self.date_label = label("Date")
        self.form.addRow(self.date_label, self.date_row)
        self.end_date = QDateEdit(QDate.fromString(values.get("end_date") or day, "yyyy-MM-dd"))
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("yyyy-MM-dd")
        self.end_date.setAccessibleName("End date")
        self.form.addRow("Through", self.end_date)
        self.timed = QCheckBox("Scheduled time")
        self.timed.setChecked(
            bool(values.get("start_time")) if existing else not values.get("all_day", False)
        )
        self.form.addRow("", self.timed)
        self.start = QTimeEdit(QTime.fromString(values.get("start_time") or "09:00", "HH:mm"))
        self.end = QTimeEdit(QTime.fromString(values.get("end_time") or "10:00", "HH:mm"))
        for w, name in ((self.start, "Start time"), (self.end, "End time")):
            w.setDisplayFormat("HH:mm")
            w.setAccessibleName(name)
        self.length = label("", "muted")
        self.time_row = row(self.start, label("to", "muted"), self.end, self.length, None)
        self.form.addRow("Time", self.time_row)
        self.location = QLineEdit(values.get("location", ""))
        self.location.setPlaceholderText("Place or meeting link")
        self.location.setAccessibleName("Location")
        self.form.addRow("Location", self.location)
        self.remind = ReminderPicker(values.get("reminders") or [])
        self.form.addRow("Remind me", self.remind)
        # A meeting added after it happened can go straight onto the timesheet (D-112).
        self.done_now = QCheckBox("Already done: put its time on the timesheet")
        self.done_now.setAccessibleName("Already done")
        self.done_now.setToolTip(
            "Mark the ticket Complete and book the event's time under its codes when it is saved."
        )
        self.form.addRow("", self.done_now)

        # Timesheet codes (D-098, D-106) ------------------------------------------------------
        self.pj_code = CodeField(self, WC.PROJECT, owner.get("pj_code") or values.get("pj_code", ""))
        self.pj_code.setToolTip("The PJCD this item's time books on the Timesheet")
        self.task_code = CodeField(self, WC.TASK, owner.get("task_code") or values.get("task_code", ""))
        self.task_code.setToolTip("The 業務CD this item's time books on the Timesheet")
        self.task_code.variant_of = self.pj_variant
        for field in (self.pj_code, self.task_code):
            field.setMinimumWidth(0)
            field.changed.connect(lambda _: self.update_code_hints())
        self.codes_row = row(self.pj_code, self.task_code)
        self.codes_row.layout().setStretch(0, 1)
        self.codes_row.layout().setStretch(1, 1)
        self.form.addRow("Codes", self.codes_row)

        # What the item is ------------------------------------------------------------------
        self.estimate = QSpinBox()
        self.estimate.setRange(0, 100000)
        self.estimate.setSingleStep(15)
        self.estimate.setSuffix(" min")
        self.estimate.setValue(int(values.get("estimate_min", 0)))
        self.estimate.setAccessibleName("Estimate")
        self.form.addRow("Estimate", self.estimate)
        self.kind_details = QWidget()
        self.kind_layout = QVBoxLayout(self.kind_details)
        self.kind_layout.setContentsMargins(0, 0, 0, 0)
        self.details_form = None
        self.details_key = ""
        self.form.addRow(self.kind_details)
        self.description = QPlainTextEdit(values.get("description", ""))
        self.description.setPlaceholderText("Context, agenda or what done looks like…")
        self.description.setAccessibleName("Description")
        self.description.setFixedHeight(70)
        self.form.addRow("Details", self.description)
        # One description for tickets and events alike.
        self.ticket_description = self.description

        # Advanced --------------------------------------------------------------------------
        self.preset = combo(
            [
                ("", "Blank ticket"),
                ("task", "Task"),
                ("bug", "Bug"),
                ("feature", "Feature"),
                ("maintenance", "Maintenance"),
            ]
        )
        self.preset.setAccessibleName("Ticket preset")
        self.advanced.addRow("Preset", self.preset)
        self.pin_today = QCheckBox("Pin to Today")
        self.pin_today.setChecked(bool(values.get("pinned")) if kind == "ticket" else False)
        self.advanced.addRow("Home", self.pin_today)
        self.component = QLineEdit(values.get("component", ""))
        self.component.setPlaceholderText("Component")
        self.milestone = QLineEdit(values.get("milestone", ""))
        self.milestone.setPlaceholderText("Milestone")
        self.group_row = row(self.component, self.milestone)
        self.advanced.addRow("Group", self.group_row)
        self.parent_ticket = combo([("", "No parent")])
        self.parent_ticket.setAccessibleName("Parent ticket")
        self.advanced.addRow("Parent", self.parent_ticket)
        self.section = combo([("", "Automatic / Unsorted")])
        self.section.setAccessibleName("Map section")
        self.advanced.addRow("Map", self.section)
        steps = owner.get("checklist") if self.event_owner else values.get("checklist", [])
        self.checklist_before = list(steps or [])
        self.checklist = QPlainTextEdit("\n".join(x["text"] for x in steps or []))
        self.checklist.setPlaceholderText("One checklist step per line")
        self.checklist.setAccessibleName("Checklist")
        self.checklist.setFixedHeight(80)
        self.advanced.addRow("Checklist", self.checklist)
        # Scheduled time is a work block, kept apart from the deadline (D-012, D-108).
        planned = values.get("block") or {}
        self.scheduled = QCheckBox("Plan time to work on it")
        self.scheduled.setChecked(bool(planned))
        self.scheduled.setAccessibleName("Plan time to work on it")
        self.block_date = QDateEdit(QDate.fromString(planned.get("date") or day, "yyyy-MM-dd"))
        self.block_date.setCalendarPopup(True)
        self.block_date.setDisplayFormat("yyyy-MM-dd")
        self.block_date.setAccessibleName("Work date")
        self.block_start = QTimeEdit(QTime.fromString(planned.get("start_time") or "09:00", "HH:mm"))
        self.block_end = QTimeEdit(QTime.fromString(planned.get("end_time") or "10:00", "HH:mm"))
        for w, name in ((self.block_start, "Work start time"), (self.block_end, "Work end time")):
            w.setDisplayFormat("HH:mm")
            w.setAccessibleName(name)
        self.block_row = row(self.block_date, self.block_start, label("to", "muted"), self.block_end, None)
        self.schedule_box, sl = column(spacing=4)
        sl.addWidget(self.scheduled)
        sl.addWidget(self.block_row)
        hint = label("Adds a work block to the calendar. The deadline stays as it is.", "muted")
        hint.setWordWrap(True)
        sl.addWidget(hint)
        self.scheduled.toggled.connect(self.block_row.setEnabled)
        self.block_row.setEnabled(self.scheduled.isChecked())
        self.advanced.addRow("Plan", self.schedule_box)
        self.color = combo(
            [("", "Use event type color")] + [(c, n) for k, n, c in P.EVENT_TYPES], values.get("color", "")
        )
        if values.get("color") and self.color.findData(values["color"]) < 0:
            self.color.addItem(values["color"], values["color"])
            self.color.setCurrentIndex(self.color.count() - 1)
        self.color.setAccessibleName("Color")
        self.advanced.addRow("Color", self.color)
        self.yearly = QCheckBox("Repeat every year")
        self.yearly.setChecked(
            values.get("recurrence") == "yearly" or (not existing and values.get("event_type") == "birthday")
        )
        self.advanced.addRow("Repeat", self.yearly)
        self.major = QCheckBox("Major event")
        self.major.setChecked(bool(values.get("major")))
        self.pin = QCheckBox("Pin countdown")
        self.pin.setChecked(bool(values.get("pinned")))
        self.countdown_row = row(self.major, self.pin, None)
        self.advanced.addRow("Countdown", self.countdown_row)
        self.series_hint = label(
            "Yearly edits affect the series. All-day end dates include the final day.", "muted"
        )
        self.series_hint.setWordWrap(True)
        self.advanced.addRow("", self.series_hint)
        self.advanced_hint = label("", "muted")
        self.advanced_hint.setWordWrap(True)
        self.advanced.addRow(self.advanced_hint)

        self.summary = label("", "muted")
        self.summary.setWordWrap(True)
        self.layout.addWidget(self.summary)
        self.feedback = label("", "captureError")
        self.feedback.setWordWrap(True)
        self.feedback.hide()
        self.layout.addWidget(self.feedback)
        self.finish_form()
        self.create_another = self.buttons.addButton("Add + another", QDialogButtonBox.ActionRole)
        self.create_another.clicked.connect(lambda: self.submit(True))
        self.create_another.hide()
        self.create_another.setToolTip("Save and keep this form open with the same project and options")
        if existing and existing.get("ticket_id"):
            ticket = self.buttons.addButton("Open ticket", QDialogButtonBox.ActionRole)
            ticket.setToolTip("Show the ticket this event is: time, comments, files and codes")
            ticket.clicked.connect(lambda: self.request("open_ticket_requested"))
        elif existing and existing.get("event_type") in D.TICKET_EVENT_TYPES:
            ticket = self.buttons.addButton("Make it a ticket", QDialogButtonBox.ActionRole)
            ticket.setToolTip("Make this work event a ticket in the Calendar project")
            ticket.clicked.connect(lambda: self.request("make_ticket_requested"))
        self.complete = None
        if existing and existing.get("event_type") in D.TICKET_EVENT_TYPES:
            self.complete = self.buttons.addButton("Complete event", QDialogButtonBox.ActionRole)
            self.complete.setObjectName("completeEvent")
            self.complete.clicked.connect(self.request_complete)
        if existing:
            archive = self.buttons.addButton("Archive event", QDialogButtonBox.ActionRole)
            archive.clicked.connect(self.request_archive)
            delete = self.buttons.addButton("Delete event…", QDialogButtonBox.ActionRole)
            delete.clicked.connect(self.request_delete)
        self.select_type(self.type_key())
        self.item_type.currentIndexChanged.connect(self.type_chosen)
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.dated.toggled.connect(self.visibility)
        self.timed.toggled.connect(self.visibility)
        self.yearly.toggled.connect(self.visibility)
        self.major.toggled.connect(self.countdown_changed)
        self.date.dateChanged.connect(self.start_date_changed)
        self.date.dateChanged.connect(self.visibility)
        self.start.timeChanged.connect(self.update_length)
        self.end.timeChanged.connect(self.update_length)
        self.end.timeChanged.connect(self.visibility)
        self.event_type.currentIndexChanged.connect(self.event_type_changed)
        self.event_project.currentIndexChanged.connect(self.visibility)
        self.event_project.currentIndexChanged.connect(self.update_code_hints)
        self.project.currentIndexChanged.connect(self.project_changed)
        self.parent_ticket.currentIndexChanged.connect(self.update_summary)
        self.section.currentIndexChanged.connect(self.update_summary)
        for w in (self.labels, self.component, self.milestone):
            w.textChanged.connect(self.update_summary)
        self.labels.textChanged.connect(self.update_code_hints)
        self.status.currentIndexChanged.connect(self.update_summary)
        self.priority.currentIndexChanged.connect(self.update_summary)
        self.preset.currentIndexChanged.connect(self.apply_preset)
        self.project_changed(initial=True)
        if values.get("more") or values.get("parent_id") or values.get("section_id") or planned:
            self.more.setChecked(True)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.accept)
        for w in self.findChildren(QWidget):
            if isinstance(w, (QLineEdit, QComboBox, QSpinBox, QPlainTextEdit)):
                w.setMinimumWidth(0)
        self.item_type.setMinimumWidth(150)
        self.visibility()
        self.update_length()
        self.title.setFocus()

    # The Type list ------------------------------------------------------------------------

    def fill_types(self):
        """Tickets first, then work events (which are tickets too), then calendar entries. An
        existing event keeps to event types."""
        self.item_type.blockSignals(True)
        self.item_type.clear()
        groups = []
        if not self.existing:
            groups.append(
                [
                    ("ticket:" + key, K.TICKET_KINDS[key].name if key != "task" else "Ticket")
                    for key in TICKET_TYPES
                ]
            )
        events = dict((k, n) for k, n, _ in P.EVENT_TYPES)
        groups.append([("event:" + key, events[key]) for key in D.TICKET_EVENT_TYPES])
        groups.append([("event:" + key, events[key]) for key in events if key not in D.TICKET_EVENT_TYPES])
        for index, group in enumerate(groups):
            if index:
                self.item_type.insertSeparator(self.item_type.count())
            for value, text in group:
                self.item_type.addItem(text, value)
                self.item_type.setItemData(
                    self.item_type.count() - 1, TYPE_HINTS.get(value.split(":")[1], ""), Qt.ToolTipRole
                )
        self.item_type.blockSignals(False)

    def type_key(self):
        """The Type list's value for the hidden switch and event type."""
        if self.kind.currentData() == "event":
            return "event:" + (self.event_type.currentData() or "appointment")
        kind = self.values.get("ticket_type") or "task"
        return "ticket:" + (kind if kind in TICKET_TYPES else "task")

    def select_type(self, key):
        index = self.item_type.findData(key)
        if index >= 0 and index != self.item_type.currentIndex():
            self.item_type.blockSignals(True)
            self.item_type.setCurrentIndex(index)
            self.item_type.blockSignals(False)

    def ticket_type(self):
        value = self.item_type.currentData() or "ticket:task"
        return value.split(":", 1)[1] if value.startswith("ticket:") else D.EVENT_TICKET

    def type_chosen(self, *_):
        value = self.item_type.currentData() or "ticket:task"
        kind, key = value.split(":", 1)
        self.syncing = True
        try:
            if kind == "event":
                self.event_type.setCurrentIndex(max(0, self.event_type.findData(key)))
            self.kind.setCurrentIndex(self.kind.findData(kind))
        finally:
            self.syncing = False
        self.event_type_changed()
        self.visibility()

    def kind_changed(self, *_):
        if not self.syncing:
            self.select_type(self.type_key())
        self.visibility()

    def event_type_changed(self, *_):
        if not self.syncing and self.kind.currentData() == "event":
            self.select_type(self.type_key())
        if not self.existing and self.event_type.currentData() == "birthday":
            self.timed.setChecked(False)
            self.yearly.setChecked(True)
        self.visibility()

    # Backwards-compatible name used by older callers.
    type_changed = event_type_changed

    def tab_changed(self, index):
        self.more.blockSignals(True)
        self.more.setChecked(index == 1)
        self.more.blockSignals(False)
        if self.isVisible():
            QTimer.singleShot(0, self.fit_to_contents)

    def show_kind_details(self):
        """The fields of a ticket kind with details of its own (Email, Administrative,
        Translation), under the ticket's fields."""
        key = self.ticket_type() if self.kind.currentData() == "ticket" else ""
        kind = K.TICKET_KINDS.get(key)
        wanted = key if kind and kind.fields else ""
        if wanted == self.details_key:
            return
        if self.details_form is not None:
            self.kind_layout.removeWidget(self.details_form)
            self.details_form.deleteLater()
            self.details_form = None
        self.details_key = wanted
        if wanted:
            self.details_form = DetailsForm(kind, self.values.get("details") or {})
            self.kind_layout.addWidget(self.details_form)

    # The rest of the form --------------------------------------------------------------------

    def set_submit_handler(self, callback):
        self.submit_handler = callback
        self.create_another.setVisible(bool(callback) and not self.existing)

    def request_archive(self):
        self.archive_requested = True
        self.reject()

    def request_delete(self):
        self.delete_requested = True
        self.reject()

    def request(self, flag):
        setattr(self, flag, True)
        self.reject()

    def request_complete(self):
        self.complete_requested = True
        self.submit()
        if self.isVisible():
            # The form did not save, so nothing is completed.
            self.complete_requested = False

    def ticket_event(self):
        """Whether the event shown is, or will be when saved, a ticket."""
        if self.kind.currentData() != "event":
            return False
        if self.existing:
            return bool(self.event_owner)
        make, _ = self.event_ticket()
        return make

    def label_values(self):
        return list(dict.fromkeys(s.strip() for s in self.labels.text().split(",") if s.strip()))

    def checklist_values(self):
        """The checklist's lines, keeping steps already ticked off as done."""
        done = {step["text"]: step.get("done", False) for step in self.checklist_before}
        return [
            {"text": s.strip(), "done": bool(done.get(s.strip(), False))}
            for s in self.checklist.toPlainText().splitlines()
            if s.strip()
        ]

    def ticket_fields(self):
        """The ticket fields the dialog sets on an event's ticket: stage, priority, labels,
        codes and checklist, and the project of an existing one."""
        if not self.ticket_event():
            return {}
        fields = {
            "status": self.status.currentData(),
            "priority": self.priority.currentData(),
            "labels": self.label_values(),
            "pj_code": self.pj_code.value or "",
            "task_code": self.task_code.value or "",
            "checklist": self.checklist_values(),
        }
        if self.event_owner:
            fields["project_id"] = self.event_project.currentData()
        return fields

    def event_ticket(self):
        """(make a ticket, project id) for a new event: no ticket for other event types or when
        the owner chose calendar only; "" as the project means the Calendar project."""
        if self.existing or self.event_type.currentData() not in D.TICKET_EVENT_TYPES:
            return False, ""
        project = self.event_project.currentData()
        return project != "none", "" if project == "none" else project

    def can_complete_now(self):
        """A new work event that is a ticket, timed, not yearly and already started."""
        if self.existing or not self.ticket_event() or not self.timed.isChecked() or self.yearly.isChecked():
            return False
        zone = self.snapshot["settings"]["timezone"]
        today = D.day_key(zone)
        day = self.date.date().toString("yyyy-MM-dd")
        if day != today:
            return day < today
        clock = datetime.now(ZoneInfo(zone)).strftime("%H:%M")
        return self.start.time().toString("HH:mm") <= clock

    def complete_after_save(self):
        """Whether saving should also put the new event's time on the timesheet."""
        return self.done_now.isChecked() and self.done_now.isEnabled() and self.can_complete_now()

    def set_date_offset(self, offset):
        today = QDate.fromString(D.day_key(self.snapshot["settings"]["timezone"]), "yyyy-MM-dd")
        self.date.setDate(today.addDays(offset))
        if self.kind.currentData() == "ticket":
            self.dated.setChecked(True)

    def start_date_changed(self, day):
        if self.end_date.date() < day:
            self.end_date.setDate(day)

    def update_length(self, *_):
        minutes = self.start.time().secsTo(self.end.time()) // 60
        self.length.setText(D.short_time(minutes * 60000) if minutes > 0 else "")

    def countdown_changed(self):
        if self.pin.isChecked() and not self.major.isChecked():
            self.pin.setChecked(False)
        self.pin.setEnabled(self.major.isChecked())

    def project_changed(self, *_, initial=False):
        project = self.project.currentData()
        self.labels.set_suggestions(label_choices(self.snapshot))
        parent = self.values.get("parent_id", "") if initial else self.parent_ticket.currentData()
        section = self.values.get("section_id", "") if initial else self.section.currentData()
        self.parent_ticket.blockSignals(True)
        self.parent_ticket.clear()
        self.parent_ticket.addItem("No parent", "")
        for t in self.snapshot.get("ticket", []):
            if t["project_id"] == project and not t["archived"] and t["id"] != self.existing.get("id"):
                self.parent_ticket.addItem(t["title"], t["id"])
        self.parent_ticket.setCurrentIndex(max(0, self.parent_ticket.findData(parent)))
        self.parent_ticket.blockSignals(False)
        self.section.blockSignals(True)
        self.section.clear()
        self.section.addItem("Automatic / Unsorted", "")
        sections = [
            s
            for s in self.snapshot.get("section", [])
            if s["project_id"] == project and not s.get("archived")
        ]
        for s in sections:
            self.section.addItem(" / ".join(x["name"] for x in D.section_path(sections, s["id"])), s["id"])
        self.section.setCurrentIndex(max(0, self.section.findData(section)))
        self.section.blockSignals(False)
        self.update_summary()
        self.update_code_hints()

    def apply_preset(self):
        preset = self.preset.currentData()
        tags = [
            x.strip() for x in self.labels.text().split(",") if x.strip() and x.strip() != self.preset_label
        ]
        if preset:
            tags.append(preset)
        self.preset_label = preset
        self.labels.setText(", ".join(dict.fromkeys(tags)))
        self.status.setCurrentIndex(self.status.findData("inbox"))
        self.priority.setCurrentIndex(self.priority.findData("high" if preset == "bug" else "medium"))
        self.update_summary()

    # Codes --------------------------------------------------------------------------------

    def open_code_library(self, code_type=None):
        """The picker's Manage codes… button: the window's library, when there is a window."""
        window = self.parentWidget()
        if window is not None and hasattr(window, "open_code_library"):
            window.open_code_library(code_type)
            self.data = self.snapshot = window.data

    def pj_variant(self):
        code = WC.all_codes(self.snapshot).get(self.pj_code.value or self.code_guess()["pj"])
        return code["variant"] if code else ""

    def draft_ticket(self):
        """The ticket this form describes, as far as the timesheet's code rules need it."""
        if self.kind.currentData() == "event":
            project = self.event_project.currentData()
            if project in ("", "none"):
                project = D.CALENDAR_PROJECT
            labels = self.label_values()
            if self.event_type.currentData() == "meeting" and D.MEETING_LABEL.casefold() not in {
                x.casefold() for x in labels
            }:
                labels.append(D.MEETING_LABEL)
            kind = D.EVENT_TICKET
        else:
            project, labels, kind = self.project.currentData(), self.label_values(), self.ticket_type()
        return {
            "id": (self.event_owner or {}).get("id", ""),
            "project_id": project or "",
            "labels": sorted(labels, key=str.casefold),
            "ticket_type": kind,
            "title": self.title.text().strip(),
            "event_type": self.event_type.currentData() if self.kind.currentData() == "event" else "",
        }

    def code_guess(self):
        """The codes this item's time would book without codes of its own."""
        draft = self.draft_ticket()
        snapshot = {**self.snapshot, "ticket": list(self.snapshot.get("ticket", [])) + [draft]}
        pj = WC.ticket_pj(snapshot, draft)
        task = WC.ticket_default(snapshot, draft, pj["pj"])
        return {**pj, **task}

    def update_code_hints(self, *_):
        if not hasattr(self, "task_code"):
            return
        found = self.code_guess()
        library = WC.all_codes(self.snapshot)
        for field, key in ((self.pj_code, "pj"), (self.task_code, "task")):
            code = library.get(found[key])
            field.set_default_text(
                ("Default · " + WC.label(code) + " (from " + WC.SOURCE_TEXT[found[key + "_from"]] + ")")
                if code
                else WC.HEADINGS[field.code_type][0] + " · not set"
            )

    # Showing the right fields ---------------------------------------------------------------

    def update_summary(self, *_):
        if not hasattr(self, "summary"):
            return
        if self.kind.currentData() == "event":
            make, _ = self.event_ticket()
            self.summary.setText(
                "Choose dates and an optional time"
                + ("; it is also a ticket, Not Started until it ends" if make else "")
                + ". Ctrl+Enter to save."
            )
            return
        parts = ["Map: " + self.section.currentText()]
        parent = next(
            (t for t in self.snapshot.get("ticket", []) if t["id"] == self.parent_ticket.currentData()), None
        )
        base = {
            "labels": [s.strip() for s in self.labels.text().split(",") if s.strip()],
            "component": self.component.text().strip(),
            "milestone": self.milestone.text().strip(),
        }
        if parent:
            base["labels"] = list(dict.fromkeys(base["labels"] + parent["labels"]))
            for field in ("component", "milestone"):
                if not base[field]:
                    base[field] = parent[field]
            parts.append("Child of " + parent["title"] + "; inherits tags and empty group fields")
        if self.section.currentData():
            patch = D.section_classification(
                self.snapshot.get("section", []), self.section.currentData(), base
            )
            if patch:
                parts.append(
                    "Section sets "
                    + ", ".join(
                        k + "=" + (", ".join(v) if isinstance(v, list) else str(v)) for k, v in patch.items()
                    )
                )
        self.summary.setText(" · ".join(parts))

    def visibility(self, *_):
        event = self.kind.currentData() == "event"
        ticketed = not event or self.ticket_event()
        name = self.item_type.currentText() or ("Event" if event else "Ticket")
        self.heading.setText("Event details" if self.existing else "New " + name.lower())
        self.title.setPlaceholderText(
            "Name the " + name.lower() + "…" if event else "What needs to get done?"
        )
        self.show_kind_details()
        self.form.setRowVisible(self.project, not event)
        self.form.setRowVisible(
            self.event_project,
            event
            and (
                bool(self.event_owner)
                or (not self.existing and self.event_type.currentData() in D.TICKET_EVENT_TYPES)
            ),
        )
        for w in (self.workflow_row, self.labels, self.codes_row):
            self.form.setRowVisible(w, ticketed)
        self.form.setRowVisible(self.estimate, not event)
        self.form.setRowVisible(self.kind_details, not event and bool(self.details_form))
        self.dated.setVisible(not event)
        self.date.setEnabled(event or self.dated.isChecked())
        self.date_label.setText("From" if event else "Due")
        for w in (self.end_date, self.timed, self.location):
            self.form.setRowVisible(w, event)
        self.form.setRowVisible(self.time_row, event and self.timed.isChecked())
        self.form.setRowVisible(self.done_now, bool(event and not self.existing and self.ticket_event()))
        ready = self.can_complete_now()
        self.done_now.setEnabled(ready)
        if not ready:
            self.done_now.setChecked(False)
        for w in (
            self.preset,
            self.pin_today,
            self.group_row,
            self.parent_ticket,
            self.section,
            self.schedule_box,
        ):
            self.advanced.setRowVisible(w, not event)
        self.advanced.setRowVisible(self.checklist, ticketed)
        for w in (self.color, self.yearly, self.countdown_row, self.series_hint):
            self.advanced.setRowVisible(w, event)
        self.advanced_hint.setText(
            "Calendar color, yearly repeat and the Home countdown"
            + (", and the ticket's checklist." if ticketed else ".")
            if event
            else "Preset, Home pin, grouping, parent ticket, Map section, checklist and planned work time."
        )
        if self.complete:
            ready = self.timed.isChecked() and not self.yearly.isChecked()
            self.complete.setEnabled(ready)
            self.complete.setToolTip(
                "Save any changes, put the event's time on the timesheet under its ticket's codes "
                "and mark the ticket Complete. A running timer gives up the overlapping time. "
                "Ctrl+Z undoes it."
                if ready
                else "Give the event a start and end time, without a yearly repeat, to put it on the timesheet."
            )
        self.form.setRowVisible(self.remind, event or self.dated.isChecked())
        self.remind.set_all_day(not (event and self.timed.isChecked()))
        self.countdown_changed()
        self.buttons.button(QDialogButtonBox.Save).setText(
            "Save changes" if self.existing else "Add " + name.lower()
        )
        self.feedback.hide()
        self.update_summary()
        self.update_code_hints()
        if self.isVisible():
            QTimer.singleShot(0, self.fit_to_contents)

    def schedule(self):
        """The work block to plan with a new ticket ({"date", "start_time", "end_time"}), or None."""
        if self.kind.currentData() != "ticket" or self.existing or not self.scheduled.isChecked():
            return None
        start, end = self.block_start.time(), self.block_end.time()
        if end <= start:
            raise ValueError("The planned work time must end after it starts.")
        return {
            "date": self.block_date.date().toString("yyyy-MM-dd"),
            "start_time": start.toString("HH:mm"),
            "end_time": end.toString("HH:mm"),
        }

    def payload(self):
        kind = self.kind.currentData()
        p = {"title": self.title.text().strip()}
        if not p["title"]:
            raise ValueError("Enter a title.")
        if kind == "ticket":
            if not self.project.currentData():
                raise ValueError("Create a project before adding a ticket.")
            self.schedule()
            p.update(
                project_id=self.project.currentData(),
                status=self.status.currentData(),
                priority=self.priority.currentData(),
                estimate_min=self.estimate.value(),
                due_date=self.date.date().toString("yyyy-MM-dd") if self.dated.isChecked() else "",
                pinned=int(self.pin_today.isChecked()),
                description=self.description.toPlainText(),
                labels=self.label_values(),
                component=self.component.text().strip(),
                milestone=self.milestone.text().strip(),
                parent_id=self.parent_ticket.currentData() or "",
                checklist=self.checklist_values(),
            )
            if self.ticket_type() != "task":
                p["ticket_type"] = self.ticket_type()
            if self.details_form is not None:
                details = self.details_form.values()
                if details:
                    p["details"] = details
            for field, key in ((self.pj_code, "pj_code"), (self.task_code, "task_code")):
                if field.value:
                    p[key] = field.value
        else:
            if self.timed.isChecked() and self.end.time() <= self.start.time():
                if self.end_date.date() <= self.date.date():
                    raise ValueError("The event must end after it starts.")
            p.update(
                date=self.date.date().toString("yyyy-MM-dd"),
                end_date=self.end_date.date().toString("yyyy-MM-dd"),
                start_time=self.start.time().toString("HH:mm") if self.timed.isChecked() else "",
                end_time=self.end.time().toString("HH:mm") if self.timed.isChecked() else "",
                event_type=self.event_type.currentData(),
                description=self.description.toPlainText(),
                location=self.location.text().strip(),
                color=self.color.currentData(),
                recurrence="yearly" if self.yearly.isChecked() else "",
                major=int(self.major.isChecked()),
                pinned=int(self.pin.isChecked() and self.major.isChecked()),
            )
        p["reminders"] = list(self.remind.values)
        if self.existing:
            p["id"] = self.existing["id"]
        D.validate(kind, {k: v for k, v in p.items() if k != "id"})
        return kind, p

    def submit(self, another=False):
        try:
            kind, payload = self.payload()
            if self.submit_handler:
                if not self.submit_handler(
                    kind, payload, self.section.currentData() if kind == "ticket" else ""
                ):
                    raise ValueError("Could not save. Please try again.")
                self.saved_count += 1
        except Exception as exc:
            self.feedback.setStyleSheet("color:" + C["danger"] + ";")
            self.feedback.setText(str(exc))
            self.feedback.show()
            self.fit_to_contents()
            return
        if another and self.submit_handler and not self.existing:
            self.title.clear()
            self.description.clear()
            self.checklist.clear()
            self.checklist_before = []
            self.done_now.setChecked(False)
            self.feedback.setStyleSheet("color:" + C["accent"] + ";")
            self.feedback.setText("Saved. Ready for the next item.")
            self.feedback.show()
            self.title.setFocus()
        else:
            super().accept()

    def accept(self):
        self.submit()


# Ticket kinds the Type list offers; Event tickets are made by choosing an event type.
TICKET_TYPES = ("task", "email", "admin", "translation")
TYPE_HINTS = {
    "task": "A ticket: something to get done, with a deadline, estimate and checklist.",
    "email": "An email to answer or a reply to wait for.",
    "admin": "Approvals, expenses and paperwork that wait on someone else.",
    "translation": "A translation job; the Translate page adds its files and works on them.",
    "meeting": "A meeting: a calendar event that is also a ticket with time and codes.",
    "appointment": "An appointment: a calendar event that is also a ticket.",
    "work": "A work session: planned time that is also a ticket.",
    "event": "Another work event that is also a ticket.",
}


class SectionDialog(FormDialog):
    def __init__(self, parent, existing=None, sections=None, parent_id=""):
        super().__init__(parent, "Edit map section" if existing else "Add map section")
        self.resize(440, 250)
        self.existing = existing or {}
        f = form_layout()
        self.layout.addLayout(f)
        self.name = QLineEdit(self.existing.get("name", ""))
        self.name.setPlaceholderText("e.g. Frontend")
        f.addRow("Section name", self.name)
        self.field = combo(
            [("", "Manual"), ("component", "Component"), ("milestone", "Milestone"), ("label", "Label")],
            self.existing.get("rule_field", ""),
        )
        f.addRow("Automatic rule", self.field)
        self.value = QLineEdit(self.existing.get("rule_value", ""))
        self.value.setPlaceholderText("Match this field value")
        f.addRow("Match value", self.value)
        self.field.currentIndexChanged.connect(lambda: self.value.setEnabled(bool(self.field.currentData())))
        self.value.setEnabled(bool(self.field.currentData()))
        hint = label("Manual placements stay in place until you release them.", "muted")
        hint.setWordWrap(True)
        self.layout.addWidget(hint)
        self.parent_section = None
        if sections is not None:
            current = self.existing.get("id")
            allowed = [
                s for s in sections if current not in [p["id"] for p in D.section_path(sections, s["id"])]
            ]
            self.parent_section = combo(
                [("", "Project root")]
                + [
                    (s["id"], " / ".join(x["name"] for x in D.section_path(sections, s["id"])))
                    for s in allowed
                ],
                self.existing.get("parent_id", parent_id),
            )
            f.addRow("Inside section", self.parent_section)
        self.feedback = label("", "muted")
        self.feedback.setWordWrap(True)
        self.feedback.hide()
        self.layout.addWidget(self.feedback)
        self.finish_form()

    def payload(self):
        p = {
            "name": self.name.text().strip(),
            "rule_field": self.field.currentData(),
            "rule_value": self.value.text().strip() if self.field.currentData() else "",
        }
        if not p["name"]:
            raise ValueError("Enter a section name.")
        if p["rule_field"] and not p["rule_value"]:
            raise ValueError("Enter the value this section should match.")
        if self.parent_section is not None:
            p["parent_id"] = self.parent_section.currentData()
        if self.existing:
            p["id"] = self.existing["id"]
        return p

    def accept(self):
        try:
            self.payload()
        except Exception as exc:
            self.feedback.setText(str(exc))
            self.feedback.show()
            self.fit_to_contents()
            return
        super().accept()


class ConflictDialog(FormDialog):
    def __init__(self, parent, conflict, local):
        super().__init__(parent, "Review sync conflict")
        self.resize(680, 580)
        self.choice = None
        heading = label("Both versions stay preserved until you choose one.", "section")
        heading.setWordWrap(True)
        self.layout.addWidget(heading)
        fields = label("Competing fields: " + ", ".join(conflict["fields"]), "muted")
        fields.setWordWrap(True)
        self.layout.addWidget(fields)
        for title, value in (("This device", local), ("Hub version", conflict["remote"])):
            self.layout.addWidget(label(title, "section"))
            view = QPlainTextEdit(json.dumps(value, indent=2, ensure_ascii=False))
            view.setReadOnly(True)
            view.setMinimumHeight(130)
            self.layout.addWidget(view)
        self.set_footer(
            row(
                button("Keep this device", lambda: self.choose("local")),
                button("Use hub version", lambda: self.choose("remote")),
                None,
                button("Review later", self.reject),
            )
        )

    def choose(self, value):
        self.choice = value
        self.accept()


class ClearWorkspaceDialog(FormDialog):
    """Confirms clearing the workspace: what goes, what stays, and a word typed by hand."""

    WORD = "CLEAR"
    KINDS = (
        ("project", "project", "projects"),
        ("ticket", "ticket", "tickets"),
        ("section", "map section", "map sections"),
        ("event", "event", "events"),
        ("block", "work block", "work blocks"),
        ("entry", "time entry", "time entries"),
        ("post", "comment", "comments"),
        ("attachment", "screenshot", "screenshots"),
        ("repo", "repository connection", "repository connections"),
        ("changeset", "changeset", "changesets"),
        ("note", "note", "notes"),
        ("file", "file", "files"),
        ("receipt", "receipt", "receipts"),
    )

    @classmethod
    def summary(cls, counts):
        parts = [
            "%d %s" % (counts[kind], one if counts[kind] == 1 else many)
            for kind, one, many in cls.KINDS
            if counts.get(kind)
        ]
        return ", ".join(parts)

    def __init__(self, parent, counts, backup_folder, hub=""):
        super().__init__(parent, "Clear workspace")
        self.resize(500, 360)
        heading = label("Delete everything in this workspace?", "section")
        heading.setWordWrap(True)
        self.layout.addWidget(heading)
        notes = [
            ("This removes " + self.summary(counts) + " from this device.", None),
            ("Your account, password, theme and other preferences stay.", None),
            (
                "A full backup is saved first in " + str(backup_folder) + ". Nothing is deleted unless "
                "that backup is written and checked. Clearing cannot be undone with Ctrl+Z; going back "
                "means restoring that file.",
                None,
            ),
        ]
        if hub:
            notes.append(
                (
                    "This device is connected to " + hub + ". It will be disconnected, because the hub "
                    "and your other devices keep their copy and would send it straight back. Connecting "
                    "again downloads that copy.",
                    "warning",
                )
            )
        if counts.get("pending"):
            notes.append(
                (
                    "%d change%s not yet sent to the hub will only exist in the backup."
                    % (counts["pending"], "" if counts["pending"] == 1 else "s"),
                    "warning",
                )
            )
        for text, kind in notes:
            note = label(text, kind)
            note.setWordWrap(True)
            note.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.layout.addWidget(note)
        self.layout.addWidget(label("Type " + self.WORD + " to confirm.", "muted"))
        self.word = QLineEdit()
        self.word.setAccessibleName("Confirmation word")
        self.word.setPlaceholderText(self.WORD)
        self.layout.addWidget(self.word)
        self.confirm = button("Clear workspace", self.accept, "trash-alt")
        self.confirm.setEnabled(False)
        cancel = button("Cancel", self.reject)
        cancel.setDefault(True)
        self.word.textChanged.connect(lambda text: self.confirm.setEnabled(text.strip() == self.WORD))
        self.set_footer(row(None, self.confirm, cancel))

    def accept(self):
        # Enter in the text field must not confirm a half-typed or wrong word.
        if self.word.text().strip() == self.WORD:
            super().accept()
