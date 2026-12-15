"""Putting meetings and work on the timesheet (D-112) and keeping projects out of the work lists:
several items booked in one step, codes chosen per label or guessed from earlier sessions, the
review dialog, and projects hidden from "All projects" on one device. Codes are made up."""

import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from dayframe.core import domain as D
from dayframe.core import planning as P
from dayframe.core import preferences as PREFS
from dayframe.core import workcodes as WC
from dayframe.data.store import Store

BASE = Path("build/test-data")
APP = QApplication.instance() or QApplication([])
ZONE = "Asia/Tokyo"


def settle():
    for _ in range(4):
        APP.processEvents()


def ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(ZONE)).timestamp() * 1000)


def meeting(title, day, start="10:00", end="11:00", **extra):
    return {
        "title": title,
        "date": day,
        "start_time": start,
        "end_time": end,
        "event_type": "meeting",
        **extra,
    }


class BookingStoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": ZONE})
        self.pj = self.s.command(
            "workcode.save", {"code_type": "project", "code": "P100", "name": "Made-up A"}
        )
        self.other = self.s.command(
            "workcode.save", {"code_type": "project", "code": "P200", "name": "Made-up B"}
        )
        self.task = self.s.command("workcode.save", {"code_type": "task", "code": "T2", "name": "Meetings"})
        self.spare = self.s.command(
            "workcode.save", {"code_type": "task", "code": "T9", "name": "Other", "labels": ["Meeting"]}
        )

    def tearDown(self):
        self.s.close()

    def test_a_label_books_one_code_of_each_kind_with_undo(self):
        changed = self.s.command(
            "workcode.label", {"label": "meeting", "code_type": WC.TASK, "code_id": self.task["id"]}
        )
        self.assertEqual(self.s.read("workcode", self.task["id"])["labels"], ["meeting"])
        # The label leaves the other task code: one code per kind follows a label.
        self.assertEqual(self.s.read("workcode", self.spare["id"])["labels"], [])
        self.assertEqual(
            sorted(changed, key=lambda c: c["id"] == self.spare["id"]),
            [{"id": self.task["id"], "labels": []}, {"id": self.spare["id"], "labels": ["Meeting"]}],
        )
        with self.assertRaisesRegex(ValueError, "not in the library"):
            self.s.command("workcode.label", {"label": "meeting", "code_type": WC.TASK, "code_id": "nope"})
        # Undo puts each code's labels back.
        for code in changed:
            self.s.command("workcode.save", code)
        self.assertEqual(self.s.read("workcode", self.spare["id"])["labels"], ["Meeting"])
        self.assertEqual(self.s.read("workcode", self.task["id"])["labels"], [])

    def test_several_items_are_booked_together_and_the_rest_reported(self):
        first = self.s.command("event.capture", {"event": meeting("Standup", "2030-03-04")})
        second = self.s.command("event.capture", {"event": meeting("Review", "2030-03-05", "14:00", "14:30")})
        later = self.s.command("event.capture", {"event": meeting("Planning", "2030-03-09")})
        now = ms("2030-03-06T12:00")
        snapshot = self.s.snapshot()
        self.assertEqual(
            [e["title"] for e in P.bookable_events(snapshot, datetime(2030, 3, 6, 12))], ["Standup", "Review"]
        )
        result = self.s.command(
            "work.complete_many",
            {
                "now": now,
                "items": [
                    {"kind": "event", "id": first["id"], "codes": {"pj_code": self.pj["id"]}},
                    {"kind": "event", "id": second["id"], "codes": {}},
                    {"kind": "event", "id": later["id"], "codes": {}},
                ],
            },
        )
        self.assertEqual(len(result["done"]), 2)
        (skipped,) = result["skipped"]
        self.assertEqual(skipped["id"], later["id"])
        self.assertIn("not started", skipped["reason"])
        # The chosen code became the ticket's own.
        self.assertEqual(self.s.read("ticket", first["ticket_id"])["pj_code"], self.pj["id"])
        snapshot = self.s.snapshot()
        states = P.work_states(snapshot)
        self.assertEqual((states[first["ticket_id"]], states[second["ticket_id"]]), ("booked", "booked"))
        self.assertNotIn(later["ticket_id"], states)
        self.assertEqual(P.bookable_events(snapshot, datetime(2030, 3, 6, 12)), [])

        self.s.command("work.uncomplete_many", {"done": result["done"]})
        self.assertEqual(self.s.snapshot()["entry"], [])
        self.assertEqual(self.s.read("ticket", first["ticket_id"])["status"], "inbox")

    def test_an_ended_event_completes_without_time_until_it_is_booked(self):
        event = self.s.command("event.capture", {"event": meeting("Standup", "2030-03-04")})
        self.s.command("event.complete_ended", {"now": ms("2030-03-04T12:00")})
        snapshot = self.s.snapshot()
        self.assertEqual(P.work_states(snapshot)[event["ticket_id"]], "ended")
        self.assertEqual(
            [e["id"] for e in P.bookable_events(snapshot, datetime(2030, 3, 4, 12))], [event["id"]]
        )
        # Personal events, recurring ones and all-day ones are never offered.
        self.s.command("event.save", {**meeting("Dentist", "2030-03-04"), "event_type": "personal"})
        self.s.command("event.save", {**meeting("Birthday", "2030-03-04"), "recurrence": "yearly"})
        self.s.command("event.save", {**meeting("Offsite", "2030-03-04"), "start_time": "", "end_time": ""})
        offered = P.bookable_events(self.s.snapshot(), datetime(2030, 3, 4, 12))
        self.assertEqual([e["title"] for e in offered], ["Standup"])

    def test_codes_are_guessed_from_a_series_and_a_plain_event_gets_a_draft_ticket(self):
        first = self.s.command("event.capture", {"event": meeting("Design sync", "2030-03-04")})
        self.s.command(
            "work.complete",
            {
                "kind": "event",
                "id": first["id"],
                "now": ms("2030-03-04T12:00"),
                "codes": {"pj_code": self.other["id"], "task_code": self.task["id"]},
            },
        )
        # The next meeting of the series has no codes of its own, so the series votes.
        second = self.s.command("event.capture", {"event": meeting("Design sync", "2030-03-11")})
        snapshot = self.s.snapshot()
        ticket = next(t for t in snapshot["ticket"] if t["id"] == second["ticket_id"])
        codes = WC.booking_codes(snapshot, ticket)
        self.assertEqual(codes["guess"]["pj"], self.other["id"])
        self.assertIn("Design sync", codes["guess"]["pj_why"])
        self.assertEqual(codes["missing"], ["pj"])  # The Meeting label sets 業務CD T9.

        plain = self.s.command("event.save", meeting("Vendor call", "2030-03-04"))
        draft = WC.work_ticket(snapshot | {"event": snapshot["event"] + [plain]}, "event", plain)
        self.assertEqual(
            (draft["id"], draft["project_id"], draft["labels"], draft["title"]),
            ("", D.CALENDAR_PROJECT, [D.MEETING_LABEL], "Vendor call"),
        )


