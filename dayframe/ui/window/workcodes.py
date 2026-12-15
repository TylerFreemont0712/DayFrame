"""Work codes on the window (D-098): the code library, codes on sessions and projects, and
the Time page's Timesheet view, which lays a week out like the company sheet.

The widgets live in ui/views/workcodes.py; the saving, with Undo, happens here.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QFileDialog, QFormLayout, QHeaderView

from ...core import domain as D
from ...core import weekly as W
from ...core import workcodes as WC
from ...core import xlsx
from ..views.charts import stat_tile
from ..views.workcodes import CodeField, CodeLibraryDialog, TimesheetTable
from ..widgets import FormDialog, button, column, error, label, panel, row, scroll
from .tracking import fit_height, read_only_table

MAX_LISTED = 8


class WorkCodesMixin:
    # Library ------------------------------------------------------------------------------------

    def open_code_library(self, code_type=WC.TASK):
        dialog = CodeLibraryDialog(self, code_type)
        dialog.exec()
        if getattr(self, "page", "") == "Time":
            self.refresh_page()

    def save_work_code(self, payload):
        before = WC.all_codes(self.data).get(payload.get("id", ""))
        result = self.execute("workcode.save", payload, refresh=False)
        if not result:
            return None
        if before:
            old = {k: before[k] for k in payload if k != "id"}
            self.undo_action = lambda: self.execute("workcode.save", {"id": before["id"], **old})
            self.toast.setText("Saved %s · Ctrl+Z to undo" % result["code"])
        else:
            self.undo_action = lambda: self.execute("workcode.save", {"id": result["id"], "archived": 1})
            self.toast.setText("Added %s · Ctrl+Z to undo" % result["code"])
        return result

    def remove_work_codes(self, ids, restore=False):
        """Remove codes from the lists, or bring removed ones back. Removed codes stay in the
        library, so sessions booked to them keep their label."""
        value = 0 if restore else 1
        try:
            with self.store.atomic():
                for code_id in ids:
                    self.store.command("workcode.save", {"id": code_id, "archived": value})
        except ValueError as exc:
            error(self, exc)
            return False
        self.data = self.store.snapshot()
        self.tick()

        def undo():
            try:
                with self.store.atomic():
                    for code_id in ids:
                        self.store.command("workcode.save", {"id": code_id, "archived": 1 - value})
            except ValueError as exc:
                error(self, exc)
                return
            self.data = self.store.snapshot()
            self.refresh_page()

        self.undo_action = undo
        count = "%d codes" % len(ids) if len(ids) > 1 else "the code"
        self.toast.setText(("Restored " if restore else "Removed ") + count + " · Ctrl+Z to undo")
        return True

    def set_project_codes(self, project_id, pj, task):
        project = next((p for p in self.data["project"] if p["id"] == project_id), None)
        if not project:
            return False
        before = {"pj_code": project.get("pj_code", ""), "task_code": project.get("task_code", "")}
        after = {"pj_code": pj or "", "task_code": task or ""}
        if before == after:
            return True
        if not self.execute("project.save", {"id": project_id, **after}, refresh=False):
            return False
        self.undo_action = lambda: self.execute("project.save", {"id": project_id, **before})
        self.toast.setText("Codes saved for " + project["name"] + " · Ctrl+Z to undo")
        return True

    def set_label_code(self, name, code_type, code_id):
        """Tickets with the label name book code_id (or no code of the type with ""), with Undo."""
        changed = self.execute(
            "workcode.label", {"label": name, "code_type": code_type, "code_id": code_id or ""}, refresh=False
        )
        if changed is None:
            return False
        if changed:

            def undo():
                with self.store.atomic():
                    for code in changed:
                        self.store.command("workcode.save", code)
                self.refresh()

            self.undo_action = undo
            self.toast.setText(
                "The %s label books %s · Ctrl+Z to undo"
                % (name, WC.label(WC.all_codes(self.data).get(code_id)) if code_id else "no code of its own")
            )
        return True

    def set_general_codes(self, pj, task):
        return self.execute(
            "settings.save", {"generalPjCode": pj or "", "generalTaskCode": task or ""}, refresh=False
        )

    # Codes on sessions --------------------------------------------------------------------------

    def code_fields(self, ticket_id, pj="", task="", mixed=(False, False)):
        """A PJCD and a 業務CD field whose defaults follow the ticket (None: several tickets)."""
        several = ticket_id is None

        def default_of(code_type, booked=""):
            if several:
                return "Follow each session's defaults"
            return WC.default_text(self.data, code_type, ticket_id, booked).replace("Default: ", "Default · ")

        pj_field = CodeField(self, WC.PROJECT, pj, default_of(WC.PROJECT), mixed=mixed[0])
        task_field = CodeField(self, WC.TASK, task, default_of(WC.TASK, pj), mixed=mixed[1])

        def booked_pj():
            if pj_field.value:
                return pj_field.value
            return "" if several else WC.defaults(self.data, ticket_id)["pj"]

        def variant():
            code = WC.all_codes(self.data).get(booked_pj())
            return code["variant"] if code else ""

        task_field.variant_of = variant
        pj_field.changed.connect(
            lambda _: task_field.set_default_text(default_of(WC.TASK, pj_field.value or ""))
        )

        def follow_ticket(new_ticket):
            nonlocal ticket_id, several
            ticket_id, several = new_ticket, new_ticket is None
            pj_field.set_default_text(default_of(WC.PROJECT))
            task_field.set_default_text(default_of(WC.TASK, pj_field.value or ""))

        return pj_field, task_field, follow_ticket

    def set_session_codes(self, entries):
        """Set the PJCD and 業務CD of saved sessions, with Undo."""
        saved = [e for e in entries if e.get("id") != "running"]
        if not saved:
            self.toast.setText(
                "Choose saved sessions. The running timer follows the defaults until it stops."
            )
            return False
        tickets = {e["ticket_id"] for e in saved}
        pj_values = {e.get("pj_code", "") for e in saved}
        task_values = {e.get("task_code", "") for e in saved}
        dialog = FormDialog(self, "Codes for %d session%s" % (len(saved), "s" if len(saved) > 1 else ""))
        dialog.setObjectName("sessionCodes")
        dialog.resize(560, 320)
        pj, task, _ = self.code_fields(
            next(iter(tickets)) if len(tickets) == 1 else None,
            next(iter(pj_values)) if len(pj_values) == 1 else "",
            next(iter(task_values)) if len(task_values) == 1 else "",
            (len(pj_values) > 1, len(task_values) > 1),
        )
        dialog.pj_field, dialog.task_field = pj, task
        form = QFormLayout()
        form.addRow("PJCD", pj)
        form.addRow("業務CD", task)
        dialog.layout.addLayout(form)
        zone = D.ZoneInfo(self.data["settings"]["timezone"])
        lines = []
        for e in sorted(saved, key=lambda e: e["start_at"])[:MAX_LISTED]:
            ticket = self.find_ticket(e["ticket_id"])
            lines.append(
                datetime.fromtimestamp(e["start_at"] / 1000, zone).strftime("%a %m/%d %H:%M")
                + "  "
                + D.short_time(e["end_at"] - e["start_at"])
                + "  "
                + (ticket["title"] if ticket else "General work")
            )
        if len(saved) > MAX_LISTED:
            lines.append("and %d more" % (len(saved) - MAX_LISTED))
        listing = label("\n".join(lines), "muted")
        listing.setWordWrap(True)
        dialog.layout.addWidget(listing)
        hint = label(
            "Choose “Follow the defaults” to let a session follow its ticket and project again.", "muted"
        )
        hint.setWordWrap(True)
        dialog.layout.addWidget(hint)
        dialog.finish_form()
        self.session_codes_dialog = dialog
        if dialog.exec() != QDialog.Accepted:
            return False
        return self.apply_session_codes(saved, pj.value, task.value)

    def apply_session_codes(self, entries, pj=None, task=None):
        """Set codes on sessions; None leaves that code as each session has it."""
        items, before = [], []
        for e in entries:
            item = {"id": e["id"]}
            if pj is not None:
                item["pj_code"] = pj
            if task is not None:
                item["task_code"] = task
            if any(e.get(k, "") != v for k, v in item.items() if k != "id"):
                items.append(item)
                before.append({"id": e["id"], **{k: e.get(k, "") for k in item if k != "id"}})
        if not items:
            return True
        if not self.execute("time.codes", {"items": items}):
            return False
        self.undo_action = lambda: self.execute("time.codes", {"items": before})
        self.toast.setText(
            "Codes set on %d session%s · Ctrl+Z to undo" % (len(items), "s" if len(items) > 1 else "")
        )
        return True

    # Timesheet ----------------------------------------------------------------------------------

    def timesheet(self):
        return WC.timesheet(self.data, self.time_sunday(), int(time.time() * 1000))

    def time_timesheet_view(self):
        sheet = self.timesheet()
        sunday = self.time_sunday()
        span = (
            sunday.strftime("%b %d").replace(" 0", " ")
            + " – "
            + (sunday + timedelta(days=6)).strftime("%b %d, %Y").replace(" 0", " ")
        )
        filling = QCheckBox("Fill days to their hours")
        filling.setObjectName("timesheetFill")
        filling.setChecked(bool(self.data["settings"].get("timesheetFill", True)))
        filling.setToolTip(
            "General work's row takes what is left of each worked day's hours (7.5 h on a "
            "09:30-18:00 day with an hour's break), so meetings and other work come out of it."
        )
        filling.toggled.connect(self.set_timesheet_fill)
        self.work_layout.addWidget(
            row(
                button("", lambda: self.move_time_week(-1), "chevron-left"),
                label(span, "section"),
                button("", lambda: self.move_time_week(1), "chevron-right"),
                button("This week", lambda: self.move_time_week(None), "calendar-day"),
                None,
                filling,
                button("Copy", self.copy_timesheet, "copy"),
                button("Export to Excel…", self.export_timesheet, "file-excel", True),
            )
        )
        tiles = [
            stat_tile("Booked", "%.1f h" % sheet["total"], "Rounded per day to half hours"),
            stat_tile("Tracked", W.hours(sheet["ms"])),
            stat_tile(
                "Without codes",
                str(sheet["missing"]),
                "Rows that need a PJCD or 業務CD" if sheet["missing"] else "Every row has its codes",
                not sheet["missing"],
            ),
        ]
        self.work_layout.addWidget(row(*tiles, None))
        content, body = column(spacing=8)
        if not WC.codes(self.data, WC.TASK) and not WC.codes(self.data, WC.PROJECT):
            card, layout = panel("The code library is empty")
            layout.addWidget(
                row(
                    label("Add your PJCD and 業務CD codes, then set a PJCD on your projects.", "muted"),
                    None,
                    button("Work codes…", lambda: self.open_code_library(), "book", True),
                )
            )
            body.addWidget(card)
        if self.data["settings"].get("timesheetFill", True):
            body.addWidget(self.timesheet_fill_note(sheet))
        if sheet["rows"]:
            table = TimesheetTable(sheet)
            table.cellDoubleClicked.connect(
                lambda r, c: self.set_row_codes([table.rows[r]]) if r < len(table.rows) else None
            )
            self.timesheet_table = table
            body.addWidget(table)
            sessions_card, sessions_layout = panel("Sessions")
            hint = label("Select a row to see its sessions.", "muted")
            holder, holder_layout = column()
            sessions_layout.addWidget(hint)
            sessions_layout.addWidget(holder)
            self.timesheet_sessions = (hint, holder_layout)
            table.itemSelectionChanged.connect(lambda: self.show_row_sessions(table.selected_rows()))
            body.addWidget(
                row(
                    label(
                        "Double-click a row to set its codes. Hours are rounded per day to the nearest "
                        "half hour.",
                        "muted",
                    ),
                    None,
                    button("Set codes…", lambda: self.set_row_codes(table.selected_rows()), "tags"),
                )
            )
            body.addWidget(sessions_card)
        else:
            card, layout = panel("No time this week")
            layout.addWidget(label("Sessions you track this week show here, booked to their codes.", "muted"))
            body.addWidget(card)
        body.addStretch()
        self.work_layout.addWidget(scroll(content), 1)

    def timesheet_fill_note(self, sheet):
        """What the fill did this week, or how to turn it on (D-117)."""
        fill = WC.fill_codes(self.data)
        if not fill:
            return row(
                label(
                    "Set General work's PJCD and 業務CD to fill each worked day to its hours.",
                    "muted",
                ),
                None,
                button("Work codes…", lambda: self.open_code_library(), "book"),
            )
        library = WC.all_codes(self.data)
        days = [
            "%s(%s) %.1f h" % (d["date"][5:].replace("-", "/"), d["weekday"], hours)
            for d, hours in zip(sheet["days"], sheet["fill"])
            if hours
        ]
        text = "%s · %s fills each worked day to its hours; other rows take their time from it." % (
            library[fill[0]]["code"],
            library[fill[1]]["code"],
        )
        text += " " + (", ".join(days) if days else "No worked days yet this week.")
        note = label(text, "muted")
        note.setObjectName("timesheetFillNote")
        note.setWordWrap(True)
        return note

    def set_timesheet_fill(self, on):
        if self.execute("settings.save", {"timesheetFill": bool(on)}):
            self.toast.setText(
                "Worked days are filled to their hours" if on else "The timesheet shows tracked time only"
            )

    def row_entries(self, rows):
        ids = [i for r in rows for i in r["entries"]]
        by_id = {e["id"]: e for e in W.entries_with_timer(self.data, int(time.time() * 1000))}
        return [by_id[i] for i in dict.fromkeys(ids) if i in by_id]

    def set_row_codes(self, rows):
        if not rows:
            self.toast.setText("Choose the rows to set codes for.")
            return False
        return self.set_session_codes(self.row_entries(rows))

    def show_row_sessions(self, rows):
        if getattr(self, "timesheet_sessions", None) is None:
            return
        hint, layout = self.timesheet_sessions
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        entries = sorted(self.row_entries(rows), key=lambda e: e["start_at"])
        zone = D.ZoneInfo(self.data["settings"]["timezone"])
        values = []
        for e in entries:
            ticket = self.find_ticket(e["ticket_id"])
            values.append(
                [
                    datetime.fromtimestamp(e["start_at"] / 1000, zone).strftime("%a %m/%d"),
                    datetime.fromtimestamp(e["start_at"] / 1000, zone).strftime("%H:%M"),
                    "running"
                    if e.get("running")
                    else datetime.fromtimestamp(e["end_at"] / 1000, zone).strftime("%H:%M"),
                    D.short_time(e["end_at"] - e["start_at"]),
                    ticket["title"] if ticket else "General work",
                    e.get("note", ""),
                    WC.explain(self.data, e),
                ]
            )
        table = read_only_table(
            ["Day", "Start", "End", "Time", "Ticket / activity", "Note", "Codes from"], values
        )
        table.setObjectName("timesheetSessions")
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        table.cellDoubleClicked.connect(
            lambda r, c: self.manual_time(entries[r]) if not entries[r].get("running") else None
        )
        fit_height(table)
        hint.setText(
            "%d session%s · double-click one to edit it" % (len(entries), "s" if len(entries) != 1 else "")
            if entries
            else "Select a row to see its sessions."
        )
        if entries:
            layout.addWidget(table)

    def copy_timesheet(self):
        QApplication.clipboard().setText(WC.tsv(self.timesheet()))
        self.toast.setText("Copied the timesheet. Paste it into the company sheet or Excel.")

    def export_timesheet(self):
        sheet = self.timesheet()
        folder = Path.home() / "Documents"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save the timesheet",
            str((folder if folder.is_dir() else Path.home()) / ("工数 " + sheet["week_start"] + ".xlsx")),
            "Excel workbook (*.xlsx)",
        )
        if not path:
            return None
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            xlsx.write(path, [WC.xlsx_sheet(sheet)], freeze_from=0)
        except (OSError, ValueError) as exc:
            error(self, exc)
            return None
        self.toast.setText("Saved " + Path(path).name)
        return path
