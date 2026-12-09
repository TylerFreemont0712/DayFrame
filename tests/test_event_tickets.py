"""Work events as tickets (D-110): capture, completion, titles, Trash, conversion, sync and views."""

import sqlite3
import unittest
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QFrame, QPushButton

from dayframe.core import domain as D
from dayframe.core import planning as P
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")
APP = QApplication.instance() or QApplication([])
ZONE = "Asia/Tokyo"


def settle():
    for _ in range(4):
        APP.processEvents()


def ms(text):
    """Milliseconds for a wall-clock time such as 2030-03-04T11:00 in the test zone."""
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(ZONE)).timestamp() * 1000)


def meeting(title="Weekly sync", day="2030-03-04", **extra):
    return {
        "title": title,
        "date": day,
        "start_time": "10:00",
        "end_time": "11:00",
        "event_type": "meeting",
        **extra,
    }


class RuleTests(unittest.TestCase):
    def test_event_ends_and_parked_tickets(self):
        self.assertEqual(P.event_end(meeting()), datetime(2030, 3, 4, 11, 0))
        all_day = {"date": "2030-03-04", "end_date": "2030-03-06", "start_time": "", "end_time": ""}
        self.assertEqual(P.event_end(all_day), datetime(2030, 3, 7))
        self.assertIsNone(P.event_end({**all_day, "recurrence": "yearly"}))
        event = {"ticket_type": "event", "status": "inbox"}
        self.assertTrue(D.parked_event(event))
        self.assertTrue(D.parked_event({**event, "status": "done"}))
        self.assertFalse(D.parked_event({**event, "status": "ready"}))
        self.assertFalse(D.parked_event({"ticket_type": "task", "status": "inbox"}))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": ZONE})

    def tearDown(self):
        self.s.close()

    def test_work_events_are_tickets_in_the_calendar_project(self):
        event = self.s.command("event.capture", {"event": meeting()})
        ticket = self.s.read("ticket", event["ticket_id"])
        self.assertEqual(
            (
                ticket["project_id"],
                ticket["ticket_type"],
                ticket["status"],
                ticket["labels"],
                ticket["title"],
            ),
            (D.CALENDAR_PROJECT, "event", "inbox", ["Meeting"], "Weekly sync"),
        )
        self.assertEqual(self.s.read("project", D.CALENDAR_PROJECT)["name"], "Calendar")
        # The Calendar project is made once; a chosen project and calendar-only events work too.
        other = self.s.command("project.save", {"name": "Client"})
        chosen = self.s.command(
            "event.capture",
            {"event": meeting("Kickoff", event_type="appointment"), "project_id": other["id"]},
        )
        self.assertEqual(self.s.read("ticket", chosen["ticket_id"])["project_id"], other["id"])
        self.assertEqual(self.s.read("ticket", chosen["ticket_id"])["labels"], [])
        plain = self.s.command("event.capture", {"event": meeting("Lunch"), "ticket": False})
        self.assertEqual(plain["ticket_id"], "")
        birthday = self.s.command(
            "event.capture",
            {
                "event": {
                    "title": "Aki",
                    "date": "2030-05-01",
                    "event_type": "birthday",
                    "start_time": "",
                    "end_time": "",
                }
            },
        )
        self.assertEqual(birthday["ticket_id"], "")
        self.assertEqual(sum(p["id"] == D.CALENDAR_PROJECT for p in self.s.list("project")), 1)
        # A meeting label already spelled another way is reused.
        self.s.command("ticket.save", {"id": event["ticket_id"], "labels": ["meeting"]})
        third = self.s.command("event.capture", {"event": meeting("Review")})
        self.assertEqual(self.s.read("ticket", third["ticket_id"])["labels"], ["meeting"])
        # An archived Calendar project is not used again.
        self.s.command("project.save", {"id": D.CALENDAR_PROJECT, "archived": 1})
        with self.assertRaisesRegex(ValueError, "Calendar project is archived"):
            self.s.command("event.capture", {"event": meeting("Late")})

    def test_tickets_complete_once_when_their_event_ends(self):
        event = self.s.command("event.capture", {"event": meeting()})
        ticket_id = event["ticket_id"]
        self.assertEqual(self.s.command("event.complete_ended", {"now": ms("2030-03-04T10:59")}), [])
        self.assertEqual(self.s.command("event.complete_ended", {"now": ms("2030-03-04T12:30")}), [ticket_id])
        ticket = self.s.read("ticket", ticket_id)
        self.assertEqual((ticket["status"], ticket["completed_at"]), ("done", ms("2030-03-04T11:00")))
        # Opened again by hand, it stays open.
        self.s.command("ticket.save", {"id": ticket_id, "status": "ready"})
        self.assertEqual(self.s.command("event.complete_ended", {"now": ms("2030-03-05T09:00")}), [])
        self.assertEqual(self.s.read("ticket", ticket_id)["status"], "ready")
        # Moved to a later day after it completed itself, it opens again and completes after.
        self.s.command("ticket.save", {"id": ticket_id, "status": "done"})
        self.s.command("event.save", {"id": event["id"], "date": "2099-01-05"})
        self.assertEqual(self.s.read("ticket", ticket_id)["status"], "inbox")
        self.assertEqual(self.s.command("event.complete_ended", {"now": ms("2099-01-05T11:00")}), [ticket_id])
        # Yearly and archived events never complete their tickets.
        yearly = self.s.command("event.capture", {"event": meeting("Anniversary", recurrence="yearly")})
        archived = self.s.command("event.capture", {"event": meeting("Old")})
        self.s.command("event.save", {"id": archived["id"], "archived": 1})
        self.s.command("event.complete_ended", {"now": ms("2031-01-01T00:00")})
        for record in (yearly, archived):
            self.assertEqual(self.s.read("ticket", record["ticket_id"])["status"], "inbox")

    def test_ticket_and_event_share_a_title(self):
        event = self.s.command("event.capture", {"event": meeting()})
        self.s.command("event.save", {"id": event["id"], "title": "Planning"})
        self.assertEqual(self.s.read("ticket", event["ticket_id"])["title"], "Planning")
        self.s.command("ticket.save", {"id": event["ticket_id"], "title": "Quarterly planning"})
        self.assertEqual(self.s.read("event", event["id"])["title"], "Quarterly planning")

    def test_ticket_and_event_go_to_the_trash_and_come_back_together(self):
        event = self.s.command("event.capture", {"event": meeting()})
        ticket_id = event["ticket_id"]
        gone = self.s.command("trash.delete", {"kind": "event", "id": event["id"]})
        self.assertEqual(gone["tickets"], [ticket_id])
        self.assertEqual(self.s.read("ticket", ticket_id)["deleted_at"], gone["deleted_at"])
        self.assertEqual([i["kind"] for i in self.s.trash()], ["ticket"], "listed once, as its ticket")
        self.s.command("trash.restore", {"kind": "event", "id": event["id"]})
        self.assertFalse(self.s.read("ticket", ticket_id)["deleted_at"])
        self.assertFalse(self.s.read("event", event["id"])["deleted_at"])
        gone = self.s.command("trash.delete", {"kind": "ticket", "id": ticket_id})
        self.assertEqual(gone["events"], [event["id"]])
        self.s.command("trash.restore", {"kind": "ticket", "id": ticket_id})
        self.assertFalse(self.s.read("event", event["id"])["deleted_at"])
        self.s.command("trash.delete", {"kind": "ticket", "id": ticket_id})
        self.s.command("trash.purge", {"kind": "ticket", "id": ticket_id})
        self.assertIsNone(self.s.read("event", event["id"]))
        # Purging from the event's side takes the ticket too.
        other = self.s.command("event.capture", {"event": meeting("Retro")})
        self.s.command("trash.delete", {"kind": "event", "id": other["id"]})
        self.s.command("trash.purge", {"kind": "event", "id": other["id"]})
        self.assertIsNone(self.s.read("ticket", other["ticket_id"]))

    def test_existing_work_events_become_tickets_once_with_undo(self):
        past = self.s.command("event.save", meeting("Old sync", "2020-01-06"))
        future = self.s.command("event.save", meeting("Next call", "2099-02-01", event_type="work"))
        trip = self.s.command(
            "event.save",
            {"title": "Osaka", "date": "2099-03-01", "event_type": "trip", "start_time": "", "end_time": ""},
        )
        made = self.s.command("event.make_tickets", {})
        self.assertEqual({m["event"] for m in made}, {past["id"], future["id"]})
        old = self.s.read("ticket", self.s.read("event", past["id"])["ticket_id"])
        self.assertEqual((old["status"], old["completed_at"]), ("done", ms("2020-01-06T11:00")))
        self.assertEqual(self.s.read("event", past["id"])["details"][D.EVENT_ENDED], "2020-01-06T11:00")
        self.assertEqual(
            self.s.read("ticket", self.s.read("event", future["id"])["ticket_id"])["status"], "inbox"
        )
        self.assertEqual(self.s.read("event", trip["id"])["ticket_id"], "")
        self.assertEqual(self.s.command("event.make_tickets", {}), [], "made once")
        self.s.command("event.unmake_tickets", {"made": made})
        for m in made:
            self.assertEqual(self.s.read("event", m["event"])["ticket_id"], "")
            self.assertFalse(self.s.read("event", m["event"])["deleted_at"], "the events stay")
            self.assertTrue(self.s.read("ticket", m["ticket"])["deleted_at"])
        one = self.s.command("event.make_tickets", {"ids": [future["id"]]})
        self.assertEqual([m["event"] for m in one], [future["id"]])

    def test_home_lists_event_tickets_only_while_worked_on(self):
        event = self.s.command("event.capture", {"event": meeting()})
        listed = lambda: {
            t["id"] for _, group in P.home_groups(self.s.snapshot(), "2030-03-04") for t in group
        }  # noqa: E731
        self.assertNotIn(event["ticket_id"], listed())
        self.s.command("ticket.save", {"id": event["ticket_id"], "status": "ready"})
        self.assertIn(event["ticket_id"], listed())

    def test_schema_17_profiles_gain_the_event_ticket_link(self):
        event = self.s.command("event.save", meeting())
        self.s.close()
        with closing(sqlite3.connect(self.root / "timemanager.db")) as db:
            db.execute("ALTER TABLE events DROP COLUMN ticket_id")
            db.execute("DELETE FROM schema_migrations WHERE version>17")
            db.commit()
        self.s = Store(self.root)
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.s.login("owner", "pw")
        self.assertEqual(self.s.read("event", event["id"])["ticket_id"], "")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.hub = Hub(self.root / "hub", port=0, setup_token="token").start()
        url = f"http://127.0.0.1:{self.hub.port}"
        self.a = Store(self.root / "a")
        self.a.register("owner", "pw")
        self.sa = Sync(self.a, False)
        self.sa.publish({"url": url, "password": "pw", "setupToken": "token"})
        self.b = Store(self.root / "b")
        self.sb = Sync(self.b, False)
        self.sb.connect({"url": url, "username": "owner", "password": "pw"}, True)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.hub.close()

    def test_an_event_ticket_reaches_the_other_device(self):
        event = self.a.command("event.capture", {"event": meeting()})
        for sync in (self.sa, self.sb):
            state = sync.run()
            self.assertTrue(state["connected"], state["error"])
        self.assertEqual(self.b.read("event", event["id"])["ticket_id"], event["ticket_id"])
        ticket = self.b.read("ticket", event["ticket_id"])
        self.assertEqual((ticket["project_id"], ticket["ticket_type"]), (D.CALENDAR_PROJECT, "event"))


