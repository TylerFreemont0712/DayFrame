"""Meetings from Outlook (D-119): reading Outlook's answer, matching meetings to events, the
labels and codes the rules give, and booking meetings that ended. Meetings and codes are made
up, and Outlook itself is never started."""

import json
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton

from dayframe.core import domain as D
from dayframe.core import meeting_import as MI
from dayframe.core import planning as P
from dayframe.core import workcodes as WC
from dayframe.data.store import Store
from dayframe.integrations import outlook as OL

BASE = Path("build/test-data")
APP = QApplication.instance() or QApplication([])
ZONE = "Asia/Tokyo"
TOKYO = ZoneInfo(ZONE)
# A Sunday-first week: Sunday 6 December to Saturday 12 December 2026.
FIRST, LAST = "2026-12-06", "2027-01-07"


def settle():
    for _ in range(4):
        APP.processEvents()


def ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=TOKYO).timestamp() * 1000)


def utc(text):
    """Tokyo wall-clock text as Outlook's StartUTC/EndUTC strings."""
    moment = datetime.fromisoformat(text).replace(tzinfo=TOKYO).astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def item(subject, start="2026-12-09T10:00", end="2026-12-09T11:00", gid="g1", **extra):
    return {
        "gid": gid,
        "recurring": False,
        "start": utc(start),
        "end": utc(end),
        "all_day": False,
        "busy": 2,
        "meeting": 3,
        "response": 3,
        "subject": subject,
        "location": "",
        "categories": "",
        **extra,
    }


def meeting(title, day, start="10:00", end="11:00", key=None, **extra):
    return {
        "key": key or "key-" + title,
        "title": title,
        "date": day,
        "start": start,
        "end": end,
        "location": "",
        "type": "meeting",
        "categories": [],
        **extra,
    }


class OutlookAnswerTests(unittest.TestCase):
    def test_outlook_items_become_meetings_in_the_workspace_zone(self):
        found = OL.meetings(
            [
                item("Design review", gid="a", categories="ACME, Travel", location="  Room  4 "),
                item("Holiday", gid="b", all_day=True),
                item("Lunch", gid="c", busy=0),
                item("Dropped", gid="d", meeting=5),
                item("Declined", gid="e", response=4),
                item("Offsite", "2026-12-09T10:00", "2026-12-10T12:00", gid="f"),
                item("Late call", "2026-12-09T23:00", "2026-12-10T00:00", gid="g"),
                item("Standup", "2026-12-09T09:00", "2026-12-09T09:15", gid="h", recurring=True),
                item("Standup", "2026-12-10T09:00", "2026-12-10T09:15", gid="h", recurring=True),
                item("Focus time", "2026-12-10T13:00", "2026-12-10T15:00", gid="i", meeting=0),
                item("Broken", gid=""),
            ],
            ZONE,
        )
        self.assertEqual(
            [m["title"] for m in found], ["Design review", "Late call", "Standup", "Standup", "Focus time"]
        )
        review, late, monday, tuesday, focus = found
        self.assertEqual(
            (review["date"], review["start"], review["end"], review["type"]),
            ("2026-12-09", "10:00", "11:00", "meeting"),
        )
        self.assertEqual((review["categories"], review["location"]), (["ACME", "Travel"], "Room 4"))
        self.assertEqual((late["start"], late["end"]), ("23:00", "23:59"))
        self.assertNotEqual(monday["key"], tuesday["key"])
        self.assertEqual(focus["type"], "appointment")
        # The same item always gets the same key.
        self.assertEqual(OL.meetings([item("Design review", gid="a")], ZONE)[0]["key"], review["key"])

    def test_outlook_answers_are_read_or_reported(self):
        self.assertEqual(OL.parse(json.dumps({"items": {"gid": "x"}}).encode()), [{"gid": "x"}])
        self.assertEqual(OL.parse(b"Loading...\r\n" + json.dumps({"items": []}).encode()), [])
        with self.assertRaisesRegex(OL.OutlookError, "not installed"):
            OL.parse(json.dumps({"error": "Classic Outlook is not installed"}).encode())
        with self.assertRaisesRegex(OL.OutlookError, "could not read"):
            OL.parse(b"nothing useful")

    def test_imports_start_on_this_weeks_sunday(self):
        self.assertEqual(OL.window(ZONE, date(2026, 12, 10)), ("2026-12-06", "2027-01-07"))
        self.assertEqual(OL.window(ZONE, date(2026, 12, 6))[0], "2026-12-06")
        self.assertEqual(MI.book_from(date(2026, 12, 12)), "2026-12-06")


class MeetingImportTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": ZONE})

        def code(code_type, code, name, labels=(), variant=""):
            payload = {"code_type": code_type, "code": code, "name": name, "labels": list(labels)}
            return self.s.command("workcode.save", {**payload, "variant": variant})

        self.acme = code("project", "P100", "Made-up client", ["ACME"])
        self.other = code("project", "P200", "Made-up office")
        self.meetings = code("task", "T20", "Meetings", [D.MEETING_LABEL])
        self.misc = code("task", "T90", "Miscellaneous")

    def tearDown(self):
        self.s.close()

    def run_import(self, meetings, now="2026-12-09T12:00", first=FIRST):
        payload = {"meetings": meetings, "first": first, "last": LAST, "now": ms(now)}
        return self.s.command("event.import", payload)

    def event(self, title):
        return next(e for e in self.s.list("event") if e["title"] == title)

    def ticket(self, event):
        return self.s.read("ticket", event["ticket_id"])

    def test_new_meetings_become_meeting_tickets_with_their_labels(self):
        done = self.run_import(
            [
                meeting("[ACME] Review", "2026-12-10"),
                meeting("Budget talk", "2026-12-11", "14:00", "15:00", location="Room 2"),
                meeting("Last week", "2026-12-04"),
            ]
        )
        self.assertEqual(len(done["created"]), 2)
        review = self.event("[ACME] Review")
        ticket = self.ticket(review)
        self.assertEqual((ticket["project_id"], ticket["ticket_type"]), (D.CALENDAR_PROJECT, D.EVENT_TICKET))
        self.assertEqual(sorted(ticket["labels"]), ["ACME", D.MEETING_LABEL])
        codes = WC.ticket_codes(self.s.snapshot(), ticket)
        self.assertEqual((codes["pj"], codes["task"]), (self.acme["id"], self.meetings["id"]))
        self.assertEqual(self.event("Budget talk")["location"], "Room 2")
        self.assertEqual(self.ticket(self.event("Budget talk"))["labels"], [D.MEETING_LABEL])
        self.assertFalse(any(e["title"] == "Last week" for e in self.s.list("event")))
        # Reading the same meetings again changes nothing.
        again = self.run_import([meeting("[ACME] Review", "2026-12-10"), meeting("Budget talk", "2026-12-11", "14:00", "15:00", location="Room 2")])  # fmt: skip
        self.assertFalse(any(again.values()))

    def test_outlook_changes_follow_unless_the_owner_changed_the_field(self):
        self.run_import([meeting("Review", "2026-12-10", key="r")])
        event = self.event("Review")
        self.s.command("event.save", {"id": event["id"], "title": "My review"})
        done = self.run_import([meeting("Review v2", "2026-12-10", "14:00", "15:00", key="r")])
        self.assertEqual(done["updated"], [event["id"]])
        event = self.s.read("event", event["id"])
        self.assertEqual(
            (event["title"], event["start_time"], event["end_time"]), ("My review", "14:00", "15:00")
        )
        self.assertEqual(self.ticket(event)["title"], "My review")
        self.assertEqual(MI.link_of(event)["title"], "Review v2")
        self.assertFalse(
            any(self.run_import([meeting("Review v2", "2026-12-10", "14:00", "15:00", key="r")]).values())
        )

    def test_events_entered_by_hand_are_matched_not_doubled(self):
        same = self.s.command("event.capture", {"event": self.hand("Review", "2026-12-10", "10:00", "11:00")})
        near = self.s.command(
            "event.capture", {"event": self.hand("Planning", "2026-12-10", "12:00", "13:00")}
        )
        apart = self.s.command("event.capture", {"event": self.hand("Lunch", "2026-12-10", "13:00", "14:00")})
        done = self.run_import(
            [
                meeting("【ACME】Review", "2026-12-10", "10:00", "11:00"),
                meeting("Planning sync", "2026-12-10", "12:30", "13:30"),
                meeting("Vendor call", "2026-12-10", "13:30", "14:00"),
            ]
        )
        self.assertEqual(sorted(done["linked"]), sorted([same["id"], near["id"]]))
        self.assertEqual(len(done["created"]), 1)
        same = self.s.read("event", same["id"])
        self.assertEqual(same["title"], "Review")
        self.assertIn("ACME", self.ticket(same)["labels"])
        self.assertIsNone(MI.link_of(self.s.read("event", apart["id"])))
        self.assertEqual(len(self.s.list("event")), 4)

    def hand(self, title, day, start, end):
        return {"title": title, "date": day, "start_time": start, "end_time": end, "event_type": "meeting"}

    def test_cancelled_meetings_leave_and_come_back(self):
        soon = meeting("Soon", "2026-12-10", key="s")
        past = meeting("Past", "2026-12-08", key="p")
        mine = meeting("Mine", "2026-12-11", key="m")
        self.run_import([soon, past, mine])
        removed_by_me = self.event("Mine")
        self.s.command("trash.delete", {"kind": "event", "id": removed_by_me["id"]})
        done = self.run_import([])
        self.assertEqual(done["removed"], [self.event("Soon")["id"]])
        gone = self.event("Soon")
        self.assertTrue(gone["deleted_at"])
        self.assertTrue(self.ticket(gone)["deleted_at"])
        self.assertFalse(self.event("Past")["deleted_at"])
        # Soon comes back with its meeting; the one the owner deleted stays in the Trash.
        done = self.run_import([soon, mine])
        self.assertEqual(done["restored"], [gone["id"]])
        self.assertFalse(self.event("Soon")["deleted_at"])
        self.assertFalse(self.ticket(self.event("Soon"))["deleted_at"])
        self.assertTrue(self.s.read("event", removed_by_me["id"])["deleted_at"])
        self.assertEqual(len(self.s.list("event")), 3)

    def test_a_meeting_series_takes_the_codes_given_before(self):
        earlier = self.s.command(
            "event.capture",
            {
                "event": self.hand("第4回 Studio sync", "2026-11-25", "10:00", "11:00"),
                "fields": {"pj_code": self.other["id"]},
            },
        )
        self.run_import([meeting("第5回 Studio sync", "2026-12-10")])
        ticket = self.ticket(self.event("第5回 Studio sync"))
        self.assertNotEqual(ticket["id"], earlier["ticket_id"])
        self.assertEqual(ticket["pj_code"], self.other["id"])
        codes = WC.ticket_codes(self.s.snapshot(), ticket)
        self.assertEqual((codes["task"], codes["task_from"]), (self.meetings["id"], "label"))

    def test_categories_and_short_names_in_titles(self):
        snapshot = {"workcode": [{"labels": ["ACME", "QA", "教育", "Travel"], "archived": 0}]}
        self.assertEqual(MI.title_labels(snapshot, "acme-kickoff"), ["ACME"])
        self.assertEqual(MI.title_labels(snapshot, "Acmeville tour"), [])
        self.assertEqual(MI.title_labels(snapshot, "QA review 教育"), ["教育"])
        self.assertEqual(MI.title_labels(snapshot, "Sync", ["qa", "Travel"]), ["QA", "Travel"])

    def test_ended_meetings_are_booked_when_the_rules_decide_their_codes(self):
        self.run_import(
            [
                meeting("[ACME] Review", "2026-12-08", "10:00", "11:00"),
                meeting("Budget talk", "2026-12-08", "13:00", "14:00"),
                meeting("[ACME] Later", "2026-12-10"),
                meeting("[ACME] Retro", "2026-12-03"),
            ],
            first="2026-11-29",
        )
        result = self.s.command("event.book_imported", {"now": ms("2026-12-09T12:00")})
        self.assertEqual(result["skipped"], [])
        (done,) = result["done"]
        review = self.event("[ACME] Review")
        self.assertEqual(done["id"], review["id"])
        (entry,) = self.s.snapshot()["entry"]
        self.assertEqual(
            (entry["start_at"], entry["end_at"]), (ms("2026-12-08T10:00"), ms("2026-12-08T11:00"))
        )
        self.assertEqual(WC.resolve(self.s.snapshot(), entry), (self.acme["id"], self.meetings["id"]))
        self.assertEqual(self.ticket(review)["status"], "done")
        # Budget talk has no PJCD rule, so it waits; last week's Retro is left alone.
        waiting = [e["title"] for e in P.bookable_events(self.s.snapshot(), datetime(2026, 12, 9, 12))]
        self.assertEqual(waiting, ["[ACME] Retro", "Budget talk"])
        self.assertEqual(self.s.command("event.book_imported", {"now": ms("2026-12-09T12:00")})["done"], [])
        # Undo takes the time off and holds the meeting, so the next check leaves it.
        self.s.command("event.unbook_imported", {"done": result["done"]})
        self.assertEqual(self.s.snapshot()["entry"], [])
        self.assertTrue(MI.link_of(self.event("[ACME] Review"))["hold"])
        self.assertEqual(self.s.command("event.book_imported", {"now": ms("2026-12-09T12:00")})["done"], [])
        # A later import keeps the hold.
        self.run_import([meeting("[ACME] Review", "2026-12-08", "10:00", "11:00")])
        self.assertTrue(MI.link_of(self.event("[ACME] Review"))["hold"])

    def test_booked_meetings_stay_as_booked(self):
        self.run_import([meeting("[ACME] Review", "2026-12-08", "10:00", "11:00", key="r")])
        self.s.command("event.book_imported", {"now": ms("2026-12-09T12:00")})
        done = self.run_import([meeting("[ACME] Review", "2026-12-08", "15:00", "16:00", key="r")])
        self.assertFalse(any(done.values()))
        self.assertEqual(self.event("[ACME] Review")["start_time"], "10:00")


