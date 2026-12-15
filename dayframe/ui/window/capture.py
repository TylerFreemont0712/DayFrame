"""The Add dialog's wiring for tickets and events (new and existing)."""

from __future__ import annotations
from PySide6.QtCore import QTimer
from ...core import domain as D
from ..dialogs import AddDialog


class CaptureMixin:
    def quick_add(self, kind="ticket", existing=None, **defaults):
        if not self.data or kind not in ("ticket", "event"):
            return False
        if kind == "event" and not existing:
            defaults.setdefault(
                "date",
                defaults.pop(
                    "day",
                    getattr(self, "calendar_day", D.day_key(self.data["settings"]["timezone"]))
                    if self.page == "Calendar"
                    else D.day_key(self.data["settings"]["timezone"]),
                ),
            )
            if defaults.get("event_type") in ("birthday", "trip", "holiday"):
                defaults.setdefault("all_day", True)
        d = AddDialog(self, self.data, kind, defaults.get("project_id", self.project_id), existing, defaults)
        # New events saved with "Already done", to put on the timesheet once the dialog closes.
        finished = []

        def save_capture(k, p, section):
            if existing:
                p = {
                    "id": existing["id"],
                    **D.changes(existing, {key: value for key, value in p.items() if key != "id"}),
                }
                owner = d.event_owner if k == "event" else None
                fields = d.ticket_fields() if owner else {}
                changed = {key: value for key, value in fields.items() if owner.get(key) != value}
                if changed:
                    # The event and the ticket it is change together (D-112).
                    result = self.store.command("event.edit", {"event": p, "ticket": changed})
                else:
                    result = self.store.command(k + ".save", p)
            elif k == "ticket":
                capture = {"ticket": p, "section_id": section}
                if d.schedule():
                    capture["block"] = d.schedule()
                result = self.store.command("ticket.capture", capture)
            else:
                make, project = d.event_ticket()
                done = d.complete_after_save()
                result = self.store.command(
                    "event.capture",
                    {"event": p, "project_id": project, "ticket": make, "fields": d.ticket_fields()},
                )
                if done and result:
                    finished.append(result["id"])
            self.data = self.store.snapshot()
            d.snapshot = d.data = self.data
            d.project_changed()
            self.refresh_page()
            self.tick()
            self.toast.setText("Saved locally")
            return result

        d.set_submit_handler(save_capture)
        d.exec()
        if d.delete_requested and existing:
            QTimer.singleShot(0, lambda: self.delete_event(existing["id"]))
        if d.open_ticket_requested and existing:
            QTimer.singleShot(0, lambda: self.open_ticket_details(existing["ticket_id"]))
        if d.complete_requested and existing and d.saved_count:
            QTimer.singleShot(0, lambda: self.complete_work("event", existing["id"]))
        if finished:
            QTimer.singleShot(0, lambda: self.complete_items([("event", x) for x in finished]))
        if d.make_ticket_requested and existing:
            QTimer.singleShot(0, lambda: self.make_event_tickets([existing["id"]]))
        if d.archive_requested and existing:
            if self.execute("event.save", {"id": existing["id"], "archived": 1}):
                self.undo_action = lambda: self.execute("event.save", {"id": existing["id"], "archived": 0})
        return d.saved_count > 0

    # Templates ------------------------------------------------------------------------------

    def new_from_template(self, project_id=None, parent_ticket=None, values=None, group=None, chosen=None):
        """Open the template picker; the created tickets open in the inspector."""
        from ..template_dialog import TemplateDialog

        if not self.leave_editor():
            return []
        if not any(not p["archived"] for p in self.data["project"]):
            self.toast.setText("Create a project first")
            return []
        project_id = project_id or getattr(self, "project_id", None) or getattr(self, "tickets_project", None)
        dialog = TemplateDialog(self, project_id, parent_ticket, values, group, chosen)
        dialog.exec()
        return dialog.result_ids

    def create_from_template(self, template, values, project_id, due_date="", parent_id="", no_due=False):
        """Create a template's tickets in one step; Ctrl+Z moves them to the Trash again."""
        from ...core import templates as TP

        today = D.day_key(self.data["settings"]["timezone"])
        tickets = TP.instantiate(template, values, project_id, today, due_date, parent_id)
        if no_due:
            for t in tickets:
                t["due_date"] = ""
        created = self.execute("ticket.create_many", {"tickets": tickets}, refresh=False)
        if not created:
            return None
        main = created[0]
        self.undo_action = lambda: self.execute("trash.delete", {"kind": "ticket", "id": main["id"]})
        self.toast.setText(
            "Created "
            + main["title"]
            + (" with %d child tickets" % (len(created) - 1) if len(created) > 1 else "")
            + " · Ctrl+Z to undo"
        )
        if self.page in ("Projects", "Tickets"):
            self.selected = main["id"]
        QTimer.singleShot(0, self.refresh_page)
        return created

    def save_as_template(self, ticket):
        """Keep a ticket (title, description, labels, estimate, checklist, child titles) as a
        saved template for its project."""
        from ...core import templates as TP
        from ..widgets import ask_text

        name = ask_text(self, "Save as template", "Template name", ticket["title"])
        if not name:
            return None
        children = [
            t for t in self.data["ticket"] if t.get("parent_id") == ticket["id"] and not t["archived"]
        ]
        saved = self.execute("template.save", TP.from_ticket(ticket, children, name.strip()), refresh=False)
        if saved:
            self.undo_action = lambda: self.execute("template.save", {"id": saved["id"], "archived": 1})
            self.toast.setText("Saved the template " + saved["name"] + " · Ctrl+Z to undo")
        return saved
