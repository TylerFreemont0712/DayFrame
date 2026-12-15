"""Time page: the weekly "What I did" sheet, General work to describe, and every session.

Week shows core/weekly.py's sheet for a Sunday-first week, with the written summary and
Export to Excel (D-094). To describe lists General work that has no note yet, where it is
described, assigned to tickets or split (D-093). Sessions is the editable list of time
entries. Work hours are edited in the dialog from core/workclock.py.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QCompleter,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QSpinBox,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
)

from ...core import domain as D
from ...core import planning
from ...core import weekly as W
from ...core import workcodes as WC
from ...core import workhours as WH
from ...core import xlsx
from ..theme import CURRENT, icon
from ..views.charts import stat_tile
from ..widgets import FormDialog, button, column, combo, error, label, panel, row, scroll

VIEWS = ("Week", "Timesheet", "To describe", "Sessions")


def read_only_table(headers, rows):
    table = QTableWidget(len(rows), len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.verticalHeader().hide()
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            # Times and durations line up on the right; longer text such as a day's hours
            # ("09:30–18:00 (breaks …)") reads from the left.
            if c and isinstance(value, str) and len(value) <= 6 and value[:1].isdigit() and ":" in value[:4]:
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            table.setItem(r, c, item)
    table.resizeColumnsToContents()
    return table


def fit_height(table, minimum_rows=1):
    """A table inside a scrolling page shows all its rows instead of scrolling itself."""
    table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    rows = max(minimum_rows, table.rowCount())
    height = table.horizontalHeader().height() + 4
    height += sum(table.rowHeight(r) for r in range(table.rowCount())) or rows * 24
    table.setFixedHeight(height + (table.horizontalScrollBar().sizeHint().height() if rows else 0))


def ticket_choices(window, include_general=True):
    tickets = sorted(
        (t for t in window.data["ticket"] if not t["archived"]),
        key=lambda t: (t["status"] == "done", window.project_name(t["project_id"]), t["title"].casefold()),
    )
    choices = [("", "General work")] if include_general else []
    return choices + [(t["id"], window.ticket_key(t) + "  " + t["title"]) for t in tickets]


def ticket_box(window, current=""):
    """A ticket chooser that filters as you type."""
    box = combo(ticket_choices(window), current)
    box.setEditable(True)
    box.setInsertPolicy(QComboBox.NoInsert)
    box.completer().setFilterMode(Qt.MatchContains)
    box.completer().setCompletionMode(QCompleter.PopupCompletion)
    box.setMinimumWidth(280)
    return box


def chosen_ticket(box):
    """The chosen ticket id, or None when the typed text matches no ticket."""
    index = box.findText(box.currentText())
    return box.itemData(index) if index >= 0 else None


class TimePage:
    time_view = "Week"
    time_week = None
    time_lang = "en"

    def open_time_view(self, view):
        self.time_view = view
        if self.page == "Time":
            QTimer.singleShot(0, self.refresh_page)
        else:
            self.navigate("Time")

    def change_time_view(self, view):
        if view != self.time_view and self.leave_editor():
            self.time_view = view
            QTimer.singleShot(0, self.refresh_page)

    def show_time(self):
        to_describe = sum(W.needs_description(e) for e in self.data["entry"])
        tabs = QTabBar()
        tabs.setExpanding(False)
        for view in VIEWS:
            tabs.addTab(view + (" (%d)" % to_describe if view == "To describe" and to_describe else ""))
        tabs.setAccessibleName("Time views")
        tabs.setCurrentIndex(VIEWS.index(self.time_view))
        tabs.currentChanged.connect(lambda index: self.change_time_view(VIEWS[index]))
        self.page_header.layout().addWidget(button("Work codes…", lambda: self.open_code_library(), "book"))
        self.page_header.layout().addWidget(button("Work hours…", self.edit_work_hours, "business-time"))
        self.page_header.layout().addWidget(button("Add time", self.manual_time, "plus"))
        self.page_header.layout().addWidget(tabs)
        {
            "Week": self.time_week_view,
            "Timesheet": self.time_timesheet_view,
            "To describe": self.time_describe_view,
            "Sessions": self.time_sessions_view,
        }[self.time_view]()

    # Week ------------------------------------------------------------------------------------

    def time_sunday(self):
        if self.time_week is None:
            self.time_week = planning.sunday(date.fromisoformat(D.day_key(self.data["settings"]["timezone"])))
        return self.time_week

    def move_time_week(self, weeks):
        if not self.leave_editor():
            return
        self.time_week = None if weeks is None else self.time_sunday() + timedelta(days=7 * weeks)
        QTimer.singleShot(0, self.refresh_page)

    def set_time_language(self, lang):
        if lang and lang != self.time_lang:
            self.time_lang = lang
            QTimer.singleShot(0, self.refresh_page)

    def week_sheet(self):
        return W.build(self.data, self.time_sunday(), int(time.time() * 1000), self.time_lang)

    def time_week_view(self):
        sheet = self.week_sheet()
        sunday = self.time_sunday()
        span = (
            sunday.strftime("%b %d").replace(" 0", " ")
            + " – "
            + (sunday + timedelta(days=6)).strftime("%b %d, %Y").replace(" 0", " ")
        )
        language = combo(W.LANGUAGES, self.time_lang)
        language.setAccessibleName("Sheet language")
        language.currentIndexChanged.connect(lambda _: self.set_time_language(language.currentData()))
        self.work_layout.addWidget(
            row(
                button("", lambda: self.move_time_week(-1), "chevron-left"),
                label(span, "section"),
                button("", lambda: self.move_time_week(1), "chevron-right"),
                button("This week", lambda: self.move_time_week(None), "calendar-day"),
                None,
                language,
                button("Export to Excel…", self.export_week, "file-excel", True),
            )
        )
        totals = sheet["totals"]
        tiles = []
        if sheet["hours_on"]:
            difference = totals["difference"]
            tiles.append(stat_tile("Scheduled", W.hours(totals["scheduled"])))
            tiles.append(
                stat_tile(
                    "Worked",
                    W.hours(totals["worked"]),
                    W.signed_hours(difference) + " against scheduled to date",
                    difference >= 0,
                )
            )
        tiles += [
            stat_tile("On tickets", W.hours(totals["on_tickets"])),
            stat_tile("General work", W.hours(totals["general"])),
            stat_tile("Completed", str(len(sheet["completed"]))),
            stat_tile("To describe", str(len(sheet["to_describe"])), hint="General work without a note"),
        ]
        self.work_layout.addWidget(row(*tiles, None))
        content, body = column(spacing=8)
        if not sheet["hours_on"]:
            hint = label(
                "Set your work hours to see clock-in times, hours worked and the end-of-day stop.", "muted"
            )
            body.addWidget(row(hint, button("Work hours…", self.edit_work_hours, "business-time"), None))
        card, layout = panel("Days")
        days = read_only_table(
            ["Date", "Day", "Hours", "In", "Out", "Worked", "Tracked", "On tickets", "General", "Late"],
            [
                [
                    d["date"],
                    d["weekday"],
                    d["hours"],
                    d["clock_in"],
                    "on the clock" if d["open"] else d["clock_out"],
                    W.hours(d["worked"]) if d["worked"] else "",
                    W.hours(d["tracked"]) if d["tracked"] else "",
                    W.hours(d["on_tickets"]) if d["on_tickets"] else "",
                    W.hours(d["general"]) if d["general"] else "",
                    "yes" if d["late"] else "",
                ]
                for d in sheet["days"]
            ],
        )
        days.setObjectName("weekDays")
        days.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        days.cellDoubleClicked.connect(lambda r, c: self.edit_workday(sheet["days"][r]["date"]))
        days.setToolTip("Double-click a day to correct its clock-in times")
        fit_height(days)
        layout.addWidget(days)
        body.addWidget(card)
        card, layout = panel("Time per ticket")
        tickets = read_only_table(
            ["Key", "Ticket", "Project", "Status", "Time", "Notes"],
            [
                [t["key"], t["title"], t["project"], t["status"], W.hours(t["ms"]), "; ".join(t["notes"])]
                for t in sheet["tickets"]
            ],
        )
        tickets.setObjectName("weekTickets")
        tickets.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        tickets.cellDoubleClicked.connect(
            lambda r, c: self.open_ticket_details(sheet["tickets"][r]["ticket_id"])
            if sheet["tickets"][r]["ticket_id"]
            else self.change_time_view("To describe")
        )
        fit_height(tickets)
        layout.addWidget(tickets if sheet["tickets"] else label("No time recorded this week.", "muted"))
        body.addWidget(card)
        card, layout = panel("Completed this week")
        if sheet["completed"]:
            for c in sheet["completed"]:
                layout.addWidget(label("%s  %s  ·  %s" % (c["key"], c["title"], c["project"])))
        else:
            layout.addWidget(label("Nothing completed this week.", "muted"))
        body.addWidget(card)
        card, layout = panel("Summary")
        editor = QPlainTextEdit(sheet["summary"])
        editor.setObjectName("weekSummary")
        editor.setAccessibleName("Weekly summary")
        editor.setPlaceholderText("What you did this week, in your own words. It goes on the Excel sheet.")
        editor.setMinimumHeight(140)
        self.week_summary = editor
        layout.addWidget(editor)
        self.week_summary_actions = row(
            button("Draft from this week", self.draft_week_summary, "magic"),
            button("Draft with local AI", self.draft_summary_with_ai, "robot"),
            None,
            button("Save summary", self.save_week_summary, "check", True),
        )
        layout.addWidget(self.week_summary_actions)
        body.addWidget(card)
        body.addStretch()
        saved = sheet["summary"]
        self.draft_reader = lambda: self.week_summary.toPlainText() != saved
        self.draft_save = self.save_week_summary
        self.work_layout.addWidget(scroll(content), 1)

    def draft_week_summary(self):
        sheet = self.week_sheet()
        text = "\n".join(W.plain_text(sheet).splitlines()[2:]).strip()
        current = self.week_summary.toPlainText().strip()
        self.week_summary.setPlainText(current + ("\n\n" if current else "") + text)

    def save_week_summary(self):
        text = self.week_summary.toPlainText()
        result = self.execute(
            "workweek.save", {"week_start": self.time_sunday().isoformat(), "summary": text}, refresh=False
        )
        if result:
            self.draft_reader = lambda: self.week_summary.toPlainText() != text
            self.toast.setText("Summary saved")
        return bool(result)

    def export_week(self):
        sheet = self.week_sheet()
        if getattr(self, "week_summary", None) is not None:
            try:
                sheet["summary"] = self.week_summary.toPlainText()
            except RuntimeError:
                pass
        folder = Path.home() / "Documents"
        name = ("週次業務報告 " if self.time_lang == "ja" else "What I did ") + sheet["week_start"] + ".xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save the weekly sheet",
            str((folder if folder.is_dir() else Path.home()) / name),
            "Excel workbook (*.xlsx)",
        )
        if not path:
            return None
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            xlsx.write(path, W.rows(sheet) + [WC.xlsx_sheet(self.timesheet())])
        except (OSError, ValueError) as exc:
            error(self, exc)
            return None
        self.toast.setText("Saved " + Path(path).name)
        return path

    def edit_workday(self, day):
        record = WH.workday_of(self.data, day) or {"spans": [], "note": ""}
        zone = self.data["settings"]["timezone"]
        dialog = FormDialog(self, "Clock times · " + day)
        grid = QGridLayout()
        grid.addWidget(label("In", "muted"), 0, 0)
        grid.addWidget(label("Out", "muted"), 0, 1)
        edits = []
        spans = [list(s) for s in record["spans"]] + [[0, 0]]
        for index, (start, end) in enumerate(spans):
            pair = []
            for column_, value in enumerate((start, end)):
                edit = QLineEdit(
                    datetime.fromtimestamp(value / 1000, D.ZoneInfo(zone)).strftime("%H:%M") if value else ""
                )
                edit.setPlaceholderText("HH:MM")
                edit.setAccessibleName(("In" if column_ == 0 else "Out") + " %d" % (index + 1))
                grid.addWidget(edit, index + 1, column_)
                pair.append(edit)
            edits.append(pair)
        dialog.layout.addLayout(grid)
        hint = label(
            "Leave Out empty while you are still clocked in. Clear both to remove a period.", "muted"
        )
        hint.setWordWrap(True)
        dialog.layout.addWidget(hint)
        dialog.finish_form()
        the_day = date.fromisoformat(day)
        while dialog.exec() == QDialog.Accepted:
            try:
                result = []
                for start_edit, end_edit in edits:
                    start, end = start_edit.text().strip(), end_edit.text().strip()
                    if not start and not end:
                        continue
                    if not WH.clock(start) or (end and not WH.clock(end)):
                        raise ValueError("Use times such as 09:00.")
                    result.append(
                        [WH.instant(the_day, start, zone), WH.instant(the_day, end, zone) if end else 0]
                    )
                self.store.command("workday.save", {"id": day, "spans": result})
            except ValueError as exc:
                error(self, exc)
                continue
            self.data = self.store.snapshot()
            self.refresh_page()
            return True
        return False

    # To describe -------------------------------------------------------------------------------

    def describe_entries(self):
        return sorted(
            (e for e in self.data["entry"] if W.needs_description(e)),
            key=lambda e: e["start_at"],
            reverse=True,
        )

    def time_describe_view(self):
        entries = self.describe_entries()
        if not entries:
            card, layout = panel("Nothing to describe")
            layout.addWidget(
                label(
                    "General work shows here until it has a note or a ticket. Start it with the play "
                    "button in the bottom bar when you have no ticket at hand.",
                    "muted",
                )
            )
            self.work_layout.addWidget(card)
            self.work_layout.addStretch()
            return
        zone = D.ZoneInfo(self.data["settings"]["timezone"])
        table = read_only_table(
            ["Date", "Start", "End", "Duration"],
            [
                [
                    datetime.fromtimestamp(e["start_at"] / 1000, zone).strftime("%Y-%m-%d %a"),
                    datetime.fromtimestamp(e["start_at"] / 1000, zone).strftime("%H:%M"),
                    datetime.fromtimestamp(e["end_at"] / 1000, zone).strftime("%H:%M"),
                    D.short_time(e["end_at"] - e["start_at"]),
                ]
                for e in entries
            ],
        )
        table.setObjectName("toDescribe")
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.cellDoubleClicked.connect(lambda r, c: self.describe_time([entries[r]]))
        self.describe_table = table

        def selected():
            rows = sorted({i.row() for i in table.selectedIndexes()})
            return [entries[r] for r in rows]

        def single(action):
            chosen = selected()
            if len(chosen) != 1:
                self.toast.setText("Choose one session to split.")
                return
            action(chosen[0])

        self.work_layout.addWidget(
            row(
                label(
                    "General work without a note. Select sessions, then describe, assign or split them.",
                    "muted",
                ),
                None,
                button("Describe…", lambda: self.describe_time(selected()), "pen"),
                button("Assign to ticket…", lambda: self.assign_time(selected()), "ticket-alt"),
                button("Codes…", lambda: self.set_session_codes(selected()), "tags"),
                button("Split…", lambda: single(self.split_time), "cut"),
            )
        )
        self.work_layout.addWidget(table, 1)

    def describe_time(self, entries):
        if not entries:
            self.toast.setText("Choose the sessions to describe.")
            return False
        dialog = FormDialog(self, "Describe %d session%s" % (len(entries), "s" if len(entries) > 1 else ""))
        note = QLineEdit()
        note.setPlaceholderText("What you did")
        note.setAccessibleName("Note")
        dialog.layout.addWidget(label("What did you do?"))
        dialog.layout.addWidget(note)
        dialog.finish_form()
        if dialog.exec() != QDialog.Accepted or not note.text().strip():
            return False
        return self.save_entries([{"id": e["id"], "note": note.text().strip()} for e in entries])

    def assign_time(self, entries):
        if not entries:
            self.toast.setText("Choose the sessions to assign.")
            return False
        dialog = FormDialog(self, "Assign to a ticket")
        form = QFormLayout()
        dialog.layout.addLayout(form)
        box = ticket_box(self)
        box.setCurrentIndex(1 if box.count() > 1 else 0)
        form.addRow("Ticket", box)
        note = QLineEdit()
        note.setPlaceholderText("Optional")
        form.addRow("Note", note)
        dialog.finish_form()
        while dialog.exec() == QDialog.Accepted:
            ticket_id = chosen_ticket(box)
            if ticket_id is None:
                error(self, "Choose a ticket from the list.")
                continue
            patch = {"ticket_id": ticket_id}
            if note.text().strip():
                patch["note"] = note.text().strip()
            return self.save_entries([{"id": e["id"], **patch} for e in entries])
        return False

    def save_entries(self, items):
        try:
            with self.store.atomic():
                for item in items:
                    self.store.command("time.add", item)
        except ValueError as exc:
            error(self, exc)
            return False
        self.data = self.store.snapshot()
        self.refresh_page()
        self.tick()
        self.toast.setText("Saved %d session%s" % (len(items), "s" if len(items) > 1 else ""))
        return True

    def split_time(self, entry):
        total = round((entry["end_at"] - entry["start_at"]) / 60_000)
        if total < 2:
            error(self, "A session needs at least two minutes to split.")
            return False
        dialog = FormDialog(self, "Split session · " + D.short_time(entry["end_at"] - entry["start_at"]))
        dialog.resize(640, 320)
        grid = QGridLayout()
        for column_, title in enumerate(("Ticket", "Minutes", "Note")):
            grid.addWidget(label(title, "muted"), 0, column_)
        grid.setColumnStretch(2, 1)
        dialog.layout.addLayout(grid)
        parts = []
        status = label("", "muted")

        def update():
            used = sum(spin.value() for _, spin, _ in parts)
            status.setText(
                "%d of %d minutes" % (used, total) + ("" if used == total else " — they must match")
            )

        def add(ticket_id="", minutes=0, note=""):
            box = ticket_box(self, ticket_id)
            spin = QSpinBox()
            spin.setRange(1, total)
            spin.setValue(max(1, minutes))
            spin.valueChanged.connect(update)
            text = QLineEdit(note)
            line = len(parts) + 1
            grid.addWidget(box, line, 0)
            grid.addWidget(spin, line, 1)
            grid.addWidget(text, line, 2)
            parts.append((box, spin, text))
            update()

        def add_part():
            first = parts[0][1]
            half = first.value() // 2
            if half < 1:
                return
            first.setValue(first.value() - half)
            add(minutes=half)

        add(entry["ticket_id"], total, entry.get("note", ""))
        add_part()
        dialog.layout.addWidget(row(button("Add part", add_part, "plus"), None, status))
        dialog.finish_form()
        while dialog.exec() == QDialog.Accepted:
            pieces = []
            for box, spin, text in parts:
                ticket_id = chosen_ticket(box)
                if ticket_id is None:
                    error(self, "Choose a ticket from the list for every part.")
                    break
                pieces.append({"ticket_id": ticket_id, "minutes": spin.value(), "note": text.text().strip()})
            else:
                if self.execute("time.split", {"id": entry["id"], "pieces": pieces}):
                    self.toast.setText("Split into %d sessions" % len(pieces))
                    return True
        return False

    # Sessions ----------------------------------------------------------------------------------

    def time_sessions_view(self):
        all_entries = sorted(self.data["entry"], key=lambda e: e["start_at"], reverse=True)
        notes = W.review_notes(all_entries)
        flagged = getattr(self, "time_review_only", False) and bool(notes)
        entries = [e for e in all_entries if e["id"] in notes] if flagged else all_entries
        zone = D.ZoneInfo(self.data["settings"]["timezone"])
        values = []
        for e in entries:
            ticket = self.find_ticket(e["ticket_id"])
            values.append(
                [
                    ticket["title"] if ticket else "General work",
                    datetime.fromtimestamp(e["start_at"] / 1000, zone).strftime("%Y-%m-%d %H:%M"),
                    datetime.fromtimestamp(e["end_at"] / 1000, zone).strftime("%Y-%m-%d %H:%M"),
                    D.short_time(e["end_at"] - e["start_at"]),
                    e.get("note", ""),
                    notes.get(e["id"], ""),
                ]
            )
        table = read_only_table(["Ticket / activity", "Start", "End", "Duration", "Note", "Review"], values)
        table.setObjectName("sessions")
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        for r, e in enumerate(entries):
            if e["id"] in notes:
                table.item(r, 5).setForeground(QColor(CURRENT["warning"]))
        table.cellDoubleClicked.connect(lambda r, c: self.manual_time(entries[r]))

        def selected():
            return [entries[r] for r in sorted({i.row() for i in table.selectedIndexes()})]

        def one(action):
            chosen = selected()
            if len(chosen) != 1:
                self.toast.setText("Choose one session.")
                return
            action(chosen[0])

        QShortcut(QKeySequence.Delete, table, lambda: self.remove_time(selected()), context=Qt.WidgetShortcut)
        table.setContextMenuPolicy(Qt.CustomContextMenu)

        def menu(point):
            if table.itemAt(point) is None:
                return
            chosen = selected()
            actions = QMenu(table)
            if len(chosen) == 1:
                actions.addAction(icon("pen"), "Edit…", lambda: self.manual_time(chosen[0]))
                actions.addAction(icon("cut"), "Split…", lambda: self.split_time(chosen[0]))
            actions.addAction(icon("tags"), "Set codes…", lambda: self.set_session_codes(chosen))
            actions.addAction(
                icon("trash-alt"),
                "Remove %d sessions" % len(chosen) if len(chosen) > 1 else "Remove",
                lambda: self.remove_time(chosen),
            )
            actions.exec(table.viewport().mapToGlobal(point))

        table.customContextMenuRequested.connect(menu)
        self.sessions_table = table
        review = button("Needs review (%d)" % len(notes), self.toggle_time_review, "exclamation-triangle")
        review.setCheckable(True)
        review.setChecked(flagged)
        review.setEnabled(bool(notes))
        review.setToolTip("Sessions longer than 12 hours, usually a timer left running, and overlapping ones")
        self.work_layout.addWidget(
            row(
                label("Double-click a session to edit it. Delete removes the selected ones.", "muted"),
                None,
                review,
                button("Edit…", lambda: one(self.manual_time), "pen"),
                button("Codes…", lambda: self.set_session_codes(selected()), "tags"),
                button("Split…", lambda: one(self.split_time), "cut"),
                button("Remove", lambda: self.remove_time(selected()), "trash-alt"),
            )
        )
        self.work_layout.addWidget(table, 1)

    def toggle_time_review(self):
        self.time_review_only = not getattr(self, "time_review_only", False)
        QTimer.singleShot(0, self.refresh_page)

    def remove_time(self, entries):
        """Remove sessions, with Undo; they stay archived so other devices follow."""
        if not entries:
            self.toast.setText("Choose the sessions to remove.")
            return False
        ids = [e["id"] for e in entries]
        total = D.short_time(sum(e["end_at"] - e["start_at"] for e in entries))
        if not self.execute("time.remove", {"ids": ids}):
            return False
        self.undo_action = lambda: self.execute("time.restore", {"ids": ids})
        self.toast.setText(
            "Removed %s (%s) · Ctrl+Z to undo"
            % ("%d sessions" % len(ids) if len(ids) > 1 else "the session", total)
        )
        return True

    def manual_time(self, existing=None):
        if isinstance(existing, bool):
            existing = None
        e = existing or {}
        d = FormDialog(self, "Edit time entry" if existing else "Add time")
        f = QFormLayout()
        d.layout.addLayout(f)
        ticket = ticket_box(self, e.get("ticket_id", ""))
        f.addRow("Ticket", ticket)
        zone = D.ZoneInfo(self.data["settings"]["timezone"])
        now = datetime.now(zone)

        def edit_for(ms):
            w = QDateTimeEdit(
                QDateTime.fromString(
                    datetime.fromtimestamp(ms / 1000, zone).strftime("%Y-%m-%d %H:%M"), "yyyy-MM-dd HH:mm"
                )
            )
            w.setDisplayFormat("yyyy-MM-dd HH:mm")
            w.setCalendarPopup(True)
            return w

        start = edit_for(e.get("start_at", int(now.timestamp() * 1000)))
        end = edit_for(e.get("end_at", int(now.timestamp() * 1000) + 1800000))
        f.addRow("Start", start)
        f.addRow("End", end)
        note = QLineEdit(e.get("note", ""))
        f.addRow("Note", note)
        pj, task, follow = self.code_fields(
            e.get("ticket_id", ""), e.get("pj_code", ""), e.get("task_code", "")
        )
        ticket.currentIndexChanged.connect(lambda _: follow(chosen_ticket(ticket)))
        f.addRow("PJCD", pj)
        f.addRow("業務CD", task)
        d.code_fields = (pj, task)
        self.time_dialog = d
        if existing:

            def later(action):
                d.reject()
                QTimer.singleShot(0, action)

            d.layout.addWidget(
                row(
                    button("Split this session…", lambda: later(lambda: self.split_time(e)), "cut"),
                    button("Remove this session", lambda: later(lambda: self.remove_time([e])), "trash-alt"),
                    None,
                )
            )
        d.finish_form()
        while d.exec() == QDialog.Accepted:
            ticket_id = chosen_ticket(ticket)
            if ticket_id is None:
                error(self, "Choose a ticket from the list, or General work.")
                continue

            def stamp(w):
                return int(
                    datetime.strptime(w.dateTime().toString("yyyy-MM-dd HH:mm"), "%Y-%m-%d %H:%M")
                    .replace(tzinfo=zone)
                    .timestamp()
                    * 1000
                )

            payload = {
                "ticket_id": ticket_id,
                "start_at": stamp(start),
                "end_at": stamp(end),
                "note": note.text(),
                "pj_code": pj.value or "",
                "task_code": task.value or "",
            }
            if existing:
                payload["id"] = e["id"]
                before = {
                    k: e.get(k, "")
                    for k in ("ticket_id", "start_at", "end_at", "note", "pj_code", "task_code")
                }
            result = self.execute("time.add", payload)
            if result and existing:
                self.undo_action = lambda: self.execute("time.add", {"id": e["id"], **before})
                self.toast.setText("Session saved · Ctrl+Z to undo")
            return result
        return None