class BookingWindowTests(unittest.TestCase):
    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": ZONE})
        self.pj = self.s.command(
            "workcode.save", {"code_type": "project", "code": "P100", "name": "Made-up A"}
        )
        self.task = self.s.command(
            "workcode.save", {"code_type": "task", "code": "T2", "name": "Meetings", "labels": ["Meeting"]}
        )
        self.one = self.s.command("event.capture", {"event": meeting("Standup", "2020-01-06")})
        self.two = self.s.command(
            "event.capture", {"event": meeting("Retro", "2020-01-07", "15:00", "16:00")}
        )
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.resize(1280, 800)
        self.w.show()
        settle()

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        APP.processEvents()
        APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def test_book_past_events_reviews_codes_and_undoes(self):
        from dayframe.ui.book_dialog import BookWorkDialog

        seen = {}

        def review(dialog):
            seen["rows"] = [line[0]["title"] for line in dialog.lines]
            seen["note"] = dialog.note.text()
            seen["book"] = dialog.book.text()
            # Leave Retro out and give Standup its PJCD.
            standup, retro = dialog.lines
            retro[1].setChecked(False)
            standup[2][0].set_value(self.pj["id"])
            seen["after"] = dialog.book.text()
            return BookWorkDialog.Accepted

        with patch.object(BookWorkDialog, "exec", review):
            done = self.w.book_past_events()
        settle()
        self.assertEqual(seen["rows"], ["Standup", "Retro"])
        self.assertIn("2 codes still not set", seen["note"])
        self.assertEqual((seen["book"], seen["after"]), ("Book 2", "Book 1"))
        self.assertEqual(len(done), 1)
        (entry,) = self.s.snapshot()["entry"]
        self.assertEqual(entry["ticket_id"], self.one["ticket_id"])
        self.assertEqual(WC.resolve(self.s.snapshot(), entry), (self.pj["id"], self.task["id"]))
        self.assertIn("to the timesheet", self.w.toast.text())
        self.w.undo()
        self.assertEqual(self.s.snapshot()["entry"], [])

    def test_hidden_projects_leave_the_all_projects_lists(self):
        from dayframe.ui.project_filter import ProjectFilterButton

        with self.assertRaisesRegex(ValueError, "hidden projects"):
            PREFS.validate({"hiddenProjects": "everything"})
        tools = self.s.command("project.save", {"name": "Tools", "project_key": "TLS"})
        work = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        mine = self.s.command("ticket.save", {"project_id": tools["id"], "title": "Polish my app"})
        job = self.s.command("ticket.save", {"project_id": work["id"], "title": "Client report"})
        self.w.data = self.s.snapshot()
        button = ProjectFilterButton(self.w)
        self.assertEqual(button.text(), "Projects: all")
        button.actions_[tools["id"]].setChecked(False)
        self.assertEqual(button.chosen(), [tools["id"]])
        button.apply()
        settle()
        self.assertEqual(self.s.settings()["hiddenProjects"], [tools["id"]])
        self.assertEqual(self.w.hidden_projects(), {tools["id"]})
        shown = {t["id"] for t in self.w.shown_tickets(self.w.data["ticket"])}
        self.assertIn(job["id"], shown)
        self.assertNotIn(mine["id"], shown)
        # A ticket that must stay (the timer's) is kept.
        kept = {t["id"] for t in self.w.shown_tickets(self.w.data["ticket"], keep=mine["id"])}
        self.assertIn(mine["id"], kept)
        self.assertEqual(ProjectFilterButton(self.w).text(), "Projects: 1 hidden")
        # The All tickets board and the calendar leave the project out too; opening the project
        # by name still shows its tickets.
        self.w.project_id = None
        mine_and_job = {mine["id"], job["id"]}
        self.assertEqual({t["id"] for t in self.w.filtered_tickets()} & mine_and_job, {job["id"]})
        self.assertEqual({t["id"] for t in self.w.shown_data()["ticket"]} & mine_and_job, {job["id"]})
        self.w.project_id = tools["id"]
        self.assertIn(mine["id"], {t["id"] for t in self.w.filtered_tickets()})
        self.w.project_id = None
        # Unknown ids are dropped; showing every project clears the list.
        self.w.set_hidden_projects([tools["id"], "gone"])
        self.assertEqual(self.s.settings()["hiddenProjects"], [tools["id"]])
        self.w.set_hidden_projects([])
        self.assertEqual(self.s.settings()["hiddenProjects"], [])


if __name__ == "__main__":
    unittest.main()