class MeetingWindowTests(unittest.TestCase):
    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": ZONE})
        self.s.command("workcode.save", {"code_type": "project", "code": "P100", "name": "Made-up", "labels": ["ACME"]})  # fmt: skip
        self.s.command("workcode.save", {"code_type": "task", "code": "T20", "name": "Meetings", "labels": [D.MEETING_LABEL]})  # fmt: skip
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

    def test_meetings_are_imported_and_booked_from_the_window(self):
        today = datetime.now(TOKYO).date()
        read = [
            # Sunday's first half hour has ended by any time this test runs in the week.
            meeting("[ACME] Kickoff", P.sunday(today).isoformat(), "00:00", "00:30", key="k"),
            meeting("Later", (today + timedelta(days=7)).isoformat(), key="l"),
        ]
        self.s.settings({"outlookImport": True})
        self.w.data = self.s.snapshot()
        with (
            patch.object(OL, "available", return_value=True),
            patch.object(OL, "read", return_value=read),
            patch.object(self.w, "run_async", side_effect=lambda fn, done, guard=True: done(fn())),
        ):
            self.w.navigate("Calendar")
            settle()
            self.assertIsNotNone(self.w.findChild(QPushButton, "importOutlook"))
            self.w.import_meetings()
            settle()
        events = {e["title"]: e for e in self.s.list("event")}
        self.assertEqual(set(events), {"[ACME] Kickoff", "Later"})
        self.assertEqual(MI.link_of(events["[ACME] Kickoff"])["key"], "k")
        self.assertIn("Last read", self.w.outlook_state)
        (entry,) = self.s.snapshot()["entry"]
        self.assertEqual(entry["ticket_id"], events["[ACME] Kickoff"]["ticket_id"])
        self.assertIn("to the timesheet", self.w.toast.text())
        self.w.undo()
        self.assertEqual(self.s.snapshot()["entry"], [])
        self.assertEqual(self.w.book_imported_meetings(), [])

    def test_a_failed_read_is_reported_and_changes_nothing(self):
        self.s.settings({"outlookImport": True})
        self.w.data = self.s.snapshot()
        with (
            patch.object(OL, "available", return_value=True),
            patch.object(
                OL, "read", side_effect=OL.OutlookError("Outlook did not answer within 150 seconds.")
            ),
            patch.object(self.w, "run_async", side_effect=lambda fn, done, guard=True: done(fn())),
        ):
            self.w.import_meetings()
        self.assertEqual(self.w.toast.text(), "Outlook did not answer within 150 seconds.")
        self.assertIn("did not answer", self.w.outlook_state)
        self.assertFalse(self.w.outlook_reading)
        self.assertEqual(self.s.list("event"), [])

    def test_settings_switch_the_import_on(self):
        with patch.object(OL, "available", return_value=True):
            self.w.navigate("Settings")
            settle()
            fields = self.w.settings_panel.fields
            self.assertIsInstance(fields["outlookImport"], QCheckBox)
            self.assertTrue(fields["outlookAutoBook"].isChecked())
            fields["outlookImport"].setChecked(True)
            with patch.object(type(self.w), "import_meetings") as started:
                self.w.settings_panel.apply_outlook()
                settle()
        self.assertTrue(self.s.settings()["outlookImport"])
        started.assert_called_once()
        # The meetings the rules leave open go to the local AI as a drafted request.
        with patch.object(type(self.w), "check_assistant", create=True):
            self.w.ask_about_meetings()
            settle()
        self.assertEqual(self.w.page, "Assistant")
        self.assertIn("Book this week's meetings", self.w.assistant_draft)


if __name__ == "__main__":
    unittest.main()
