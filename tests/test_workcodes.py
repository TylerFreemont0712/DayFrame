"""Work codes (D-098): the PJCD and 業務CD library, which codes a session books, and the
Timesheet. The codes here are made up: real workplace codes live only in the owner's database."""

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
from dayframe.core import workcodes as WC
from dayframe.core import xlsx
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")
TOKYO = ZoneInfo("Asia/Tokyo")
SUNDAY = date(2026, 11, 29)


def at(*parts):
    return int(datetime(*parts, tzinfo=TOKYO).timestamp() * 1000)


# code type, code, name, variant, work type, pinned
LIBRARY = (
    ("project", "P100", "Office work", "other", "", 1),
    ("project", "P200", "Sample app", "dev", "", 1),
    ("task", "T10D", "Translation", "dev", "Translation", 1),
    ("task", "T10O", "Translation", "other", "Translation", 1),
    ("task", "T20D", "Meetings", "dev", "Meetings", 1),
    ("task", "T20O", "Meetings", "other", "Meetings", 1),
    ("task", "T30D", "Coordination", "dev", "Coordination", 1),
    ("task", "T40D", "Review", "dev", "Review", 0),
    ("task", "T50D", "移動・出張", "dev", "Travel", 1),
    ("task", "T50O", "移動・出張", "other", "Travel", 1),
    ("task", "T60O", "Training", "other", "Training", 0),
    ("task", "T90", "Miscellaneous", "", "Miscellaneous", 1),
    ("task", "T91", "Leave", "", "Leave", 0),
)


def add_library(store):
    """Saves LIBRARY; returns {(code type, code): id}."""
    ids = {}
    for code_type, code, name, variant, work, pinned in LIBRARY:
        record = store.command(
            "workcode.save",
            {
                "code_type": code_type,
                "code": code,
                "name": name,
                "variant": variant,
                "work_type": work,
                "pinned": pinned,
            },
        )
        ids[code_type, code] = record["id"]
    return ids


class LibraryMixin:
    def code(self, code_type, code):
        return self.ids[code_type, code]


