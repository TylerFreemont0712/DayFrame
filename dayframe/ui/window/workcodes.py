"""Work codes on the window (D-098): the code library, codes on sessions and projects, and
the Time page's Timesheet view, which lays a week out like the company sheet.

The widgets live in ui/views/workcodes.py; the saving, with Undo, happens here.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QFormLayout, QHeaderView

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

    def seed_work_codes(self, force=False):
        """Add the starter codes. Without force this happens once, when the library is empty,
        and on a device set up for sync only after a sync, so codes the hub already has are
        not added a second time."""
        if not force:
            if not self.data or self.data.get("workcode"):
                return []
            settings = self.data["settings"]
            if (
                settings.get("syncEnabled")
                and settings.get("syncUrl")
                and not getattr(self, "synced_once", False)
            ):
                return []
        try:
            added = self.store.command("workcode.seed")
        except ValueError as exc:
            error(self, exc)
            return []
        self.data = self.store.snapshot()
        if force:
            self.toast.setText(
                "Added %d starter codes" % len(added)
                if added
                else "Every starter code is already in the library"
            )
        return added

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
        self.work_layout.addWidget(
            row(
                button("", lambda: self.move_time_week(-1), "chevron-left"),
                label(span, "section"),
                button("", lambda: self.move_time_week(1), "chevron-right"),
                button("This week", lambda: self.move_time_week(None), "calendar-day"),
                None,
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
                    label(
                        "Add the starter PJCD and 業務CD codes, then set a PJCD on your projects.", "muted"
                    ),
                    None,
                    button("Add starter codes", lambda: self.seed_and_refresh(), "magic", True),
                )
            )
            body.addWidget(card)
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

    def seed_and_refresh(self):
        self.seed_work_codes(force=True)
        self.refresh_page()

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