class WindowTests(unittest.TestCase):
    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": ZONE})
        self.event = self.s.command("event.capture", {"event": meeting(day="2099-03-04")})
        self.ticket_id = self.event["ticket_id"]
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

    def kanban_ids(self):
        from dayframe.ui.views.kanban import TicketList

        return {
            lst.item(i).data(0x0100)
            for lst in self.w.findChildren(TicketList)
            if lst.isVisible()
            for i in range(lst.count())
        }

    def test_event_tickets_join_kanban_and_current_only_while_worked_on(self):
        self.w.page = "Projects"
        self.w.choose_project(D.CALENDAR_PROJECT)
        self.w.project_view = "Kanban"
        self.w.refresh_page()
        settle()
        self.assertNotIn(self.ticket_id, self.kanban_ids())
        self.w.execute("ticket.save", {"id": self.ticket_id, "status": "ready"})
        settle()
        self.assertIn(self.ticket_id, self.kanban_ids())
        self.w.project_view = "Map"
        self.w.refresh_page()
        settle()
        from dayframe.ui.views.project_map import ProjectMap

        (view,) = [m for m in self.w.findChildren(ProjectMap) if m.isVisible()]
        self.assertIn(self.ticket_id, {t["id"] for t in view.tickets})
        self.w.execute("ticket.save", {"id": self.ticket_id, "status": "done"})
        self.w.refresh_page()
        settle()
        (view,) = [m for m in self.w.findChildren(ProjectMap) if m.isVisible()]
        self.assertNotIn(self.ticket_id, {t["id"] for t in view.tickets})

    def test_ticket_page_shows_the_event_and_the_dialog_opens_the_ticket(self):
        self.w.open_ticket_details(self.ticket_id)
        settle()
        (box,) = [
            b for b in self.w.findChildren(QFrame, "panel") if b.accessibleName() == "Event" and b.isVisible()
        ]
        texts = [w.text() for w in box.findChildren(type(box.findChild(QPushButton))) if w.isVisible()]
        self.assertIn("Edit event", texts)
        self.assertIn("Calendar", texts)
        from dayframe.ui.dialogs import AddDialog

        record = self.s.read("event", self.event["id"])
        dialog = AddDialog(self.w, self.w.data, "event", existing=record)
        names = [b.text() for b in dialog.buttons.buttons()]
        self.assertIn("Open ticket", names)
        dialog.close()
        new = AddDialog(
            self.w, self.w.data, "event", defaults={"date": "2099-03-05", "event_type": "meeting"}
        )
        new.show()
        settle()
        self.assertTrue(new.event_project.isVisible())
        self.assertEqual(new.event_ticket(), (True, D.CALENDAR_PROJECT))
        new.event_type.setCurrentIndex(new.event_type.findData("birthday"))
        settle()
        self.assertFalse(new.event_project.isVisible())
        self.assertEqual(new.event_ticket(), (False, ""))
        new.close()

    def test_make_tickets_from_the_calendar_with_undo_and_reminder_checks_complete_them(self):
        old = self.s.command("event.save", meeting("Old sync", "2020-01-06"))
        self.w.data = self.s.snapshot()
        self.w.navigate("Calendar")
        settle()
        self.assertTrue([b for b in self.w.findChildren(QPushButton, "makeEventTickets") if b.isVisible()])
        made = self.w.make_event_tickets(ask=False)
        self.assertEqual([m["event"] for m in made], [old["id"]])
        settle()
        self.assertFalse([b for b in self.w.findChildren(QPushButton, "makeEventTickets") if b.isVisible()])
        self.w.undo()
        self.assertEqual(self.s.read("event", old["id"])["ticket_id"], "")
        self.w.check_reminders(ms("2099-03-04T11:30"))
        self.assertEqual(self.s.read("ticket", self.ticket_id)["status"], "done")


if __name__ == "__main__":
    unittest.main()