class StoreTests(LibraryMixin, unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.ids = add_library(self.s)
        self.project = self.s.command("project.save", {"name": "Sample", "project_key": "SMP"})
        self.ticket = self.s.command(
            "ticket.save", {"project_id": self.project["id"], "title": "Spec review"}
        )

    def tearDown(self):
        self.s.close()

    def add(self, ticket_id, start, end, **codes):
        return self.s.command("time.add", {"ticket_id": ticket_id, "start_at": start, "end_at": end, **codes})

    def test_no_codes_ship_with_dayframe(self):
        fresh = Store(BASE / uuid.uuid4().hex)
        try:
            fresh.register("owner", "pw")
            self.assertEqual(fresh.list("workcode"), [])
            with self.assertRaisesRegex(ValueError, "Unsupported action"):
                fresh.command("workcode.seed")
        finally:
            fresh.close()

    def test_codes_are_checked(self):
        with self.assertRaisesRegex(ValueError, "already has the code T10D"):
            self.s.command("workcode.save", {"code_type": "task", "code": "t10d", "name": "Copy"})
        # The same code may be a PJCD and a 業務CD, and a removed code frees its number.
        self.s.command("workcode.save", {"code_type": "project", "code": "T10D", "name": "Project T10D"})
        self.s.command("workcode.save", {"id": self.code("task", "T10O"), "archived": 1})
        again = self.s.command("workcode.save", {"code_type": "task", "code": "T10O", "name": "翻訳（なし）"})
        with self.assertRaisesRegex(ValueError, "already has"):
            self.s.command("workcode.save", {"id": self.code("task", "T10O"), "archived": 0})
        self.assertEqual(again["variant"], "")
        for bad in (
            {"code_type": "team", "code": "1", "name": "x"},
            {"code_type": "task", "code": " 12", "name": "x"},
            {"code_type": "task", "code": "", "name": "x"},
            {"code_type": "task", "code": "1" * 21, "name": "x"},
            {"code_type": "task", "code": "77", "name": " "},
            {"code_type": "task", "code": "78", "name": "x", "variant": "maybe"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.s.command("workcode.save", bad)
        with self.assertRaisesRegex(ValueError, "from the library"):
            self.s.command("project.save", {"id": self.project["id"], "pj_code": self.code("task", "T10D")})
        with self.assertRaisesRegex(ValueError, "from the library"):
            self.s.command("ticket.save", {"id": self.ticket["id"], "task_code": "nope"})

    def test_sessions_book_their_own_then_ticket_kind_and_project_codes(self):
        snapshot = lambda: self.s.snapshot()  # noqa: E731
        entry = self.add(self.ticket["id"], at(2026, 12, 1, 10), at(2026, 12, 1, 11))
        self.assertEqual(WC.resolve(snapshot(), entry), ("", ""))
        app = self.code("project", "P200")
        self.s.command(
            "project.save", {"id": self.project["id"], "pj_code": app, "task_code": self.code("task", "T30D")}
        )
        self.assertEqual(WC.resolve(snapshot(), entry), (app, self.code("task", "T30D")))
        # A translation ticket books Translation in the PJCD's classification: 開発 -> T10D.
        self.s.command("ticket.save", {"id": self.ticket["id"], "ticket_type": "translation"})
        self.assertEqual(WC.resolve(snapshot(), entry), (app, self.code("task", "T10D")))
        self.assertIn("ticket's kind", WC.default_text(snapshot(), "task", self.ticket["id"]))
        # Booked to a なし PJCD, the same ticket books T10O.
        office = self.code("project", "P100")
        other = {**entry, "pj_code": office}
        self.assertEqual(WC.resolve(snapshot(), other), (office, self.code("task", "T10O")))
        # The ticket's own 業務CD comes before its kind, and the session's own codes before all.
        self.s.command("ticket.save", {"id": self.ticket["id"], "task_code": self.code("task", "T40D")})
        self.assertEqual(WC.resolve(snapshot(), entry), (app, self.code("task", "T40D")))
        self.s.command("time.codes", {"items": [{"id": entry["id"], "task_code": self.code("task", "T20D")}]})
        entry = self.s.read("entry", entry["id"])
        self.assertEqual(WC.resolve(snapshot(), entry), (app, self.code("task", "T20D")))
        self.assertEqual(WC.explain(snapshot(), entry), "PJCD: the project · 業務CD: the session")
        # General work books this device's General work codes.
        general = self.add("", at(2026, 12, 1, 14), at(2026, 12, 1, 15))
        self.assertEqual(WC.resolve(snapshot(), general), ("", ""))
        self.s.settings({"generalPjCode": office, "generalTaskCode": self.code("task", "T90")})
        self.assertEqual(WC.resolve(snapshot(), general), (office, self.code("task", "T90")))
        # A removed code still labels what was booked to it.
        self.s.command("workcode.save", {"id": self.code("task", "T20D"), "archived": 1})
        self.assertEqual(WC.resolve(snapshot(), entry)[1], self.code("task", "T20D"))
        self.assertIn("(removed)", WC.label(WC.all_codes(snapshot())[self.code("task", "T20D")]))

    def test_a_tickets_pjcd_and_label_codes_come_between_its_own_and_its_kind(self):
        snapshot = lambda: self.s.snapshot()  # noqa: E731
        office, app = self.code("project", "P100"), self.code("project", "P200")
        entry = self.add(self.ticket["id"], at(2026, 12, 1, 10), at(2026, 12, 1, 11))
        self.s.command(
            "project.save", {"id": self.project["id"], "pj_code": app, "task_code": self.code("task", "T30D")}
        )
        # The meeting codes name the label; a Meeting ticket books the variant of its PJCD.
        for code in ("T20D", "T20O"):
            self.s.command("workcode.save", {"id": self.code("task", code), "labels": ["Meeting"]})
        self.s.command(
            "ticket.save", {"id": self.ticket["id"], "labels": ["meeting"], "ticket_type": "translation"}
        )
        self.assertEqual(WC.resolve(snapshot(), entry), (app, self.code("task", "T20D")))
        self.assertIn("(from a label)", WC.default_text(snapshot(), "task", self.ticket["id"]))
        # The ticket's own PJCD comes before the project's, and picks the なし meeting code.
        self.s.command("ticket.save", {"id": self.ticket["id"], "pj_code": office})
        self.assertEqual(WC.resolve(snapshot(), entry), (office, self.code("task", "T20O")))
        self.assertEqual(WC.defaults(snapshot(), self.ticket["id"])["pj_from"], "ticket")
        # A label can name a PJCD too, below the ticket's own.
        self.s.command("workcode.save", {"id": self.code("project", "P100"), "labels": ["client-a"]})
        self.s.command(
            "ticket.save", {"id": self.ticket["id"], "pj_code": "", "labels": ["client-a", "meeting"]}
        )
        self.assertEqual(WC.defaults(snapshot(), self.ticket["id"])["pj_from"], "label")
        self.assertEqual(WC.resolve(snapshot(), entry), (office, self.code("task", "T20O")))
        # Labels are kept in alphabetical order; the first that names a code wins.
        self.s.command("workcode.save", {"id": self.code("task", "T60O"), "labels": ["after-hours"]})
        self.s.command("ticket.save", {"id": self.ticket["id"], "labels": ["meeting", "after-hours"]})
        self.assertEqual(WC.resolve(snapshot(), entry)[1], self.code("task", "T60O"))
        # A ticket's own 業務CD beats its labels, and the session's own codes beat everything.
        self.s.command("ticket.save", {"id": self.ticket["id"], "task_code": self.code("task", "T40D")})
        self.assertEqual(WC.resolve(snapshot(), entry)[1], self.code("task", "T40D"))
        # A removed code's labels book nothing.
        self.s.command("ticket.save", {"id": self.ticket["id"], "task_code": "", "labels": ["after-hours"]})
        self.s.command("workcode.save", {"id": self.code("task", "T60O"), "archived": 1})
        self.assertEqual(WC.resolve(snapshot(), entry)[1], self.code("task", "T10D"))
        for bad in (["x" * 61], "meeting", [""], ["a"] * 21):
            with self.assertRaises(ValueError, msg=bad):
                self.s.command("workcode.save", {"id": self.code("task", "T90"), "labels": bad})
        with self.assertRaisesRegex(ValueError, "from the library"):
            self.s.command("ticket.save", {"id": self.ticket["id"], "pj_code": self.code("task", "T90")})

    def test_v15_profiles_gain_ticket_pjcds_and_code_labels(self):
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db:
            db.execute("ALTER TABLE tickets DROP COLUMN pj_code")
            db.execute("ALTER TABLE work_codes DROP COLUMN labels")
            db.execute("DELETE FROM schema_migrations WHERE version>15")
            db.commit()
        self.s = Store(root)
        self.s.login("owner", "pw")
        self.assertEqual(self.s.read("ticket", self.ticket["id"])["pj_code"], "")
        self.assertEqual(self.s.read("workcode", self.code("task", "T10D"))["labels"], [])
        with closing(sqlite3.connect(root / "timemanager.db")) as db:
            self.assertEqual(
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
            )

    def test_time_codes_only_set_codes(self):
        entry = self.add("", at(2026, 12, 1, 10), at(2026, 12, 1, 11))
        with self.assertRaisesRegex(ValueError, "Only a session's codes"):
            self.s.command("time.codes", {"items": [{"id": entry["id"], "note": "x"}]})
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.s.command("time.codes", {"items": [{"id": "missing", "pj_code": ""}]})
        with self.assertRaisesRegex(ValueError, "from the library"):
            self.s.command(
                "time.codes", {"items": [{"id": entry["id"], "pj_code": self.code("task", "T10D")}]}
            )
        self.s.command(
            "time.codes", {"items": [{"id": entry["id"], "pj_code": self.code("project", "P100")}]}
        )
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], self.code("project", "P100"))
        self.s.command("time.codes", {"items": [{"id": entry["id"], "pj_code": ""}]})
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")

    def test_the_timesheet_rounds_each_day_to_half_hours(self):
        app, office = self.code("project", "P200"), self.code("project", "P100")
        self.s.command(
            "project.save", {"id": self.project["id"], "pj_code": app, "task_code": self.code("task", "T30D")}
        )
        # Monday: 1 h 20 min on the ticket, in two sessions -> 1.5.
        self.add(self.ticket["id"], at(2026, 11, 30, 9), at(2026, 11, 30, 9, 50))
        self.add(self.ticket["id"], at(2026, 11, 30, 13), at(2026, 11, 30, 13, 30))
        # Tuesday 23:00 to Wednesday 01:10: 1 h and 1 h 10 min -> 1.0 and 1.0.
        self.add(self.ticket["id"], at(2026, 12, 1, 23), at(2026, 12, 2, 1, 10))
        # A quarter hour rounds up; less rounds down.
        self.add(self.ticket["id"], at(2026, 12, 3, 9), at(2026, 12, 3, 9, 15))
        self.add(self.ticket["id"], at(2026, 12, 4, 9), at(2026, 12, 4, 9, 14))
        # General work without codes, and booked by hand to P100 / T60O.
        self.add("", at(2026, 11, 30, 15), at(2026, 11, 30, 17))
        self.add(
            "", at(2026, 12, 2, 10), at(2026, 12, 2, 12), pj_code=office, task_code=self.code("task", "T60O")
        )
        # Outside the week, and a removed session, are left out.
        self.add(self.ticket["id"], at(2026, 12, 6, 10), at(2026, 12, 6, 11))
        gone = self.add(self.ticket["id"], at(2026, 12, 1, 10), at(2026, 12, 1, 12))
        self.s.command("time.remove", {"ids": [gone["id"]]})
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, at(2026, 12, 7, 12))
        self.assertEqual([d["weekday"] for d in sheet["days"]], list("日月火水木金土"))
        codes = [(r["pj"] and r["pj"]["code"], r["task"] and r["task"]["code"]) for r in sheet["rows"]]
        self.assertEqual(codes, [("P100", "T60O"), ("P200", "T30D"), (None, None)])
        ticket_row = sheet["rows"][1]
        self.assertEqual(ticket_row["hours"], [0, 1.5, 1.0, 1.0, 0.5, 0, 0])
        self.assertEqual(ticket_row["total"], 4.0)
        self.assertEqual(sheet["rows"][2]["hours"][1], 2.0)
        self.assertEqual(sheet["missing"], 1)
        self.assertEqual(sheet["day_totals"], [0, 3.5, 1.0, 3.0, 0.5, 0, 0])
        self.assertEqual(sheet["total"], 8.0)
        self.assertEqual([r["number"] for r in sheet["rows"]], [1, 2, 3])
        text = WC.tsv(sheet).splitlines()
        self.assertEqual(
            text[0].split("\t")[:6] + text[0].split("\t")[-1:],
            ["No", "PJCD", "PJ名", "業務CD", "業務内容", "11/29(日)", "合計時間"],
        )
        self.assertEqual(
            text[2].split("\t"),
            [
                "2",
                "P200",
                "Sample app",
                "T30D",
                "Coordination",
                "",
                "1.5",
                "1.0",
                "1.0",
                "0.5",
                "",
                "",
                "4.0",
            ],
        )
        self.assertIn("コード未設定", text[3])
        self.assertEqual(text[-1].split("\t")[-1], "8.0")
        path = xlsx.write(BASE / (uuid.uuid4().hex + ".xlsx"), [WC.xlsx_sheet(sheet)], freeze_from=0)
        with zipfile.ZipFile(path) as archive:
            content = archive.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("Sample app", content)
            self.assertIn("<v>4.0</v>", content)
            self.assertIn("工数 2026-11-29", archive.read("xl/workbook.xml").decode())

    def test_general_work_fills_each_worked_day_to_its_hours(self):
        # 09:30-18:00 with an hour's break is 7.5 h, Monday to Friday.
        day = {"start": "09:30", "end": "18:00", "breaks": [["11:30", "12:30"]]}
        self.s.command("schedule.save", {"enabled": 1, "days": [None] + [day] * 5 + [None]})
        meeting = self.s.command(
            "ticket.save",
            {
                "project_id": self.project["id"],
                "title": "Weekly meeting",
                "pj_code": self.code("project", "P200"),
                "task_code": self.code("task", "T20D"),
            },
        )

        def clocked(day, start, end, late=0):
            self.s.command(
                "workday.save",
                {"id": day.isoformat(), "date": day.isoformat(), "spans": [[start, end]], "late": late},
            )

        # Monday: clocked in, nothing tracked.
        clocked(date(2026, 11, 30), at(2026, 11, 30, 9, 30), at(2026, 11, 30, 18))
        # Tuesday: General work tracked 10:00-18:00 straight through a one-hour meeting.
        self.add("", at(2026, 12, 1, 10), at(2026, 12, 1, 18))
        self.add(meeting["id"], at(2026, 12, 1, 11), at(2026, 12, 1, 12))
        # Wednesday: worked late (残業) to 20:00, 9.5 h after the break.
        clocked(date(2026, 12, 2), at(2026, 12, 2, 9, 30), at(2026, 12, 2, 20), late=1)
        # Thursday: 8.5 h of meetings, more than the day. Friday: nothing at all.
        self.add(meeting["id"], at(2026, 12, 3, 9), at(2026, 12, 3, 17, 30))
        # Saturday, a day off: clocked in for two hours.
        clocked(date(2026, 12, 5), at(2026, 12, 5, 10), at(2026, 12, 5, 12))
        after = at(2026, 12, 6, 12)
        # Without General work codes nothing is filled.
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, after)
        self.assertFalse([r for r in sheet["rows"] if r["fill"]])
        self.assertEqual(sheet["day_totals"], [0, 0, 9.0, 0, 8.5, 0, 0])
        self.s.settings(
            {"generalPjCode": self.code("project", "P100"), "generalTaskCode": self.code("task", "T60O")}
        )
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, after)
        filled = [r for r in sheet["rows"] if r["fill"]]
        self.assertEqual(len(filled), 1)
        self.assertEqual((filled[0]["pj"]["code"], filled[0]["task"]["code"]), ("P100", "T60O"))
        self.assertEqual(filled[0]["hours"], [0, 7.5, 6.5, 9.5, 0, 0, 2.0])
        self.assertEqual(sheet["fill"], [0, 7.5, 7.5, 9.5, 7.5, 0, 2.0])
        self.assertEqual(sheet["day_totals"], [0, 7.5, 7.5, 9.5, 8.5, 0, 2.0])
        # Tracked time stays what was tracked.
        self.assertEqual(sheet["ms"], (8 + 1 + 8.5) * 3600_000)
        # Days still to come are not filled; the day under way is.
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, at(2026, 12, 1, 12))
        self.assertEqual(sheet["fill"], [0, 7.5, 7.5, 0, 0, 0, 0])
        # Switched off, the row shows the General work tracked.
        self.s.settings({"timesheetFill": False})
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, after)
        self.assertEqual(sheet["day_totals"], [0, 0, 9.0, 0, 8.5, 0, 0])
        with self.assertRaisesRegex(ValueError, "timesheet switch"):
            self.s.settings({"timesheetFill": "yes"})

    def test_the_running_timer_counts_on_the_sheet(self):
        with patch("dayframe.data.store.time.time", return_value=at(2026, 12, 1, 9) / 1000):
            self.s.command("timer.action", {"action": "start", "ticket_id": self.ticket["id"]})
        # 1 h 40 min so far is 1.5; 1 h 50 min is 2.0.
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, at(2026, 12, 1, 10, 40))
        self.assertEqual(sheet["rows"][0]["hours"][2], 1.5)
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, at(2026, 12, 1, 10, 50))
        self.assertEqual(sheet["rows"][0]["hours"][2], 2.0)
        self.assertEqual(sheet["rows"][0]["entries"], ["running"])

    def test_v12_profiles_gain_the_code_library(self):
        root = self.s.root
        entry = self.add(self.ticket["id"], at(2026, 12, 1, 10), at(2026, 12, 1, 11))
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db:
            db.execute("DROP TABLE work_codes")
            for table, field in (
                ("projects", "pj_code"),
                ("projects", "task_code"),
                ("tickets", "task_code"),
                ("time_entries", "pj_code"),
                ("time_entries", "task_code"),
            ):
                db.execute("ALTER TABLE " + table + " DROP COLUMN " + field)
            db.execute("ALTER TABLE tickets DROP COLUMN pj_code")
            db.execute("DELETE FROM schema_migrations WHERE version>12")
            db.commit()
        self.s = Store(root)
        self.s.login("owner", "pw")
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")
        self.assertEqual(self.s.list("workcode"), [])
        with closing(sqlite3.connect(root / "timemanager.db")) as db:
            self.assertEqual(
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
            )

    def test_validation_rules_are_shared_with_the_hub(self):
        D.validate("workcode", {"code_type": "project", "code": "P200", "name": "x", "variant": "dev"})
        with self.assertRaises(ValueError):
            D.validate("entry", {"pj_code": "x" * 121})
        self.assertIn("work_codes", __import__("dayframe.data.store", fromlist=["x"]).WORKSPACE_TABLES)


