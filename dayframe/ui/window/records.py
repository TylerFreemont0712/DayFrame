"""Read-only lookups over the current snapshot shared by every page."""

from __future__ import annotations
from ...core import domain as D
from ...core import planning


class RecordLookups:
    def find_ticket(self, ticket_id):
        return next((t for t in self.data["ticket"] if t["id"] == ticket_id), None)

    def ticket_key(self, t):
        p = next((p for p in self.data["project"] if p["id"] == t["project_id"]), {})
        # The stable short UUID identifies tickets across devices.
        return p.get("project_key", "T") + " · " + t["id"][:6].upper()

    def blocked(self, t):
        return any(b["status"] != "done" for b in self.blockers_of(t))

    def blockers_of(self, t):
        """The ticket's blockers that still exist (not in the Trash), finished or not."""
        return [b for b in map(self.find_ticket, t["dependencies"]) if b and not b.get("deleted_at")]

    def blocked_note(self, t):
        return D.blocking_summary(self.blockers_of(t))

    def due_mark(self, t):
        """ "overdue", "today", "next" (the next work day) or "" for a ticket's deadline. The
        next work day is worked out once per snapshot and day, not for every card painted."""
        today = D.day_key(self.data["settings"]["timezone"])
        cached = self.__dict__.get("_next_work_day")
        if not cached or cached[0] is not self.data or cached[1] != today:
            cached = (self.data, today, planning.next_work_day(self.data, today).isoformat())
            self.__dict__["_next_work_day"] = cached
        return planning.due_mark(t, today, cached[2])

    def hidden_projects(self):
        """Projects whose tickets this device keeps out of "All projects" lists (existing ones)."""
        hidden = set(self.data["settings"].get("hiddenProjects") or [])
        return {p["id"] for p in self.data["project"] if p["id"] in hidden}

    def shown_tickets(self, tickets, keep=""):
        """tickets without those of hidden projects; keep (such as the timer's ticket) stays."""
        hidden = self.hidden_projects()
        if not hidden:
            return list(tickets)
        return [t for t in tickets if t["project_id"] not in hidden or t["id"] == keep]

    def shown_data(self):
        """The snapshot without the tickets of hidden projects (the timer's ticket stays), for
        planning views such as Home and the calendar. Kept until the data or the choice changes."""
        hidden = self.hidden_projects()
        if not hidden:
            return self.data
        timer = next((x for x in self.data["timer"] if x["id"] == "active"), None) or {}
        key = (id(self.data), tuple(sorted(hidden)), timer.get("ticket_id") or "")
        cached = self.__dict__.get("_shown_data")
        if not cached or cached[0] != key or cached[1] is not self.data:
            shown = {**self.data, "ticket": self.shown_tickets(self.data["ticket"], keep=key[2])}
            cached = (key, self.data, shown)
            self.__dict__["_shown_data"] = cached
        return cached[2]

    def set_hidden_projects(self, project_ids):
        """Keep these projects' tickets out of "All projects" lists on this device."""
        known = {p["id"] for p in self.data["project"]}
        hidden = sorted(set(project_ids) & known)
        if hidden != sorted(self.data["settings"].get("hiddenProjects") or []):
            self.execute("settings.save", {"hiddenProjects": hidden})

    def project_name(self, project_id):
        return next((p["name"] for p in self.data["project"] if p["id"] == project_id), "Project")

    def code_repo(self, project_id):
        """The project's active repository connection, if any."""
        return next(
            (r for r in self.data.get("repo", []) if r["project_id"] == project_id and not r["archived"]),
            None,
        )

    def changeset_count(self, ticket_id):
        return sum(c["ticket_id"] == ticket_id and not c["archived"] for c in self.data.get("changeset", []))

    def tracked_ms(self, ticket_id):
        return sum(e["end_at"] - e["start_at"] for e in self.data["entry"] if e["ticket_id"] == ticket_id)
