"""Work hours, clocking in and out, the automatic stop, General work and the weekly sheet."""

import sqlite3
import time
import unittest
import uuid
import zipfile
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from dayframe.core import domain as D
from dayframe.core import planning
from dayframe.core import weekly as W
from dayframe.core import workhours as WH
from dayframe.core import xlsx
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")
ZONE = "Asia/Tokyo"
TOKYO = ZoneInfo(ZONE)


def at(*parts):
    """Milliseconds for a Tokyo wall-clock time."""
    return int(datetime(*parts, tzinfo=TOKYO).timestamp() * 1000)


def schedule(**fields):
    return {**D.DEFINITIONS["schedule"]["defaults"], "enabled": 1, **fields}


class RuleTests(unittest.TestCase):
    def test_day_plans_are_checked(self):
        WH.check_days(WH.DEFAULT_DAYS)
        bad = [
            "nope",
            [None] * 6,
            [{"start": "18:00", "end": "09:00"}] + [None] * 6,
            [{"start": "9:00", "end": "18:00"}] + [None] * 6,
            [{"start": "09:00", "end": "18:00", "breaks": [["13:00", "12:00"]]}] + [None] * 6,
            [{"start": "09:00", "end": "18:00", "breaks": [["17:30", "18:30"]]}] + [None] * 6,
            [{"start": "09:00", "end": "18:00", "breaks": [["14:00", "15:00"], ["12:00", "13:00"]]}]
            + [None] * 6,
            [{"start": "09:00", "end": "18:00", "lunch": 1}] + [None] * 6,
        ]
        for days in bad:
            with self.assertRaises(ValueError, msg=days):
                WH.check_days(days)
        with self.assertRaisesRegex(ValueError, "hard stop"):
            D.validate("schedule", schedule(hard_stop="17:00"))
        D.validate("schedule", schedule(hard_stop="18:00"))
        with self.assertRaises(ValueError):
            D.validate("schedule", schedule(warn_minutes=500))

    def test_work_spans_leave_out_the_breaks(self):
        plan = {"start": "09:00", "end": "18:00", "breaks": [["15:00", "15:15"], ["12:00", "13:00"]]}
        self.assertEqual(WH.work_spans(plan), [(540, 720), (780, 900), (915, 1080)])
        self.assertEqual(
            WH.work_spans({"start": "09:00", "end": "12:00", "breaks": [["09:00", "10:00"]]}), [(600, 720)]
        )
        self.assertEqual(WH.work_spans(None), [])

    def test_breaks_are_read_from_text(self):
        self.assertEqual(
            WH.parse_breaks("12:00-13:00, 15:00–15:15"), [["12:00", "13:00"], ["15:00", "15:15"]]
        )
        self.assertEqual(WH.parse_breaks("9:30〜9:45"), [["09:30", "09:45"]])
        self.assertEqual(WH.parse_breaks(""), [])
        with self.assertRaises(ValueError):
            WH.parse_breaks("lunch")
        self.assertEqual(WH.breaks_text([["12:00", "13:00"]]), "12:00-13:00")

    def test_the_cut_off_follows_hours_working_late_and_the_hard_stop(self):
        s = schedule()
        monday = date(2026, 12, 7)
        self.assertEqual(WH.cutoff(s, None, at(2026, 12, 7, 9, 0), ZONE), (at(2026, 12, 7, 18, 0), "end"))
        late = {"date": monday.isoformat(), "late": 1}
        self.assertEqual(WH.cutoff(s, late, at(2026, 12, 7, 9, 0), ZONE), (at(2026, 12, 7, 22, 0), "hard"))
        # Another day's Working late does not count.
        other = {"date": "2026-12-08", "late": 1}
        self.assertEqual(WH.cutoff(s, other, at(2026, 12, 7, 9, 0), ZONE)[1], "end")
        self.assertEqual(WH.cutoff(s, None, at(2026, 12, 7, 19, 0), ZONE), (at(2026, 12, 7, 22, 0), "hard"))
        self.assertEqual(WH.cutoff(s, None, at(2026, 12, 7, 23, 0), ZONE), (at(2026, 12, 8, 3, 0), "late"))
        # Saturday is a day off: only the hard stop applies.
        self.assertEqual(WH.cutoff(s, None, at(2026, 12, 12, 10, 0), ZONE), (at(2026, 12, 12, 22, 0), "hard"))
        self.assertEqual(WH.cutoff(schedule(auto_stop=0), None, at(2026, 12, 7, 9, 0), ZONE), (None, ""))
        self.assertEqual(WH.cutoff(schedule(enabled=0), None, at(2026, 12, 7, 9, 0), ZONE), (None, ""))
        self.assertEqual(WH.warning_at(s, at(2026, 12, 7, 18, 0), "end"), at(2026, 12, 7, 17, 50))
        self.assertIsNone(WH.warning_at(s, at(2026, 12, 8, 3, 0), "late"))

    def test_worked_time_skips_breaks_and_gaps(self):
        s = schedule()
        day = {"date": "2026-12-07", "spans": [[at(2026, 12, 7, 9, 0), at(2026, 12, 7, 18, 0)]]}
        self.assertEqual(WH.worked_ms(s, day, ZONE, 0), 8 * 3600_000)
        split = {
            "date": "2026-12-07",
            "spans": [[at(2026, 12, 7, 9, 0), at(2026, 12, 7, 12, 0)], [at(2026, 12, 7, 19, 0), 0]],
        }
        self.assertEqual(WH.worked_ms(s, split, ZONE, at(2026, 12, 7, 20, 0)), 4 * 3600_000)
        self.assertTrue(WH.on_clock(split))
        self.assertEqual(WH.clock_cutoff(s, split, ZONE), (at(2026, 12, 7, 22, 0), "hard"))
        self.assertEqual(WH.scheduled_ms(WH.DEFAULT_DAY), 8 * 3600_000)
        spans = WH.clock_out(split, at(2026, 12, 7, 21, 0))
        self.assertEqual(spans[-1], [at(2026, 12, 7, 19, 0), at(2026, 12, 7, 21, 0)])
        # A clock that is behind never opens a period before the last one ended.
        reopened = WH.clock_in({"spans": spans}, at(2026, 12, 7, 20, 0))
        self.assertEqual(reopened[-1], [at(2026, 12, 7, 21, 0), 0])
        for bad in ([[5, 0], [6, 0]], [[10, 5]], [[0, 0]], "x", [[True, 0]]):
            with self.assertRaises(ValueError, msg=bad):
                WH.check_spans(bad)

    def test_splitting_lays_parts_end_to_end(self):
        entry = {"start_at": at(2026, 12, 7, 9, 0), "end_at": at(2026, 12, 7, 10, 30) + 20_000}
        parts = WH.split_entry(entry, [{"minutes": 60}, {"minutes": 30, "ticket_id": "t"}])
        self.assertEqual(parts[0][:2], (at(2026, 12, 7, 9, 0), at(2026, 12, 7, 10, 0)))
        self.assertEqual(parts[1][:2], (at(2026, 12, 7, 10, 0), entry["end_at"]))
        for bad in ([{"minutes": 60}], [{"minutes": 0}, {"minutes": 90}], [], [{"minutes": "90"}]):
            with self.assertRaises(ValueError, msg=bad):
                WH.split_entry(entry, bad)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.ticket = self.s.command("ticket.save", {"project_id": self.project["id"], "title": "Report"})

    def tearDown(self):
        self.s.close()

    def enable(self, **fields):
        return self.s.command("schedule.save", {"enabled": 1, **fields})

    def start(self, when, ticket_id=None):
        with patch("dayframe.data.store.time.time", return_value=when / 1000):
            return self.s.command(
                "timer.action",
                {"action": "start", **({"ticket_id": ticket_id} if ticket_id is not None else {})},
            )

    def test_starting_a_timer_clocks_in_only_with_work_hours_on(self):
        self.start(at(2026, 12, 7, 9, 5))
        self.assertIsNone(self.s.read("workday", "2026-12-07"))
        self.s.command("timer.action", {"action": "stop"})
        self.enable()
        self.start(at(2026, 12, 7, 9, 10))
        day = self.s.read("workday", "2026-12-07")
        self.assertEqual(day["spans"], [[at(2026, 12, 7, 9, 10), 0]])
        # Switching tickets keeps the same clock-in period.
        self.start(at(2026, 12, 7, 10, 0), self.ticket["id"])
        self.assertEqual(len(self.s.read("workday", "2026-12-07")["spans"]), 1)

    def test_clocking_out_stops_the_timer(self):
        self.enable()
        self.start(int(time.time() * 1000) - 60_000)
        self.s.command("workday.clock", {"action": "out"})
        timer = self.s.read("timer", "active")
        self.assertFalse(timer["start_at"])
        self.assertEqual(len(self.s.list("entry")), 1)
        with self.assertRaisesRegex(ValueError, "not clocked in"):
            self.s.command("workday.clock", {"action": "out"})
        with self.assertRaises(ValueError):
            self.s.command("workday.clock", {"action": "nap"})

    def test_a_timer_left_running_stops_at_the_end_of_the_day(self):
        self.enable()
        self.start(at(2026, 12, 7, 9, 0), self.ticket["id"])
        self.assertEqual(self.s.auto_stop(at(2026, 12, 7, 17, 59)), {"timer": None, "days": []})
        # DayFrame opens again the next morning.
        result = self.s.command("work.auto_stop", {"now": at(2026, 12, 8, 8, 30)})
        self.assertEqual(result["timer"]["at"], at(2026, 12, 7, 18, 0))
        self.assertEqual(result["timer"]["reason"], "end")
        (entry,) = self.s.list("entry")
        self.assertEqual(
            (entry["start_at"], entry["end_at"]), (at(2026, 12, 7, 9, 0), at(2026, 12, 7, 18, 0))
        )
        self.assertEqual(entry["ticket_id"], self.ticket["id"])
        day = self.s.read("workday", "2026-12-07")
        self.assertEqual(day["spans"], [[at(2026, 12, 7, 9, 0), at(2026, 12, 7, 18, 0)]])
        self.assertEqual(day["auto_out"], 1)
        self.assertEqual(self.s.auto_stop(at(2026, 12, 8, 9, 0)), {"timer": None, "days": []})

    def test_working_late_moves_the_stop_to_the_hard_stop(self):
        self.enable(hard_stop="21:00")
        self.start(at(2026, 12, 7, 9, 0))
        with patch("dayframe.data.store.time.time", return_value=at(2026, 12, 7, 17, 55) / 1000):
            self.s.command("workday.clock", {"action": "late"})
        self.assertEqual(self.s.auto_stop(at(2026, 12, 7, 18, 30))["timer"], None)
        result = self.s.auto_stop(at(2026, 12, 7, 21, 5))
        self.assertEqual((result["timer"]["at"], result["timer"]["reason"]), (at(2026, 12, 7, 21, 0), "hard"))

    def test_without_auto_stop_nothing_stops(self):
        self.enable(auto_stop=0)
        self.start(at(2026, 12, 7, 9, 0))
        self.assertEqual(self.s.auto_stop(at(2026, 12, 9, 9, 0)), {"timer": None, "days": []})
        self.assertTrue(self.s.read("timer", "active")["start_at"])

    def test_split_describe_and_week_summary(self):
        entry = self.s.command(
            "time.add", {"ticket_id": "", "start_at": at(2026, 12, 7, 9, 0), "end_at": at(2026, 12, 7, 11, 0)}
        )
        self.assertTrue(W.needs_description(entry))
        parts = self.s.command(
            "time.split",
            {
                "id": entry["id"],
                "pieces": [
                    {"ticket_id": self.ticket["id"], "minutes": 90, "note": "Draft"},
                    {"ticket_id": "", "minutes": 30, "note": "Email"},
                ],
            },
        )
        self.assertEqual(parts[0]["id"], entry["id"])
        self.assertEqual(len(self.s.list("entry")), 2)
        self.assertFalse(any(W.needs_description(e) for e in self.s.list("entry")))
        with self.assertRaisesRegex(ValueError, "add up"):
            self.s.command("time.split", {"id": entry["id"], "pieces": [{"minutes": 5}]})
        self.s.command("workweek.save", {"week_start": "2026-12-06", "summary": "Shipped the report"})
        self.assertEqual(self.s.read("workweek", "2026-12-06")["summary"], "Shipped the report")
        with self.assertRaisesRegex(ValueError, "Sunday"):
            self.s.command("workweek.save", {"week_start": "2026-12-07", "summary": ""})
        with self.assertRaises(ValueError):
            self.s.command("workday.save", {"id": "2026-12-07", "date": "2026-12-08", "spans": []})

    def test_sessions_and_work_blocks_are_removed_and_restored(self):
        long = self.s.command(
            "time.add",
            {
                "ticket_id": self.ticket["id"],
                "start_at": at(2026, 12, 1, 15, 32),
                "end_at": at(2026, 12, 6, 9, 31),
            },
        )
        short = self.s.command(
            "time.add",
            {
                "ticket_id": self.ticket["id"],
                "start_at": at(2026, 12, 1, 14, 3),
                "end_at": at(2026, 12, 1, 15, 31),
            },
        )
        overlap = self.s.command(
            "time.add",
            {"ticket_id": "", "start_at": at(2026, 12, 2, 10, 0), "end_at": at(2026, 12, 2, 11, 0)},
        )
        notes = W.review_notes(self.s.snapshot()["entry"])
        self.assertTrue(notes[long["id"]].startswith("Longer than 12 hours"))
        self.assertEqual(notes[overlap["id"]], "Overlaps another session")
        self.assertNotIn(short["id"], notes)
        self.s.command("time.remove", {"ids": [long["id"]]})
        snapshot = self.s.snapshot()
        self.assertEqual({e["id"] for e in snapshot["entry"]}, {short["id"], overlap["id"]})
        self.assertEqual(W.review_notes(snapshot["entry"]), {})
        self.assertEqual(self.s.read("entry", long["id"])["archived"], 1)
        self.s.command("time.restore", {"ids": [long["id"]]})
        self.assertEqual(len(self.s.snapshot()["entry"]), 3)
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.s.command("time.remove", {"ids": ["missing"]})
        block = self.s.command(
            "block.save",
            {
                "ticket_id": self.ticket["id"],
                "date": "2026-12-08",
                "start_time": "10:00",
                "end_time": "11:00",
            },
        )
        self.s.command("block.save", {"id": block["id"], "archived": 1})
        snapshot = self.s.snapshot()
        self.assertEqual(snapshot["block"], [])
        self.assertEqual(planning.items_between(snapshot, date(2026, 12, 8), date(2026, 12, 8)), [])

    def test_v11_profiles_gain_removable_sessions_and_blocks(self):
        entry = self.s.command(
            "time.add", {"ticket_id": "", "start_at": at(2026, 12, 7, 9, 0), "end_at": at(2026, 12, 7, 10, 0)}
        )
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            for table in ("time_entries", "work_blocks"):
                db.execute("ALTER TABLE " + table + " DROP COLUMN archived")
            db.execute("DELETE FROM schema_migrations WHERE version>11")
        self.s = Store(root)
        self.assertTrue(self.s.restore_session())
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.assertEqual(self.s.read("entry", entry["id"])["archived"], 0)
        self.s.command("time.remove", {"ids": [entry["id"]]})
        self.assertEqual(self.s.snapshot()["entry"], [])

    def test_v9_migration_adds_work_hours_and_clear_workspace_removes_them(self):
        self.enable()
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            for table in ("work_schedules", "work_days", "work_weeks"):
                db.execute("DROP TABLE " + table)
            db.execute("DELETE FROM schema_migrations WHERE version>9")
        self.s = Store(root)
        self.assertTrue(self.s.restore_session())
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.assertIsNone(self.s.read("schedule", WH.SCHEDULE_ID))
        self.enable()
        self.start(at(2026, 12, 7, 9, 0))
        self.s.command("workspace.clear")
        self.assertEqual((self.s.list("schedule"), self.s.list("workday")), ([], []))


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

    def run_ok(self, sync):
        state = sync.run()
        self.assertTrue(state["connected"], state["error"])

    def test_both_devices_stopping_the_same_timer_write_one_entry(self):
        self.a.command("schedule.save", {"enabled": 1})
        with patch("dayframe.data.store.time.time", return_value=at(2026, 12, 7, 9, 0) / 1000):
            self.a.command("timer.action", {"action": "start"})
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.read("schedule", WH.SCHEDULE_ID)["enabled"], 1)
        self.assertTrue(self.b.read("timer", "active")["start_at"])
        later = at(2026, 12, 8, 7, 0)
        self.a.auto_stop(later)
        self.b.auto_stop(later)
        for sync in (self.sa, self.sb, self.sa):
            self.run_ok(sync)
        for store in (self.a, self.b):
            self.assertEqual(len(store.list("entry")), 1)
            self.assertFalse(store.read("timer", "active")["start_at"])
            self.assertEqual(store.read("workday", "2026-12-07")["auto_out"], 1)
        self.assertEqual(self.a.snapshot()["conflicts"], [])
        self.assertEqual(self.b.snapshot()["conflicts"], [])

    def test_a_removed_session_is_removed_on_the_other_device(self):
        entry = self.a.command(
            "time.add",
            {"ticket_id": "", "start_at": at(2026, 12, 1, 15, 32), "end_at": at(2026, 12, 6, 9, 31)},
        )
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(len(self.b.snapshot()["entry"]), 1)
        self.b.command("time.remove", {"ids": [entry["id"]]})
        self.run_ok(self.sb)
        self.run_ok(self.sa)
        self.assertEqual(self.a.snapshot()["entry"], [])
        self.assertEqual(self.a.read("entry", entry["id"])["archived"], 1)

    def test_hub_refuses_a_work_day_under_another_id(self):
        self.run_ok(self.sa)
        for kind, entity_id, change in (
            ("workday", "2026-12-08", {"date": "2026-12-07"}),
            ("schedule", "other", {"enabled": 1}),
            ("workweek", "2026-12-07", {"week_start": "2026-12-06"}),
        ):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "saved under"):
                self.hub.handle(
                    "/push",
                    {
                        "operations": [
                            {
                                "id": str(uuid.uuid4()),
                                "kind": kind,
                                "entity_id": entity_id,
                                "base": {},
                                "patch": change,
                            }
                        ]
                    },
                    {"Authorization": "Bearer " + self.sa.token},
                )


class WeeklySheetTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        project = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.t = self.s.command("ticket.save", {"project_id": project["id"], "title": "Quarterly report"})
        self.s.command("schedule.save", {"enabled": 1})
        for start, end, ticket, note in (
            ((9, 0), (11, 0), self.t["id"], "Figures"),
            ((11, 0), (12, 0), self.t["id"], "Figures"),
            ((13, 0), (14, 30), "", ""),
            ((14, 30), (15, 0), "", "Team meeting"),
        ):
            self.s.command(
                "time.add",
                {
                    "ticket_id": ticket,
                    "start_at": at(2026, 12, 7, *start),
                    "end_at": at(2026, 12, 7, *end),
                    "note": note,
                },
            )
        self.s.command(
            "workday.save", {"id": "2026-12-07", "spans": [[at(2026, 12, 7, 8, 55), at(2026, 12, 7, 18, 10)]]}
        )
        with patch("dayframe.data.store.time.time", return_value=at(2026, 12, 8, 10, 0) / 1000):
            self.s.command("ticket.save", {"id": self.t["id"], "status": "done"})
        self.s.command(
            "workweek.save", {"week_start": "2026-12-06", "summary": "Finished the report.\n報告書完了"}
        )

    def tearDown(self):
        self.s.close()

    def test_the_sheet_adds_up_the_week(self):
        sheet = W.build(self.s.snapshot(), date(2026, 12, 6), at(2026, 12, 12, 20, 0))
        monday = sheet["days"][1]
        self.assertEqual((monday["clock_in"], monday["clock_out"]), ("08:55", "18:10"))
        self.assertEqual(monday["worked"], (9 * 60 + 15 - 60) * 60_000)
        self.assertEqual(monday["tracked"], 5 * 3600_000)
        self.assertEqual(monday["general"], 2 * 3600_000)
        self.assertEqual(sheet["totals"]["scheduled"], 40 * 3600_000)
        self.assertEqual(sheet["totals"]["scheduled_to_date"], 40 * 3600_000)
        (report, general) = sheet["tickets"]
        self.assertEqual(
            (report["title"], report["ms"], report["notes"]), ("Quarterly report", 3 * 3600_000, ["Figures"])
        )
        self.assertEqual((general["title"], general["notes"]), ("General work", ["Team meeting"]))
        self.assertEqual([c["title"] for c in sheet["completed"]], ["Quarterly report"])
        self.assertEqual(len(sheet["to_describe"]), 1)
        self.assertIn("Finished the report.", sheet["summary"])
        text = W.plain_text(sheet)
        self.assertIn("Quarterly report (3:00): Figures", text)
        ja = W.build(self.s.snapshot(), date(2026, 12, 6), at(2026, 12, 12, 20, 0), "ja")
        self.assertEqual(ja["days"][1]["weekday"], "月")
        self.assertEqual(ja["tickets"][0]["status"], "完了")
        # Mid-week the difference compares with the hours scheduled so far.
        early = W.build(self.s.snapshot(), date(2026, 12, 6), at(2026, 12, 7, 20, 0))
        self.assertEqual(early["totals"]["scheduled_to_date"], 8 * 3600_000)

    def test_excel_file(self):
        sheet = W.build(self.s.snapshot(), date(2026, 12, 6), at(2026, 12, 12, 20, 0), "ja")
        path = xlsx.write(BASE / (uuid.uuid4().hex + ".xlsx"), W.rows(sheet))
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            self.assertIn("xl/worksheets/sheet4.xml", names)
            workbook = archive.read("xl/workbook.xml").decode()
            self.assertIn("概要", workbook)
            first = archive.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("報告書完了", first)
            days = archive.read("xl/worksheets/sheet2.xml").decode()
            self.assertIn('state="frozen"', days)
            styles = archive.read("xl/styles.xml").decode()
            self.assertIn("[h]:mm", styles)
        self.assertFalse(list(path.parent.glob("." + path.name + ".partial")))

    def test_writer_details(self):
        self.assertEqual([xlsx.column_name(i) for i in (0, 25, 26, 701)], ["A", "Z", "AA", "ZZ"])
        self.assertEqual(xlsx.sheet_names(["a/b", "A_B", "x" * 40]), ["a_b", "A_B (2)", "x" * 31])
        self.assertIn("&amp;", xlsx._cell("A1", "a&b"))
        self.assertNotIn("\x01", xlsx._cell("A1", "bad\x01"))
        self.assertEqual(xlsx._cell("A1", ""), "")
        self.assertIn('s="2"', xlsx._cell("A1", xlsx.Duration(3600_000)))


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.s.command("demo.load")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.settle()

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        QThreadPool.globalInstance().waitForDone()
        self.w.draft_reader = None
        self.w.close()
        self.w.deleteLater()
        self.w = None
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self):
        for _ in range(4):
            self.app.processEvents()

    def test_clock_controls_follow_work_hours(self):
        self.assertFalse(self.w.clock_button.isVisible())
        self.w.execute("schedule.save", {"enabled": 1})
        self.w.tick()
        self.assertTrue(self.w.clock_button.isVisible())
        self.assertEqual(self.w.clock_button.text(), "Clock in")
        self.w.execute("timer.action", {"action": "start"})
        self.assertEqual(self.w.timer_title.text(), "General work")
        self.assertTrue(self.w.clock_button.text().startswith("On · "))
        self.w.fill_clock_menu()
        texts = [a.text() for a in self.w.clock_menu.actions()]
        self.assertIn("Clock out", texts)
        self.w.clock_action("out")
        self.assertFalse(WH.find(self.w.data, "timer", "active")["start_at"])

    def test_warning_working_late_and_automatic_stop(self):
        now = int(time.time() * 1000)
        zone = self.w.data["settings"]["timezone"]
        today = WH.local_day(now, zone)
        end = datetime.fromtimestamp(now / 1000, ZoneInfo(zone)).replace(second=0, microsecond=0)
        # A schedule for every day that ends five minutes from now (the warning is ten minutes).
        start_text = "00:00"
        end_ms = now + 5 * 60_000
        end_text = datetime.fromtimestamp(end_ms / 1000, ZoneInfo(zone)).strftime("%H:%M")
        if end_text <= start_text or WH.local_day(end_ms, zone) != today or end.hour >= 23:
            self.skipTest("too close to midnight for this check")
        plan = {"start": start_text, "end": end_text, "breaks": []}
        self.w.execute("schedule.save", {"enabled": 1, "days": [plan] * 7, "hard_stop": "23:59"})
        self.w.execute("timer.action", {"action": "start"})
        self.w.work_tick(now)
        self.assertTrue(self.w.late_button.isVisible())
        notices = [n for n in self.s.notices() if n["source"] == "work"]
        self.assertTrue(notices[0]["title"].startswith("Work day ends at " + end_text))
        self.w.late_button.click()
        self.assertEqual(WH.workday_of(self.w.data, today)["late"], 1)
        self.w.work_tick(now)
        self.assertFalse(self.w.late_button.isVisible())
        # Past the hard stop the timer stops by itself and says so.
        tomorrow = now + 26 * 3600_000
        self.w.work_tick(tomorrow)
        self.settle()
        self.assertFalse(WH.find(self.w.data, "timer", "active")["start_at"])
        self.assertTrue(any(n["title"].startswith("Timer stopped at 23:59") for n in self.s.notices()))
        self.assertEqual(self.w.timer_title.text(), "No timer")

    def test_idle_nudge_once(self):
        now = int(time.time() * 1000)
        zone = self.w.data["settings"]["timezone"]
        if datetime.fromtimestamp(now / 1000, ZoneInfo(zone)).hour >= 22:
            self.skipTest("too close to midnight for this check")
        plan = {"start": "00:00", "end": "23:00", "breaks": []}
        self.w.execute("schedule.save", {"enabled": 1, "days": [plan] * 7, "hard_stop": "23:59"})
        self.w.execute("workday.clock", {"action": "in"})
        self.w.work_tick(now)
        self.w.work_tick(now + WH.NUDGE_MS + 1000)
        self.w.work_tick(now + WH.NUDGE_MS + 5000)
        idle = [n for n in self.s.notices() if n["title"] == "No timer running"]
        self.assertEqual(len(idle), 1)

    def test_time_page_views(self):
        from PySide6.QtWidgets import QTableWidget

        self.w.execute("schedule.save", {"enabled": 1})
        now = int(time.time() * 1000)
        entry = self.w.execute(
            "time.add", {"ticket_id": "", "start_at": now - 3600_000, "end_at": now - 600_000}
        )
        self.w.open_time_view("Week")
        self.settle()
        self.assertEqual(self.w.page, "Time")
        self.assertIsNotNone(self.w.findChild(QTableWidget, "weekDays"))
        self.w.week_summary.setPlainText("Did things")
        self.assertTrue(self.w.has_draft())
        self.assertTrue(self.w.save_week_summary())
        self.assertFalse(self.w.has_draft())
        self.w.draft_week_summary()
        self.assertIn("General work", self.w.week_summary.toPlainText())
        target = self.root / "week.xlsx"
        with patch("dayframe.ui.window.tracking.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            self.assertEqual(self.w.export_week(), str(target))
        self.assertTrue(zipfile.is_zipfile(target))
        self.w.draft_reader = None
        self.w.change_time_view("To describe")
        self.settle()
        table = self.w.findChild(QTableWidget, "toDescribe")
        self.assertEqual(table.rowCount(), sum(W.needs_description(e) for e in self.w.data["entry"]))
        self.assertTrue(self.w.save_entries([{"id": entry["id"], "note": "Inbox"}]))
        self.assertEqual(self.s.read("entry", entry["id"])["note"], "Inbox")
        self.w.change_time_view("Sessions")
        self.settle()
        self.assertIsNotNone(self.w.findChild(QTableWidget, "sessions"))
        runaway = self.w.execute(
            "time.add", {"ticket_id": "", "start_at": now - 40 * 3600_000, "end_at": now - 3 * 3600_000}
        )
        self.w.time_review_only = True
        self.w.refresh_page()
        self.settle()
        (table,) = [t for t in self.w.findChildren(QTableWidget, "sessions") if t.isVisible()]
        notes = [table.item(r, 5).text() for r in range(table.rowCount())]
        self.assertTrue(notes and all(notes), "only sessions that need a look")
        self.assertEqual(sum(n.startswith("Longer than 12 hours") for n in notes), 1)
        before = len(self.w.data["entry"])
        self.assertTrue(self.w.remove_time([runaway]))
        self.assertEqual(len(self.w.data["entry"]), before - 1)
        self.w.undo()
        self.assertEqual(len(self.w.data["entry"]), before)
        self.w.time_review_only = False

    def test_the_week_calendar_shades_work_hours(self):
        from PySide6.QtGui import QColor

        self.w.execute("schedule.save", {"enabled": 1})
        self.w.navigate("Calendar")
        self.settle()
        canvas = self.w.week_calendar.canvas
        canvas.resize(980, canvas.height())
        image = canvas.grab().toImage()
        width = (canvas.width() - self.w.week_calendar.gutter) / 7
        hour = canvas.hour_height

        def pixel(weekday, hours):
            x = int(self.w.week_calendar.gutter + weekday * width) + 2
            return QColor(image.pixel(x, int(hours * hour)))

        # Monday 10:20 is inside the work hours, 20:20 and Sunday 10:20 are not. (Times next to
        # the current time move an hour, away from the line that marks now.)
        now = datetime.now(TOKYO)
        now = now.hour + now.minute / 60
        inside = 11.33 if abs(now - 10.33) < 0.3 else 10.33
        outside = 21.33 if abs(now - 20.33) < 0.3 else 20.33
        self.assertNotEqual(pixel(1, inside), pixel(1, outside))
        self.assertEqual(pixel(0, inside), pixel(0, outside))
        self.w.execute("schedule.save", {"enabled": 0})
        self.w.navigate("Calendar")
        self.settle()
        canvas = self.w.week_calendar.canvas
        canvas.resize(980, canvas.height())
        image = canvas.grab().toImage()
        self.assertEqual(pixel(1, inside), pixel(1, outside))

    def test_work_hours_dialog_saves(self):
        from dayframe.ui.widgets import FormDialog
        from PySide6.QtWidgets import QCheckBox, QDialog, QLineEdit

        def accept(dialog):
            dialog.findChildren(QCheckBox)[0].setChecked(True)
            # Saturday works 10:00-14:00 with no breaks.
            saturday = [b for b in dialog.findChildren(QCheckBox) if b.text() == "Saturday"][0]
            saturday.setChecked(True)
            breaks = [e for e in dialog.findChildren(QLineEdit) if e.accessibleName() == "Saturday breaks"][0]
            breaks.setText("")
            return QDialog.Accepted

        with patch.object(FormDialog, "exec", new=accept):
            self.assertTrue(self.w.edit_work_hours())
        saved = self.s.read("schedule", WH.SCHEDULE_ID)
        self.assertEqual(saved["enabled"], 1)
        self.assertEqual(saved["days"][6], {"start": "09:00", "end": "18:00", "breaks": []})


if __name__ == "__main__":
    unittest.main()
