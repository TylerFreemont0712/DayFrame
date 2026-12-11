"""Calendar page: week timeline, mini month, upcoming list and drag edits."""

from __future__ import annotations
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QSplitter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from ...core import domain as D, planning as P, workcodes as WC
from ..code_dialogs import confirm
from ..project_filter import ProjectFilterButton
from ..views.calendar import MiniMonth, UpcomingPanel, WeekCalendar
from ..widgets import background_window, button, label, panel, row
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
        if self.outlook_on():
            outlook = button("Import from Outlook", lambda: self.import_meetings(), "sync-alt")
            outlook.setObjectName("importOutlook")
            outlook.setToolTip("Read classic Outlook's calendar now; it is also read every 15 minutes")
            self.page_header.layout().addWidget(outlook)
        past = len(self.bookable_events())
        if past:
            book = button(
                "Book past events (%d)" % past, lambda: QTimer.singleShot(0, self.book_past_events), "check"
            )
            book.setObjectName("bookPastEvents")
            book.setToolTip(
                "Put the %s that ended without time on the timesheet there, with their codes"
                % plural(past, "meeting or work event")
            )
            self.page_header.layout().addWidget(book)
        # Deadlines and work blocks of unticked projects stay off the calendar.
        self.page_header.layout().addWidget(ProjectFilterButton(self))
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
        self.work_layout.addWidget(background_window(split, 6), 1)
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
        with Undo. A running timer gives up the overlapping time. Codes its ticket's rules
        leave unset are asked for first, starting on a best guess."""
        done = self.complete_items([(kind, record_id)])
        return done[0] if done else None

    def bookable_events(self):
        """Ended work events with no time on the timesheet yet (Book past events)."""
        now = datetime.now(ZoneInfo(self.data["settings"]["timezone"])).replace(tzinfo=None)
        return P.bookable_events(self.data, now)

    def book_past_events(self):
        """Offer every ended meeting and work event without time on the timesheet, to book them
        together after checking their codes."""
        if not self.leave_editor():
            return []
        events = self.bookable_events()
        if not events:
            self.toast.setText("Every ended meeting and work event is on the timesheet")
            return []
        return self.complete_items([("event", e["id"]) for e in events], review=True)

    def work_row(self, kind, record):
        """One row of the booking dialog: what it is, when, its ticket (or the ticket it will
        become) and the codes its time would book."""
        ticket = WC.work_ticket(self.data, kind, record) or {"id": "", "project_id": "", "labels": []}
        if kind == "event":
            when = self.event_when(record)
            title = record["title"]
            if record["event_type"] != "meeting":
                title += " · " + P.TYPE_NAMES.get(record["event_type"], "Event")
        else:
            when = date.fromisoformat(record["date"]).strftime("%a ") + record["date"]
            when += " · " + record["start_time"] + "–" + record["end_time"]
            title = ticket.get("title", "Work block") + " · work block"
        return {"key": (kind, record["id"]), "title": title, "when": when, "ticket": ticket} | (
            WC.booking_codes(self.data, ticket)
        )

    def complete_items(self, items, review=False):
        """Complete events and work blocks ([(kind, id)]) onto the timesheet in one step with
        Undo (D-112). The booking dialog opens to review several items, or when one leaves a
        code unset that the library could fill; work that has not started yet is booked ahead
        only after asking. Returns the work.uncomplete records."""
        if not self.leave_editor():
            return []
        zone = ZoneInfo(self.data["settings"]["timezone"])
        now = datetime.now(zone).replace(tzinfo=None)
        rows, ahead = [], set()
        for kind, record_id in items:
            record = self.store.read(kind, record_id)
            if not record or record.get("archived") or record.get("deleted_at"):
                continue
            if record.get("start_time"):
                start = datetime.combine(
                    date.fromisoformat(record["date"]),
                    datetime.strptime(record["start_time"], "%H:%M").time(),
                )
                if start > now:
                    ahead.add((kind, record_id))
            rows.append(self.work_row(kind, record))
        if not rows:
            self.toast.setText("Nothing to put on the timesheet")
            return []
        if ahead:
            names = [r["title"] for r in rows if r["key"] in ahead]
            if not confirm(
                self,
                "Book planned time",
                (names[0] if len(names) == 1 else plural(len(names), "item")) + " has not started yet.",
                warning="Book the whole planned time now, as if it went to plan? The timer is left "
                "alone. Ctrl+Z undoes it.",
                action="Book it anyway",
            ):
                rows = [r for r in rows if r["key"] not in ahead]
                if not rows:
                    return []
        chosen = [(r["key"], {}) for r in rows]
        if review or len(rows) > 1 or any(r["missing"] for r in rows):
            from ..book_dialog import BookWorkDialog

            dialog = BookWorkDialog(self, rows)
            if dialog.exec() != BookWorkDialog.Accepted:
                return []
            chosen = dialog.chosen()
            if not chosen:
                return []
        payload = {
            "items": [
                {"kind": key[0], "id": key[1], "codes": codes, "ahead": key in ahead} for key, codes in chosen
            ]
        }
        result = self.execute("work.complete_many", payload, refresh=False)
        if not result:
            return []
        done = result["done"]
        if done:
            self.undo_action = lambda: self.execute("work.uncomplete_many", {"done": done})
        self.toast.setText(self.booked_text(done, result["skipped"]))
        QTimer.singleShot(0, self.refresh_page)
        return done

    def booked_text(self, done, skipped):
        zone = self.data["settings"]["timezone"]
        parts = []
        if len(done) == 1:
            entry = self.store.read("entry", done[0]["entry"])
            ticket = self.store.read("ticket", done[0]["ticket_id"])
            timer = done[0].get("timer")
            gave = bool(timer and timer["start_at"] and timer["start_at"] < entry["end_at"])
            parts.append(
                "Added %s–%s (%s) to the timesheet for %s"
                % (
                    local_clock(entry["start_at"], zone),
                    local_clock(entry["end_at"], zone),
                    D.short_time(entry["end_at"] - entry["start_at"]),
                    self.ticket_key(ticket),
                )
                + (" · the timer gave up the overlap" if gave else "")
            )
        elif done:
            total = sum(
                (lambda e: e["end_at"] - e["start_at"] if e else 0)(self.store.read("entry", d["entry"]))
                for d in done
            )
            parts.append("Added %s (%s) to the timesheet" % (plural(len(done), "item"), D.short_time(total)))
        if skipped:
            parts.append(
                "skipped %d: %s" % (len(skipped), "; ".join(dict.fromkeys(s["reason"] for s in skipped)))
            )
        if done:
            parts.append("Ctrl+Z to undo")
        return " · ".join(parts) or "Nothing was put on the timesheet"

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