class AssistantTests(LibraryMixin, unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.ids = add_library(self.s)
        self.project = self.s.command("project.save", {"name": "Sample", "project_key": "SMP"})
        self.ticket = self.s.command(
            "ticket.save", {"project_id": self.project["id"], "title": "Script", "ticket_type": "translation"}
        )
        self.entry = self.s.command(
            "time.add",
            {"ticket_id": self.ticket["id"], "start_at": at(2026, 12, 1, 9), "end_at": at(2026, 12, 1, 11)},
        )

    def tearDown(self):
        self.s.close()

    def context(self):
        from dayframe.integrations import assistant as A

        return A.Context(self.s.snapshot(), at(2026, 12, 7, 14))

    def apply(self, ctx):
        from dayframe.integrations import assistant as A

        for proposal in ctx.proposals:
            before = self.s.read(proposal["kind"], proposal["record_id"])
            self.s.command(proposal["method"], proposal["payload"])
            after = self.s.read(proposal["kind"], proposal["record_id"])
            proposal["undo"] = A.undo_plan(proposal, before, after)
        return ctx.proposals

    def test_the_assistant_reads_codes_and_the_timesheet(self):
        from dayframe.integrations import assistant as A

        ctx = self.context()
        codes = A.run_tool(ctx, "work_codes", {"search": "translation"})
        self.assertEqual({c["code"] for c in codes["codes"]}, {"T10D", "T10O"})
        self.assertEqual(codes["project_defaults"][0]["pj_code"], "not set")
        sheet = A.run_tool(ctx, "timesheet", {"week_of": "2026-12-01"})
        self.assertEqual(sheet["week_start"], "2026-11-29")
        self.assertEqual(sheet["total_hours"], 2.0)
        # Without a PJCD the Translation kind books the code for either classification (T10D first).
        self.assertEqual(sheet["rows"][0]["pj_code"], "missing")
        self.assertEqual(sheet["rows"][0]["sessions"], [self.entry["id"]])
        self.assertEqual(
            A.activity_line("timesheet", {}, sheet), "Read the timesheet for the week of 2026-11-29"
        )

    def test_the_assistant_books_sessions_and_sets_defaults_with_undo(self):
        from dayframe.integrations import assistant as A

        ctx = self.context()
        A.run_tool(ctx, "set_default_codes", {"project": "SMP", "pj_code": "P200"})
        out = A.run_tool(ctx, "book_sessions", {"sessions": [self.entry["id"]], "task_code": "T50O"})
        self.assertIn("業務CD T50O  移動・出張", out["proposed"])
        self.assertIn(
            "error", A.run_tool(ctx, "book_sessions", {"sessions": [self.entry["id"]], "task_code": "x"})
        )
        self.assertIn("error", A.run_tool(ctx, "set_default_codes", {"ticket": "SMP", "pj_code": "P100"}))
        applied = self.apply(ctx)
        self.assertEqual(self.s.read("project", self.project["id"])["pj_code"], self.code("project", "P200"))
        self.assertEqual(self.s.read("entry", self.entry["id"])["task_code"], self.code("task", "T50O"))
        undo = applied[1]["undo"]
        self.s.command(undo["method"], undo["payload"])
        self.assertEqual(self.s.read("entry", self.entry["id"])["task_code"], "")
        # update_session takes codes too, and "default" clears them.
        ctx = self.context()
        A.run_tool(ctx, "update_session", {"session": self.entry["id"], "pj_code": "P100"})
        self.assertIn("PJCD P100", ctx.proposals[0]["summary"])
        self.apply(ctx)
        ctx = self.context()
        A.run_tool(ctx, "update_session", {"session": self.entry["id"], "pj_code": "default"})
        self.assertIn("PJCD the default", ctx.proposals[0]["summary"])

    def test_the_assistant_adds_edits_and_removes_codes(self):
        from dayframe.integrations import assistant as A

        ctx = self.context()
        self.assertIn(
            "error", A.run_tool(ctx, "save_work_code", {"type": "業務CD", "code": "T10D", "name": "x"})
        )
        self.assertIn("error", A.run_tool(ctx, "save_work_code", {"code": "1", "name": "x"}))
        out = A.run_tool(
            ctx,
            "save_work_code",
            {"type": "PJCD", "code": "P300", "name": "Second app", "classification": "開発"},
        )
        self.assertEqual(out["proposed"], "Add PJCD P300  Second app")
        A.run_tool(ctx, "save_work_code", {"existing": "T50O", "when_to_use": "Travel days"})
        A.run_tool(ctx, "remove_work_code", {"code": "T91"})
        applied = self.apply(ctx)
        added = self.s.read("workcode", applied[0]["record_id"])
        self.assertEqual((added["code_type"], added["variant"]), ("project", "dev"))
        self.assertEqual(self.s.read("workcode", self.code("task", "T50O"))["note"], "Travel days")
        self.assertEqual(self.s.read("workcode", self.code("task", "T91"))["archived"], 1)
        undo = applied[0]["undo"]
        self.assertEqual(undo["payload"], {"id": added["id"], "archived": 1})

    def test_the_assistant_sets_label_codes_and_ticket_pjcds_and_sees_them_on_tickets(self):
        from dayframe.integrations import assistant as A

        ctx = self.context()
        out = A.run_tool(ctx, "save_work_code", {"existing": "T20O", "labels": ["meeting", " Meeting ", ""]})
        self.assertIn("labels", out["proposed"])
        key = ctx.key(self.ticket)
        A.run_tool(ctx, "set_default_codes", {"ticket": key, "pj_code": "P100"})
        self.apply(ctx)
        self.assertEqual(self.s.read("workcode", self.code("task", "T20O"))["labels"], ["meeting"])
        self.assertEqual(self.s.read("ticket", self.ticket["id"])["pj_code"], self.code("project", "P100"))
        self.s.command("ticket.save", {"id": self.ticket["id"], "labels": ["meeting"]})
        ctx = self.context()
        found = A.run_tool(ctx, "work_codes", {"search": "meeting"})
        self.assertIn("meeting", next(c for c in found["codes"] if c["code"] == "T20O")["booked_by_labels"])
        details = A.run_tool(ctx, "get_ticket", {"ticket": key})
        self.assertEqual(
            details["timesheet_codes"],
            {"pj_code": "P100  Office work (from the ticket)", "task_code": "T20O  Meetings (from a label)"},
        )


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

    def test_codes_and_booked_sessions_reach_the_other_device(self):
        ids = add_library(self.a)
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(len(self.b.list("workcode")), len(LIBRARY))
        self.a.command("workcode.save", {"id": ids["task", "T10D"], "name": "翻訳"})
        project = self.a.command("project.save", {"name": "Sample", "pj_code": ids["project", "P200"]})
        entry = self.a.command(
            "time.add", {"ticket_id": "", "start_at": at(2026, 12, 1, 9), "end_at": at(2026, 12, 1, 10)}
        )
        self.a.command("time.codes", {"items": [{"id": entry["id"], "task_code": ids["task", "T60O"]}]})
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.snapshot()["conflicts"], [])
        self.assertEqual(self.b.read("workcode", ids["task", "T10D"])["name"], "翻訳")
        self.assertEqual(self.b.read("project", project["id"])["pj_code"], ids["project", "P200"])
        self.assertEqual(self.b.read("entry", entry["id"])["task_code"], ids["task", "T60O"])
        # Schema 16: a ticket's own PJCD and the labels a code books sync too.
        ticket = self.a.command(
            "ticket.save", {"project_id": project["id"], "title": "Weekly sync", "labels": ["meeting"]}
        )
        self.a.command("ticket.save", {"id": ticket["id"], "pj_code": ids["project", "P100"]})
        self.a.command("workcode.save", {"id": ids["task", "T20O"], "labels": ["meeting"]})
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.snapshot()["conflicts"], [])
        self.assertEqual(self.b.read("ticket", ticket["id"])["pj_code"], ids["project", "P100"])
        self.assertEqual(self.b.read("workcode", ids["task", "T20O"])["labels"], ["meeting"])
        self.assertEqual(WC.defaults(self.b.snapshot(), ticket["id"])["task"], ids["task", "T20O"])


