"""Calendar page: week timeline, mini month, upcoming list and drag edits."""

from __future__ import annotations
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QSplitter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from ...core import domain as D, planning as P
from ..code_dialogs import confirm
from ..views.calendar import MiniMonth, UpcomingPanel, WeekCalendar
from ..widgets import button, label, panel, row
from .trash import plural


def local_clock(ms, zone):
    """HH:mm of a moment in the workspace zone."""
    return datetime.fromtimestamp(ms / 1000, ZoneInfo(zone)).strftime("%H:%M")


class CalendarPage:
    def show_calendar(self):
        day = getattr(self, "calendar_day", D.day_key(self.data["settings"]["timezone"]))
        start = P.sunday(day)
        end = start + timedelta(days=6)
        self.page_header.layout().addWidget(
            button("Today", lambda: self.calendar_selected(D.day_key(self.data["settings"]["timezone"])))
        )
        self.page_header.layout().addWidget(
            button(
                "",
                lambda: self.calendar_selected((date.fromisoformat(day) - timedelta(days=7)).isoformat()),
                "chevron-left",
            )
        )
        self.page_header.layout().addWidget(
            label(start.strftime("%b %d") + " – " + end.strftime("%b %d, %Y"), "section")
        )
        self.page_header.layout().addWidget(
            button(
                "",
                lambda: self.calendar_selected((date.fromisoformat(day) + timedelta(days=7)).isoformat()),
                "chevron-right",
            )
        )
        waiting = len(self.untied_work_events())
        if waiting:
            tie = button("Make tickets", lambda: QTimer.singleShot(0, self.make_event_tickets), "ticket-alt")
            tie.setObjectName("makeEventTickets")
            tie.setToolTip(
                "Make the %s that are not tickets yet into tickets (D-110)" % plural(waiting, "work event")
            )
            self.page_header.layout().addWidget(tie)
        self.page_header.layout().addWidget(
            button("Add event", lambda: self.quick_add("event", day=day), "plus", True)
        )
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(3)
        side = QSplitter(Qt.Vertical)
        side.setHandleWidth(5)
        side.setMinimumWidth(246)
        side.setMaximumWidth(360)
        side.setChildrenCollapsible(False)
        self.mini_month = MiniMonth(self, day)
        self.upcoming_panel = UpcomingPanel(self, day)
        side.addWidget(self.mini_month)
        side.addWidget(self.upcoming_panel)
        side.setSizes([290, 310])
        side.setStretchFactor(1, 1)
        self.week_calendar = WeekCalendar(self, day)
        split.addWidget(side)
        split.addWidget(self.week_calendar)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([290, 900])
        self.work_layout.addWidget(split, 1)
        hint = label(
            "Sunday–Saturday · click to edit · drag timed cards to move · drag their bottom edge to resize · double-click empty time to add",
            "muted",
        )
        hint.setWordWrap(True)
        self.work_layout.addWidget(hint)

    # Event tickets (D-110) ------------------------------------------------------------------

    def untied_work_events(self):
        """Live work events that are not tickets yet."""
        tickets = {t["id"]: t for t in self.data["ticket"] if not t.get("deleted_at")}
        return [
            e
            for e in self.data["event"]
            if not e["archived"]
            and e["event_type"] in D.TICKET_EVENT_TYPES
            and e.get("ticket_id") not in tickets
        ]

    def make_event_tickets(self, ids=None, ask=True):
        """Make work events into tickets: all that are not tickets yet, after a confirmation, or
        those in ids. Ctrl+Z makes them plain events again and moves the tickets to the Trash."""
        if not self.leave_editor():
            return None
        if ids is None:
            count = len(self.untied_work_events())
            if not count:
                self.toast.setText("Every work event is already a ticket")
                return None
            if ask and not confirm(
                self,
                "Make tickets of work events",
                "Make %s into tickets?" % plural(count, "work event"),
                warning="Meetings, appointments, work sessions and other events become tickets in the "
                "Calendar project, so time, comments, files and codes work on them. Events that have "
                "ended become Complete tickets. Birthdays, trips, holidays, personal plans and "
                "routines stay calendar entries. Ctrl+Z undoes it.",
                action="Make tickets",
            ):
                return None
        made = self.execute("event.make_tickets", {} if ids is None else {"ids": list(ids)}, refresh=False)
        if not made:
            return made
        self.undo_action = lambda: self.execute("event.unmake_tickets", {"made": made})
        if len(made) == 1:
            ticket = self.store.read("ticket", made[0]["ticket"])
            self.toast.setText("Made the ticket " + self.ticket_key(ticket) + " · Ctrl+Z to undo")
        else:
            self.toast.setText("Made " + plural(len(made), "ticket") + " · Ctrl+Z to undo")
        QTimer.singleShot(0, self.refresh_page)
        return made

    def event_when(self, event):
        """An event's dates and times in one line, such as Tue 2026-12-01 · 10:00–11:00."""
        first = date.fromisoformat(event["date"])
        text = first.strftime("%a ") + event["date"]
        if event.get("end_date") and event["end_date"] != event["date"]:
            text += " – " + date.fromisoformat(event["end_date"]).strftime("%a ") + event["end_date"]
        if event.get("start_time") and event.get("end_time"):
            text += " · " + event["start_time"] + "–" + event["end_time"]
        else:
            text += " · all day"
        return text

    def ticket_event_panel(self, side, t):
        """On an event ticket's page: the event it is, with Edit event and Show in calendar."""
        if t.get("ticket_type") != D.EVENT_TICKET:
            return
        event = P.event_ticket(self.data, t["id"])
        box, bl = panel("Event")
        box.setAccessibleName("Event")
        if not event:
            gone = label("Its calendar event was removed; this is an ordinary ticket now.", "muted")
            gone.setWordWrap(True)
            bl.addWidget(gone)
            side.addWidget(box)
            return
        lines = [self.event_when(event), P.TYPE_NAMES.get(event["event_type"], "Event")]
        if event.get("location"):
            lines.append(event["location"])
        if event.get("recurrence") == "yearly":
            lines.append("Repeats every year")
        elif event["archived"]:
            lines.append("The event is archived")
        elif t["status"] != "done":
            lines.append("Completes itself when it ends")
        for line in lines:
            text = label(line, "muted" if line != lines[0] else "")
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            bl.addWidget(text)
        if event.get("description"):
            about = label(event["description"], "muted")
            about.setWordWrap(True)
            bl.addWidget(about)

        def edit():
            record = self.store.read("event", event["id"])
            if record and self.leave_editor():
                self.quick_add("event", record)

        def show():
            if self.leave_editor():
                self.calendar_day = event["date"]
                self.navigate("Calendar")

        calendar = button("Calendar", lambda: QTimer.singleShot(0, show), "calendar-alt")
        calendar.setToolTip("Show the event in the calendar")
        bl.addWidget(row(button("Edit event", lambda: QTimer.singleShot(0, edit), "pen"), calendar, None))
        side.addWidget(box)

    def complete_work(self, kind, record_id):
        """Put a work event or a work block on the timesheet as a session of its ticket (D-112),
        with Undo. A running timer gives up the overlapping time."""
        done = self.execute("work.complete", {"kind": kind, "id": record_id}, refresh=False)
        if not done:
            return None
        self.undo_action = lambda: self.execute("work.uncomplete", done)
        entry = self.store.read("entry", done["entry"])
        ticket = self.store.read("ticket", done["ticket_id"])
        zone = self.data["settings"]["timezone"]
        span = "%s–%s (%s)" % (
            local_clock(entry["start_at"], zone),
            local_clock(entry["end_at"], zone),
            D.short_time(entry["end_at"] - entry["start_at"]),
        )
        timer = done.get("timer")
        gave = bool(timer and timer["start_at"] and timer["start_at"] < entry["end_at"])
        self.toast.setText(
            "Added "
            + span
            + " to the timesheet for "
            + self.ticket_key(ticket)
            + (" · the timer gave up the overlap" if gave else "")
            + " · Ctrl+Z to undo"
        )
        QTimer.singleShot(0, self.refresh_page)
        return done

    def complete_ended_events(self, now_ms=None):
        """Complete event tickets whose event has ended; reminder checks call this."""
        try:
            done = self.store.command("event.complete_ended", {"now": now_ms})
        except Exception as exc:
            self.toast.setText("Event tickets could not complete themselves: " + str(exc))
            return []
        if done:
            self.data = self.store.snapshot()
            # Rebuild after the timer's tick finishes, never inside it.
            QTimer.singleShot(0, self.refresh)
        return done

    def open_calendar_item(self, item):
        if not self.leave_editor():
            return
        if item["kind"] == "event":
            record = self.store.read("event", item["id"])
            if record:
                self.quick_add("event", record)
        elif item["kind"] == "block":
            ticket = self.find_ticket(item["ticket_id"])
            record = self.store.read("block", item["id"])
            if ticket and record:
                self.schedule_ticket(ticket, record)
        elif item["kind"] == "deadline":
            self.page = "Projects"
            self.project_id = item["record"]["project_id"]
            self.project_view = "Details"
            self.selected = item["ticket_id"]
            self.refresh_page()

    def move_calendar_item(self, item, day, start, end):
        if item["kind"] not in ("event", "block") or not self.leave_editor():
            return
        kind = item["kind"]
        old = self.store.read(kind, item["id"])
        if not old:
            return
        if old.get("recurrence"):
            self.toast.setText("Repeating event: adjust the whole series in Event details.")
            self.quick_add("event", old)
            return
        patch = {"id": old["id"], "date": day, "start_time": start, "end_time": end}
        if kind == "event":
            patch["end_date"] = day
        previous = {key: old[key] for key in patch if key != "id"}
        if self.execute(kind + ".save", patch):
            self.undo_action = lambda: self.execute(kind + ".save", {"id": old["id"], **previous})
            self.toast.setText("Schedule updated · Ctrl+Z to undo")

    def calendar_selected(self, day):
        self.calendar_day = day
        self.refresh_page()
