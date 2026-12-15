"""Deleting projects, tickets and events into the Trash, and the Trash view.

Delete asks first, says what goes with it (a project's tickets, a ticket's children), and
Ctrl+Z brings it all back. The Trash lists what was deleted, newest first, with Restore
and Delete permanently. Deleting syncs; deleting permanently is for this device only.
The Store does the work (trash.delete, trash.restore, trash.purge).
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from ...core import domain as D
from ...core import planning as P
from ..code_dialogs import confirm, confirm_with_option
from ..widgets import button, column, label, panel, row

KIND_NAMES = {"project": "Project", "ticket": "Ticket", "event": "Event", "note": "Note"}


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


class TrashMixin:
    def descendants_of(self, ticket_id):
        found, todo = [], [ticket_id]
        tickets = [t for t in self.data["ticket"] if not t["archived"]]
        while todo:
            parent = todo.pop()
            for t in tickets:
                if t["parent_id"] == parent and t["id"] not in found:
                    found.append(t["id"])
                    todo.append(t["id"])
        return found

    def delete_record(self, kind, record_id, ask=True):
        """Move a project, ticket or event to the Trash after a confirmation; Ctrl+Z restores."""
        if not self.leave_editor():
            return None
        if kind == "ticket":
            t = self.find_ticket(record_id)
            if not t:
                return None
            name = self.ticket_key(t) + " “" + t["title"] + "”"
            children = len(self.descendants_of(record_id))
            extra = (" Its " + plural(children, "child ticket") + " go with it.") if children else ""
            if t.get("ticket_type") == D.EVENT_TICKET and P.event_ticket(self.data, record_id):
                extra += " Its calendar event goes with it."
        elif kind == "project":
            p = next((p for p in self.data["project"] if p["id"] == record_id), None)
            if not p:
                return None
            name = "project “" + p["name"] + "”"
            count = sum(t["project_id"] == record_id and not t["archived"] for t in self.data["ticket"])
            extra = (" Its " + plural(count, "ticket") + " go with it.") if count else ""
        else:
            e = next((e for e in self.data["event"] if e["id"] == record_id), None)
            if not e:
                return None
            name = "event “" + e["title"] + "” on " + e["date"]
            owner = self.find_ticket(e.get("ticket_id", ""))
            extra = " Its ticket " + self.ticket_key(owner) + " goes with it." if owner else ""
        if ask and not confirm(
            self,
            "Delete " + KIND_NAMES[kind].lower(),
            "Move " + name + " to the Trash?" + extra,
            warning="It disappears from every view and from your other devices after they sync. "
            "Time tracked on it stays on your timesheet. Restore it from the Trash, or press "
            "Ctrl+Z right away.",
            action="Delete",
        ):
            return None
        if kind == "ticket" and hasattr(self, "release_drafts"):
            self.release_drafts()
        result = self.execute("trash.delete", {"kind": kind, "id": record_id}, refresh=False)
        if not result:
            return None
        if self.selected in result["tickets"] or self.selected == record_id:
            self.selected = None
        if getattr(self, "tickets_ticket", None) in result["tickets"]:
            self.tickets_ticket = None
        if kind == "project" and self.project_id == record_id:
            self.project_id = None
            self.project_view = "Kanban"
        self.undo_action = lambda: self.restore_record(kind, record_id)
        moved = plural(len(result["tickets"]), "ticket") if kind == "project" else ""
        self.toast.setText(
            "Moved " + name + (" and " + moved if moved else "") + " to the Trash · Ctrl+Z to undo"
        )
        QTimer.singleShot(0, self.refresh_page)
        return result

    def delete_ticket(self, t, ask=True):
        return self.delete_record("ticket", t["id"], ask)

    def delete_project(self, project_id, ask=True):
        return self.delete_record("project", project_id, ask)

    def delete_event(self, event_id, ask=True):
        return self.delete_record("event", event_id, ask)

    def restore_record(self, kind, record_id):
        result = self.execute("trash.restore", {"kind": kind, "id": record_id})
        if result:
            self.toast.setText(
                "Restored from the Trash"
                + (" with " + plural(len(result["tickets"]), "ticket") if kind == "project" else "")
            )
        return result

    def purge_record(self, item):
        what = KIND_NAMES[item["kind"]].lower() + " “" + item["title"] + "”"
        if item["tickets"]:
            what += " and " + plural(
                item["tickets"], "ticket" if item["kind"] == "project" else "child ticket"
            )
        warning = (
            "This cannot be undone. Comments, screenshots, files and work blocks on it are "
            "removed. Time tracked on it stays on the timesheet as General work with its codes "
            "and the ticket's title as the note. Other devices keep it in their Trash."
        )
        if item["kind"] == "note":
            warning = "This cannot be undone. Other devices keep it in their Trash."
        notes = self.purged_notes(item)
        if notes:
            # Notes about a ticket stay in Knowledge unless the owner lets them go (D-126).
            choice = confirm_with_option(
                self,
                "Delete permanently",
                "Delete " + what + " permanently from this device?",
                "Delete your " + ("note" if notes == 1 else "%d notes" % notes) + " on it in Knowledge too",
                warning=warning,
                action="Delete permanently",
            )
            if choice is None:
                return None
            return self.execute("trash.purge", {"kind": item["kind"], "id": item["id"], "notes": choice})
        if not confirm(
            self,
            "Delete permanently",
            "Delete " + what + " permanently from this device?",
            warning=warning,
            action="Delete permanently",
        ):
            return None
        return self.execute("trash.purge", {"kind": item["kind"], "id": item["id"]})

    def purged_notes(self, item):
        """How many tickets going for good with item have a note with the owner's text."""
        if item["kind"] not in ("ticket", "project", "event"):
            return 0
        texts = self.store.note_texts()
        if item["kind"] == "project":
            ids = [t["id"] for t in self.data["ticket"] if t["project_id"] == item["id"]]
        elif item["kind"] == "event":
            event = next((e for e in self.data["event"] if e["id"] == item["id"]), {})
            ids = [event.get("ticket_id")] if event.get("ticket_id") else []
        else:
            stamp = (self.find_ticket(item["id"]) or {}).get("deleted_at")
            ids = [item["id"]] + [
                t["id"]
                for t in self.data["ticket"]
                if stamp and t["deleted_at"] == stamp and t["id"] != item["id"]
            ]
        return sum(1 for i in ids if texts.get(D.note_id("ticket", i), "").strip())

    def trash_count(self):
        return len(self.store.trash())

    def trash_view(self):
        """The Trash: deleted projects, tickets and events with Restore and Delete permanently."""
        items = self.store.trash()
        box, bl = panel()
        bl.addWidget(
            row(
                label("Trash", "section"),
                label(plural(len(items), "item"), "count"),
                label(
                    "Deleted projects, tickets, events and notes. Restore brings back everything that was "
                    "deleted with it.",
                    "muted",
                ),
                None,
            )
        )
        if not items:
            bl.addWidget(label("The Trash is empty.", "muted"))
            page, pl = column()
            pl.addWidget(box)
            pl.addStretch()
            return page
        table = QTableWidget(len(items), 5)
        table.setObjectName("trashTable")
        table.setAccessibleName("Trash")
        table.setHorizontalHeaderLabels(["Kind", "Name", "Project", "Includes", "Deleted"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.verticalHeader().hide()
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for r, item in enumerate(items):
            name = item["title"]
            if item["kind"] == "ticket":
                name = item.get("project_key", "T") + " · " + item["id"][:6].upper() + "  " + name
            includes = ""
            if item["tickets"]:
                includes = plural(item["tickets"], "ticket" if item["kind"] == "project" else "child ticket")
            values = [
                KIND_NAMES[item["kind"]],
                name,
                item["project"] or item.get("date", ""),
                includes,
                datetime.fromtimestamp(item["deleted_at"] / 1000).strftime("%Y-%m-%d %H:%M"),
            ]
            for c, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.UserRole, r)
                table.setItem(r, c, cell)
        bl.addWidget(table, 1)

        def chosen():
            rows = sorted({index.row() for index in table.selectedIndexes()})
            return [items[r] for r in rows]

        def restore():
            picked = chosen()
            if not picked:
                self.toast.setText("Choose what to restore")
                return
            for item in picked:
                if not self.restore_record(item["kind"], item["id"]):
                    break

        def purge():
            picked = chosen()
            if len(picked) != 1:
                self.toast.setText("Choose one item to delete permanently")
                return
            self.purge_record(picked[0])

        table.cellDoubleClicked.connect(lambda r, c: self.restore_record(items[r]["kind"], items[r]["id"]))
        bl.addWidget(
            row(
                label("Double-click restores.", "muted"),
                None,
                button("Delete permanently…", purge, "trash-alt"),
                button("Restore", restore, "undo", True),
            )
        )
        return box