class WindowTests(LibraryMixin, unittest.TestCase):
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
        self.ids = add_library(self.s)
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

    def visible(self, kind, name):
        return [w for w in self.w.findChildren(kind, name) if w.isVisible()]

    def test_signing_in_and_syncing_add_no_codes(self):
        from dayframe.ui.window import DayFrame

        store = Store(self.root / "fresh")
        store.register("owner", "pw")
        window = DayFrame(store)
        try:
            self.assertEqual(window.data["workcode"], [])
            window.signed_in()
            window.sync_finished({"connected": True, "error": None}, quiet=True)
            self.assertEqual(store.list("workcode"), [])
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
            store.close()

    def test_the_timesheet_says_how_days_are_filled(self):
        from PySide6.QtWidgets import QCheckBox, QLabel

        self.w.open_time_view("Timesheet")
        self.settle()
        (switch,) = self.visible(QCheckBox, "timesheetFill")
        self.assertTrue(switch.isChecked())
        self.assertFalse(self.visible(QLabel, "timesheetFillNote"))
        self.w.set_general_codes(self.code("project", "P100"), self.code("task", "T60O"))
        self.w.refresh()
        self.settle()
        (note,) = self.visible(QLabel, "timesheetFillNote")
        self.assertIn("P100 · T60O fills each worked day", note.text())
        (switch,) = self.visible(QCheckBox, "timesheetFill")
        switch.setChecked(False)
        self.settle()
        self.assertFalse(self.s.settings()["timesheetFill"])
        self.assertFalse(self.visible(QLabel, "timesheetFillNote"))

    def test_the_timesheet_view_sets_codes_with_undo(self):
        from PySide6.QtWidgets import QTableWidget

        from dayframe.ui.views.workcodes import TimesheetTable

        now = int(time.time() * 1000)
        ticket = self.w.data["ticket"][0]
        entry = self.w.execute(
            "time.add", {"ticket_id": ticket["id"], "start_at": now - 7200_000, "end_at": now - 3600_000}
        )
        self.w.open_time_view("Timesheet")
        self.settle()
        (table,) = self.visible(TimesheetTable, "timesheet")
        self.assertGreaterEqual(table.rowCount(), 2)
        self.assertEqual(table.item(table.rowCount() - 1, 0).text(), "合計時間")
        r = next(i for i, row in enumerate(table.rows) if entry["id"] in row["entries"])
        table.selectRow(r)
        self.settle()
        (sessions,) = self.visible(QTableWidget, "timesheetSessions")
        self.assertGreaterEqual(sessions.rowCount(), 1)
        app, task = self.code("project", "P200"), self.code("task", "T50O")
        self.assertTrue(self.w.apply_session_codes(self.w.row_entries([table.rows[r]]), app, task))
        self.assertEqual(self.s.read("entry", entry["id"])["task_code"], task)
        self.w.undo()
        self.assertEqual(self.s.read("entry", entry["id"])["task_code"], "")
        # The dialog keeps codes that differ ("mixed") unless one is chosen.
        from dayframe.ui.widgets import FormDialog
        from PySide6.QtWidgets import QDialog

        other = self.w.execute(
            "time.add", {"ticket_id": "", "start_at": now - 600_000, "end_at": now - 60_000}
        )
        self.w.execute("time.codes", {"items": [{"id": other["id"], "pj_code": app}]})
        entries = [self.s.read("entry", entry["id"]), self.s.read("entry", other["id"])]

        def accept(dialog):
            self.assertIsNone(dialog.pj_field.value)
            dialog.task_field.set_value(task)
            return QDialog.Accepted

        with patch.object(FormDialog, "exec", new=accept):
            self.assertTrue(self.w.set_session_codes(entries))
        self.assertEqual(self.s.read("entry", other["id"])["pj_code"], app)
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")
        self.assertEqual({self.s.read("entry", e["id"])["task_code"] for e in entries}, {task})
        # Copy and export.
        self.w.copy_timesheet()
        from PySide6.QtWidgets import QApplication

        self.assertTrue(QApplication.clipboard().text().startswith("No\tPJCD\tPJ名"))
        target = self.root / "sheet.xlsx"
        with patch(
            "dayframe.ui.window.workcodes.QFileDialog.getSaveFileName", return_value=(str(target), "")
        ):
            self.assertEqual(self.w.export_timesheet(), str(target))
        self.assertTrue(zipfile.is_zipfile(target))

    def test_the_library_adds_edits_and_removes_codes(self):
        from PySide6.QtWidgets import QDialog

        from dayframe.ui.views.workcodes import CodeEditDialog, CodeLibraryDialog, CodePicker

        library = CodeLibraryDialog(self.w, "task")
        table = library.pages["task"]["table"]
        self.assertEqual(table.rowCount(), len(WC.codes(self.w.data, "task")))

        def fill(dialog):
            dialog.code.setText("T70D")
            dialog.name.setText("ローカライズ")
            dialog.work.setCurrentText("Localization")
            dialog.variant.setCurrentIndex(dialog.variant.findData("dev"))
            return QDialog.Accepted

        with patch.object(CodeEditDialog, "exec", new=fill):
            self.assertTrue(library.add("task"))
        added = next(c for c in self.s.list("workcode") if c["code"] == "T70D")
        self.assertEqual((added["variant"], added["work_type"]), ("dev", "Localization"))
        table.select_id(added["id"])
        self.assertTrue(library.remove("task"))
        self.assertEqual(self.s.read("workcode", added["id"])["archived"], 1)
        self.w.undo()
        self.assertEqual(self.s.read("workcode", added["id"])["archived"], 0)
        library.reload()
        library.pages["task"]["search"].setText("移動")
        self.assertEqual([WC.all_codes(self.w.data)[i]["code"] for i in table.ids], ["T50D", "T50O"])
        # Project defaults save from the defaults tab.
        project = self.w.data["project"][0]
        pj, task = library.project_fields[project["id"]]
        pj.set_value(self.code("project", "P100"))
        self.assertEqual(self.s.read("project", project["id"])["pj_code"], self.code("project", "P100"))
        self.w.undo()
        self.assertEqual(self.s.read("project", project["id"])["pj_code"], "")
        library.general[0].set_value(self.code("project", "P100"))
        self.assertEqual(self.s.settings()["generalPjCode"], self.code("project", "P100"))
        library.close()
        # The picker searches, filters 開発/なし and returns the chosen id.
        picker = CodePicker(self.w, "task", "", "Default", True, "other")
        self.assertTrue(
            all(WC.all_codes(self.w.data)[i]["variant"] in ("other", "") for i in picker.table.ids if i)
        )
        picker.search.setText("translation")
        self.assertEqual([WC.all_codes(self.w.data)[i]["code"] for i in picker.table.ids], ["T10O"])
        picker.choose()
        self.assertEqual(picker.value, self.code("task", "T10O"))

    def test_session_and_ticket_editors_carry_codes(self):
        from PySide6.QtWidgets import QDialog

        from dayframe.ui.ticket_editor import TicketEditor
        from dayframe.ui.widgets import FormDialog

        ticket = self.w.data["ticket"][0]
        editor = TicketEditor(self.w, ticket)
        self.assertEqual(editor.task_code.value, "")
        editor.task_code.set_value(self.code("task", "T20D"))
        self.assertEqual(editor.payload(), {"task_code": self.code("task", "T20D")})
        self.w.execute("ticket.save", {"id": ticket["id"], **editor.payload()})
        editor.deleteLater()
        self.settle()
        now = int(time.time() * 1000)
        entry = self.w.execute(
            "time.add", {"ticket_id": ticket["id"], "start_at": now - 3600_000, "end_at": now - 60_000}
        )

        def accept(dialog):
            pj, task = dialog.code_fields
            self.assertIn("T20D", task.text())
            pj.set_value(self.code("project", "P200"))
            return QDialog.Accepted

        with patch.object(FormDialog, "exec", new=accept):
            self.assertTrue(self.w.manual_time(self.s.read("entry", entry["id"])))
        saved = self.s.read("entry", entry["id"])
        self.assertEqual((saved["pj_code"], saved["task_code"]), (self.code("project", "P200"), ""))
        self.w.undo()
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")

    def test_ticket_pjcd_label_codes_in_the_editors_and_on_the_ticket_page(self):
        from PySide6.QtWidgets import QLabel

        from dayframe.ui.ticket_editor import TicketEditor
        from dayframe.ui.views.workcodes import CodeEditDialog

        dialog = CodeEditDialog(self.w, WC.TASK, self.s.read("workcode", self.code("task", "T20D")))
        dialog.labels.setText("meeting, standup")
        self.assertEqual(dialog.payload()["labels"], ["meeting", "standup"])
        self.w.save_work_code({"id": self.code("task", "T20D"), **dialog.payload()})
        dialog.deleteLater()
        ticket = self.w.data["ticket"][0]
        self.w.execute("ticket.save", {"id": ticket["id"], "labels": ["standup"], "task_code": ""})
        ticket = self.w.find_ticket(ticket["id"])
        editor = TicketEditor(self.w, ticket)
        self.assertIn("from a label", editor.task_code.text())
        editor.pj_code.set_value(self.code("project", "P200"))
        self.assertEqual(editor.payload(), {"pj_code": self.code("project", "P200")})
        self.w.execute("ticket.save", {"id": ticket["id"], **editor.payload()})
        editor.deleteLater()
        self.w.open_ticket_details(ticket["id"])
        self.settle()
        texts = [w.text() for w in self.w.findChildren(QLabel) if w.isVisible()]
        self.assertIn("P200  Sample app", texts)
        self.assertIn("T20D  Meetings  (from a label)", texts)


if __name__ == "__main__":
    unittest.main()
