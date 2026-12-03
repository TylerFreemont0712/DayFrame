"""Reminders for events and deadlines, notification preferences, and the bell and tray."""

import unittest
import uuid
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

from dayframe.core import preferences as PREFS
from dayframe.core import reminders as R
from dayframe.data.store import Store

BASE = Path("build/test-data")
NOW = datetime(2026, 12, 3, 10, 0)


def event(**fields):
    return {
        "id": "e1",
        "title": "Dentist",
        "date": "2026-12-03",
        "end_date": "",
        "start_time": "10:15",
        "end_time": "11:00",
        "recurrence": "",
        "archived": 0,
        "reminders": [15],
        **fields,
    }


def ticket(**fields):
    return {
        "id": "t1",
        "title": "Send invoice",
        "due_date": "2026-12-04",
        "status": "ready",
        "archived": 0,
        "reminders": [1440],
        **fields,
    }


class ReminderRuleTests(unittest.TestCase):
    def due(self, snapshot, since, now=NOW, **kwargs):
        return R.due(snapshot, since, now, **kwargs)

    def test_timed_event_reminds_once_in_its_window(self):
        snapshot = {"event": [event()]}
        self.assertEqual(self.due(snapshot, NOW - timedelta(minutes=1), NOW - timedelta(seconds=1)), [])
        found = self.due(snapshot, NOW - timedelta(seconds=30), NOW + timedelta(seconds=30))
        self.assertEqual(len(found), 1)
        reminder = found[0]
        self.assertEqual(reminder["id"], "reminder:event:e1:2026-12-03:15")
        self.assertEqual(reminder["at"], datetime(2026, 12, 3, 10, 0))
        self.assertEqual(reminder["body"], "Starts today at 10:15")
        self.assertEqual(reminder["target"], "event:e1")
        self.assertFalse(reminder["late"])
        # The next check starts where this one ended, so the reminder does not repeat.
        self.assertEqual(self.due(snapshot, NOW + timedelta(seconds=30), NOW + timedelta(minutes=1)), [])

    def test_only_items_with_reminders_remind(self):
        snapshot = {
            "event": [event(reminders=[]), event(id="e2", archived=1), event(id="e3", date="")],
            "ticket": [ticket(reminders=[]), ticket(id="t2", status="done"), ticket(id="t3", archived=1)],
        }
        self.assertEqual(self.due(snapshot, NOW - timedelta(days=3), NOW + timedelta(days=3)), [])

    def test_all_day_items_and_deadlines_use_the_all_day_time(self):
        snapshot = {
            "event": [event(id="trip", title="Trip", date="2026-12-05", start_time="", reminders=[0, 2880])],
            "ticket": [ticket()],
        }
        found = self.due(snapshot, datetime(2026, 12, 3, 8, 59), datetime(2026, 12, 3, 9, 0))
        self.assertEqual(
            [(r["id"], r["body"]) for r in found],
            [
                ("reminder:deadline:t1:2026-12-04:1440", "Due tomorrow"),
                ("reminder:event:trip:2026-12-05:2880", "All day on Sat, Dec 5"),
            ],
        )
        self.assertEqual(found[0]["target"], "ticket:t1")
        later = self.due(
            snapshot, datetime(2026, 12, 3, 7, 59), datetime(2026, 12, 3, 8, 0), all_day_at="08:00"
        )
        self.assertEqual(len(later), 2)

    def test_yearly_events_remind_every_year(self):
        birthday = event(
            id="b", title="Mum", date="1990-12-04", start_time="", recurrence="yearly", reminders=[1440]
        )
        found = self.due({"event": [birthday]}, datetime(2026, 12, 3, 8, 0), datetime(2026, 12, 3, 9, 30))
        self.assertEqual([r["id"] for r in found], ["reminder:event:b:2026-12-04:1440"])

    def test_missed_reminders_are_marked_and_limited_to_a_day(self):
        snapshot = {"event": [event(date="2026-12-02", start_time="18:00", reminders=[60])]}
        found = self.due(snapshot, NOW - timedelta(days=5))
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["late"])
        self.assertTrue(found[0]["body"].startswith("Missed while DayFrame was closed · Started yesterday"))
        old = {"event": [event(date="2026-12-01", start_time="18:00", reminders=[60])]}
        self.assertEqual(self.due(old, NOW - timedelta(days=5)), [])
        # A clock that moved backwards finds nothing.
        self.assertEqual(self.due(snapshot, NOW + timedelta(hours=1)), [])

    def test_quiet_hours(self):
        self.assertFalse(R.quiet(NOW, "", "07:00"))
        self.assertFalse(R.quiet(NOW, "07:00", "07:00"))
        self.assertTrue(R.quiet(time(9, 30), "09:00", "17:00"))
        self.assertFalse(R.quiet(time(17, 0), "09:00", "17:00"))
        self.assertTrue(R.quiet(time(23, 0), "22:00", "07:00"))
        self.assertTrue(R.quiet(time(6, 59), "22:00", "07:00"))
        self.assertFalse(R.quiet(time(7, 0), "22:00", "07:00"))

    def test_labels(self):
        self.assertEqual(R.describe(15), "15 minutes before")
        self.assertEqual(R.describe(0, all_day=True), "On the day")
        self.assertEqual(R.describe(4320), "3 days before")
        self.assertEqual(R.describe(180), "3 hours before")
        self.assertEqual(R.describe(7), "7 minutes before")

    def test_preferences(self):
        PREFS.validate(
            {
                "notifyReminders": False,
                "notifyDesktop": True,
                "quietStart": "22:00",
                "quietEnd": "",
                "allDayReminderAt": "08:30",
                "remindersCheckedAt": 1,
            }
        )
        for bad in (
            {"notifyDesktop": 1},
            {"quietStart": "7:00"},
            {"quietEnd": "24:00"},
            {"allDayReminderAt": ""},
            {"allDayReminderAt": "٠٩:٠٠"},
            {"remindersCheckedAt": -1},
            {"remindersCheckedAt": 1.5},
        ):
            with self.assertRaises(ValueError, msg=bad):
                PREFS.validate(bad)


class NotificationUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("demo", "pw")
        self.s.command("demo.load")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.app.processEvents()
        self.ticket = next(t for t in self.s.list("ticket") if t["status"] == "ready")

    def tearDown(self):
        from PySide6.QtCore import QEvent

        self.w.close()
        self.w.deleteLater()
        self.w = None
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def ms(self, value):
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(self.w.data["settings"]["timezone"])
        return int(value.replace(tzinfo=zone).timestamp() * 1000)

    def remind_tomorrow(self):
        self.w.execute(
            "ticket.save", {"id": self.ticket["id"], "due_date": "2026-12-04", "reminders": [1440]}
        )

    def test_first_check_only_starts_the_clock(self):
        self.assertTrue(self.w.reminder_timer.isActive())
        self.remind_tomorrow()
        self.w.data["settings"].pop("remindersCheckedAt", None)
        self.assertEqual(self.w.check_reminders(self.ms(datetime(2026, 12, 3, 9, 30))), [])
        self.assertEqual(self.s.settings()["remindersCheckedAt"], self.ms(datetime(2026, 12, 3, 9, 30)))

    def test_due_reminder_is_recorded_once_and_announced(self):
        self.remind_tomorrow()
        pending = self.s.snapshot()["pending"]
        self.w.check_reminders(self.ms(datetime(2026, 12, 3, 8, 59)))
        with patch.object(self.w, "notify_desktop") as desktop:
            new = self.w.check_reminders(self.ms(datetime(2026, 12, 3, 9, 1)))
        self.assertEqual([n["title"] for n in new], [self.ticket["title"]])
        desktop.assert_called_once_with(new)
        self.assertEqual(self.w.bell.text(), "1")
        # A repeated check over the same minutes records nothing new.
        self.w.data["settings"]["remindersCheckedAt"] = self.ms(datetime(2026, 12, 3, 8, 59))
        self.assertEqual(self.w.check_reminders(self.ms(datetime(2026, 12, 3, 9, 2))), [])
        self.assertEqual(len(self.s.notices()), 1)
        # Notices and the check time stay on this device: nothing new is queued for sync.
        self.assertEqual(self.s.snapshot()["pending"], pending)

    def test_switches_and_quiet_hours(self):
        self.remind_tomorrow()
        self.w.execute("settings.save", {"notifyReminders": False})
        self.w.check_reminders(self.ms(datetime(2026, 12, 3, 8, 59)))
        self.assertEqual(self.w.check_reminders(self.ms(datetime(2026, 12, 3, 9, 1))), [])
        self.w.execute("settings.save", {"notifyReminders": True, "quietStart": "08:00", "quietEnd": "10:00"})
        self.w.data["settings"]["remindersCheckedAt"] = self.ms(datetime(2026, 12, 3, 8, 59))
        with patch.object(self.w, "notify_desktop") as desktop:
            new = self.w.check_reminders(self.ms(datetime(2026, 12, 3, 9, 1)))
        self.assertEqual(len(new), 1)
        desktop.assert_not_called()

    def test_bell_menu_opens_the_ticket_and_marks_it_read(self):
        self.s.add_notice("n1", "reminder", "Send invoice", "Due tomorrow", "ticket:" + self.ticket["id"])
        self.s.add_notice("n2", "system", "Test notification")
        self.w.update_bell()
        self.assertEqual(self.w.bell.text(), "2")
        self.w.fill_bell_menu()
        texts = [a.text() for a in self.w.bell_menu.actions()]
        self.assertIn("Send invoice  ·  Due tomorrow", texts)
        self.assertIn("Mark all as read", texts)
        self.w.open_notice(next(n for n in self.s.notices() if n["id"] == "n1"))
        self.assertEqual((self.w.page, self.w.tickets_ticket), ("Tickets", self.ticket["id"]))
        self.assertEqual(self.w.bell.text(), "1")
        self.w.read_all_notices()
        self.assertEqual(self.w.bell.text(), "")
        self.w.open_notification_settings()
        self.assertEqual((self.w.page, self.w.settings_section), ("Settings", "integrations"))

    def test_settings_panel_saves_notification_preferences(self):
        from PySide6.QtCore import QTime

        self.w.settings_section = "integrations"
        self.w.navigate("Settings")
        panel = self.w.settings_panel
        panel.fields["notifyDesktop"].setChecked(False)
        panel.fields["quietHours"].setChecked(True)
        panel.fields["quietStart"].setTime(QTime(21, 30))
        panel.fields["allDayReminderAt"].setTime(QTime(8, 0))
        self.w.settings_panel.apply_notifications()
        saved = self.s.settings()
        self.assertEqual(
            (saved["notifyDesktop"], saved["quietStart"], saved["quietEnd"], saved["allDayReminderAt"]),
            (False, "21:30", "07:00", "08:00"),
        )
        # The rebuilt panel shows what was saved.
        self.assertTrue(self.w.settings_panel.fields["quietHours"].isChecked())
        self.assertFalse(self.w.notify_desktop([{"title": "x", "body": ""}]))
        self.w.send_test_notification()
        self.assertIn("under the bell", self.w.toast.text())
        self.assertEqual(self.s.notices()[0]["title"], "Test notification")

    def test_logout_stops_checking(self):
        self.w.logout()
        self.assertFalse(self.w.reminder_timer.isActive())
        self.assertEqual(self.w.check_reminders(), [])


class PickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_choices_order_limit_and_unknown_values(self):
        from dayframe.ui.reminder_picker import ReminderPicker

        picker = ReminderPicker([7, 60])
        self.assertEqual(picker.text(), "7 minutes before +1")
        seen = []
        picker.changed.connect(lambda: seen.append(1))
        picker.fill()
        names = [a.text() for a in picker.menu().actions() if a.isCheckable()]
        self.assertIn("7 minutes before", names)
        self.assertEqual(names[0], "At the start")
        for minutes in (0, 15, 30, 1440):
            picker.toggle(minutes, True)
        self.assertEqual(picker.values, [7, 60, 0, 15, 30])
        picker.fill()
        day = next(a for a in picker.menu().actions() if a.text() == "1 day before")
        self.assertFalse(day.isEnabled())
        picker.toggle(7, False)
        self.assertEqual(picker.values, [60, 0, 15, 30])
        picker.set_all_day(True)
        self.assertEqual(picker.text(), "On the day +3")
        picker.clear()
        self.assertEqual((picker.values, picker.text()), ([], "Off"))
        self.assertTrue(seen)

    def test_event_dialog_and_ticket_editor_save_reminders(self):
        from dayframe.ui.dialogs import AddDialog
        from dayframe.ui.ticket_editor import TicketEditor
        from dayframe.ui.window import DayFrame

        s = Store(BASE / uuid.uuid4().hex)
        s.register("demo", "pw")
        project = s.command("project.save", {"name": "Work", "project_key": "W"})
        snapshot = s.snapshot()
        dialog = AddDialog(None, snapshot, "event")
        dialog.title.setText("Dentist")
        dialog.timed.setChecked(True)
        self.assertFalse(dialog.remind.all_day)
        dialog.remind.toggle(15, True)
        kind, payload = dialog.payload()
        self.assertEqual((kind, payload["reminders"]), ("event", [15]))
        dialog.timed.setChecked(False)
        self.assertTrue(dialog.remind.all_day)
        ticket_dialog = AddDialog(None, snapshot, "ticket", project["id"])
        ticket_dialog.show()
        self.app.processEvents()
        self.assertFalse(ticket_dialog.remind.isVisible())
        ticket_dialog.dated.setChecked(True)
        self.assertTrue(ticket_dialog.remind.isVisible())
        ticket_dialog.close()
        ticket = s.command(
            "ticket.save", {"project_id": project["id"], "title": "Invoice", "due_date": "2026-12-04"}
        )
        window = DayFrame(s)
        window.sync.persist_tokens = False
        editor = TicketEditor(window, ticket)
        self.assertNotIn("reminders", editor.payload())
        editor.remind.toggle(1440, True)
        self.assertEqual(editor.payload(), {"reminders": [1440]})
        s.command("ticket.save", {"id": ticket["id"], **editor.payload()})
        self.assertEqual(s.read("ticket", ticket["id"])["reminders"], [1440])
        window.close()
        window.deleteLater()
        dialog.deleteLater()
        ticket_dialog.deleteLater()
        self.app.processEvents()
        s.close()


if __name__ == "__main__":
    unittest.main()
