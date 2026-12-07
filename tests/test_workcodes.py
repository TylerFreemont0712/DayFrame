"""Work codes (D-098): the PJCD and 業務CD library, which codes a session books, and the
Timesheet laid out like the company sheet."""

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


def seed(code_type, code):
    return WC.seed_id(code_type, code)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.command("workcode.seed")
        self.project = self.s.command("project.save", {"name": "CITRUS", "project_key": "CIT"})
        self.ticket = self.s.command(
            "ticket.save", {"project_id": self.project["id"], "title": "Spec review"}
        )

    def tearDown(self):
        self.s.close()

    def add(self, ticket_id, start, end, **codes):
        return self.s.command("time.add", {"ticket_id": ticket_id, "start_at": start, "end_at": end, **codes})

    def test_the_starter_codes_are_the_owners_list(self):
        codes = {c["code"]: c for c in self.s.list("workcode")}
        for code in ("669B", "6699", "653B", "6539", "659B", "6599", "663B", "6639", "693B", "6939"):
            self.assertIn(code, codes)
        for code in ("675B", "6759", "677B", "6779", "671B", "6719", "673B", "6739"):
            self.assertIn(code, codes)
        for code in ("6999", "6649", "6959", "6119", "6139", "6159", "6189", "1908", "3860202"):
            self.assertIn(code, codes)
        self.assertEqual(codes["6939"]["name"], "移動・出張")
        self.assertEqual(codes["6959"]["name"], "社外研修・社内研修")
        self.assertEqual(codes["3860202"]["code_type"], "project")
        self.assertEqual(codes["3860202"]["name"], "第一：CITRUS［マルチPF］")
        self.assertEqual((codes["669B"]["variant"], codes["6699"]["variant"]), ("dev", "other"))
        self.assertEqual(codes["669B"]["work_type"], codes["6699"]["work_type"])
        # Seeding again adds nothing, and never brings back a removed starter code.
        self.s.command("workcode.save", {"id": seed("task", "6119"), "archived": 1})
        self.s.command("workcode.save", {"id": seed("task", "669B"), "name": "翻訳"})
        self.assertEqual(self.s.command("workcode.seed"), [])
        self.assertEqual(self.s.read("workcode", seed("task", "6119"))["archived"], 1)
        self.assertEqual(self.s.read("workcode", seed("task", "669B"))["name"], "翻訳")

    def test_codes_are_checked(self):
        with self.assertRaisesRegex(ValueError, "already has the code 669B"):
            self.s.command("workcode.save", {"code_type": "task", "code": "669b", "name": "Copy"})
        # The same code may be a PJCD and a 業務CD, and a removed code frees its number.
        self.s.command("workcode.save", {"code_type": "project", "code": "669B", "name": "Project 669B"})
        self.s.command("workcode.save", {"id": seed("task", "6699"), "archived": 1})
        again = self.s.command("workcode.save", {"code_type": "task", "code": "6699", "name": "翻訳（なし）"})
        with self.assertRaisesRegex(ValueError, "already has"):
            self.s.command("workcode.save", {"id": seed("task", "6699"), "archived": 0})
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
            self.s.command("project.save", {"id": self.project["id"], "pj_code": seed("task", "669B")})
        with self.assertRaisesRegex(ValueError, "from the library"):
            self.s.command("ticket.save", {"id": self.ticket["id"], "task_code": "nope"})

    def test_sessions_book_their_own_then_ticket_kind_and_project_codes(self):
        snapshot = lambda: self.s.snapshot()  # noqa: E731
        entry = self.add(self.ticket["id"], at(2026, 12, 1, 10), at(2026, 12, 1, 11))
        self.assertEqual(WC.resolve(snapshot(), entry), ("", ""))
        citrus = seed("project", "3860202")
        self.s.command(
            "project.save", {"id": self.project["id"], "pj_code": citrus, "task_code": seed("task", "663B")}
        )
        self.assertEqual(WC.resolve(snapshot(), entry), (citrus, seed("task", "663B")))
        # A translation ticket books Translation in the PJCD's classification: 開発 -> 669B.
        self.s.command("ticket.save", {"id": self.ticket["id"], "ticket_type": "translation"})
        self.assertEqual(WC.resolve(snapshot(), entry), (citrus, seed("task", "669B")))
        self.assertIn("ticket's kind", WC.default_text(snapshot(), "task", self.ticket["id"]))
        # Booked to a なし PJCD, the same ticket books 6699.
        other = {**entry, "pj_code": seed("project", "1908")}
        self.assertEqual(WC.resolve(snapshot(), other), (seed("project", "1908"), seed("task", "6699")))
        # The ticket's own 業務CD comes before its kind, and the session's own codes before all.
        self.s.command("ticket.save", {"id": self.ticket["id"], "task_code": seed("task", "675B")})
        self.assertEqual(WC.resolve(snapshot(), entry), (citrus, seed("task", "675B")))
        self.s.command("time.codes", {"items": [{"id": entry["id"], "task_code": seed("task", "653B")}]})
        entry = self.s.read("entry", entry["id"])
        self.assertEqual(WC.resolve(snapshot(), entry), (citrus, seed("task", "653B")))
        self.assertEqual(WC.explain(snapshot(), entry), "PJCD: the project · 業務CD: the session")
        # General work books this device's General work codes.
        general = self.add("", at(2026, 12, 1, 14), at(2026, 12, 1, 15))
        self.assertEqual(WC.resolve(snapshot(), general), ("", ""))
        self.s.settings({"generalPjCode": seed("project", "1908"), "generalTaskCode": seed("task", "6999")})
        self.assertEqual(WC.resolve(snapshot(), general), (seed("project", "1908"), seed("task", "6999")))
        # A removed code still labels what was booked to it.
        self.s.command("workcode.save", {"id": seed("task", "653B"), "archived": 1})
        self.assertEqual(WC.resolve(snapshot(), entry)[1], seed("task", "653B"))
        self.assertIn("(removed)", WC.label(WC.all_codes(snapshot())[seed("task", "653B")]))

    def test_time_codes_only_set_codes(self):
        entry = self.add("", at(2026, 12, 1, 10), at(2026, 12, 1, 11))
        with self.assertRaisesRegex(ValueError, "Only a session's codes"):
            self.s.command("time.codes", {"items": [{"id": entry["id"], "note": "x"}]})
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.s.command("time.codes", {"items": [{"id": "missing", "pj_code": ""}]})
        with self.assertRaisesRegex(ValueError, "from the library"):
            self.s.command("time.codes", {"items": [{"id": entry["id"], "pj_code": seed("task", "669B")}]})
        self.s.command("time.codes", {"items": [{"id": entry["id"], "pj_code": seed("project", "1908")}]})
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], seed("project", "1908"))
        self.s.command("time.codes", {"items": [{"id": entry["id"], "pj_code": ""}]})
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")

    def test_the_timesheet_rounds_each_day_to_half_hours(self):
        citrus, general = seed("project", "3860202"), seed("project", "1908")
        self.s.command(
            "project.save", {"id": self.project["id"], "pj_code": citrus, "task_code": seed("task", "663B")}
        )
        # Monday: 1 h 20 min on the ticket, in two sessions -> 1.5.
        self.add(self.ticket["id"], at(2026, 11, 30, 9), at(2026, 11, 30, 9, 50))
        self.add(self.ticket["id"], at(2026, 11, 30, 13), at(2026, 11, 30, 13, 30))
        # Tuesday 23:00 to Wednesday 01:10: 1 h and 1 h 10 min -> 1.0 and 1.0.
        self.add(self.ticket["id"], at(2026, 12, 1, 23), at(2026, 12, 2, 1, 10))
        # A quarter hour rounds up; less rounds down.
        self.add(self.ticket["id"], at(2026, 12, 3, 9), at(2026, 12, 3, 9, 15))
        self.add(self.ticket["id"], at(2026, 12, 4, 9), at(2026, 12, 4, 9, 14))
        # General work without codes, and booked by hand to 1908 / 6959.
        self.add("", at(2026, 11, 30, 15), at(2026, 11, 30, 17))
        self.add(
            "", at(2026, 12, 2, 10), at(2026, 12, 2, 12), pj_code=general, task_code=seed("task", "6959")
        )
        # Outside the week, and a removed session, are left out.
        self.add(self.ticket["id"], at(2026, 12, 6, 10), at(2026, 12, 6, 11))
        gone = self.add(self.ticket["id"], at(2026, 12, 1, 10), at(2026, 12, 1, 12))
        self.s.command("time.remove", {"ids": [gone["id"]]})
        sheet = WC.timesheet(self.s.snapshot(), SUNDAY, at(2026, 12, 7, 12))
        self.assertEqual([d["weekday"] for d in sheet["days"]], list("日月火水木金土"))
        codes = [(r["pj"] and r["pj"]["code"], r["task"] and r["task"]["code"]) for r in sheet["rows"]]
        self.assertEqual(codes, [("1908", "6959"), ("3860202", "663B"), (None, None)])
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
                "3860202",
                "第一：CITRUS［マルチPF］",
                "663B",
                "Project coordination",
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
            self.assertIn("第一：CITRUS［マルチPF］", content)
            self.assertIn("<v>4.0</v>", content)
            self.assertIn("工数 2026-11-29", archive.read("xl/workbook.xml").decode())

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
            db.execute("DELETE FROM schema_migrations WHERE version>12")
            db.commit()
        self.s = Store(root)
        self.s.login("owner", "pw")
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")
        self.assertEqual(self.s.list("workcode"), [])
        self.assertEqual(len(self.s.command("workcode.seed")), len(WC.seed_records()))
        with closing(sqlite3.connect(root / "timemanager.db")) as db:
            self.assertEqual(
                db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
            )

    def test_validation_rules_are_shared_with_the_hub(self):
        D.validate("workcode", {"code_type": "project", "code": "3860202", "name": "x", "variant": "dev"})
        with self.assertRaises(ValueError):
            D.validate("entry", {"pj_code": "x" * 121})
        self.assertIn("work_codes", __import__("dayframe.data.store", fromlist=["x"]).WORKSPACE_TABLES)


class AssistantTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.command("workcode.seed")
        self.project = self.s.command("project.save", {"name": "CITRUS", "project_key": "CIT"})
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
        self.assertEqual({c["code"] for c in codes["codes"]}, {"669B", "6699"})
        self.assertEqual(codes["project_defaults"][0]["pj_code"], "not set")
        sheet = A.run_tool(ctx, "timesheet", {"week_of": "2026-12-01"})
        self.assertEqual(sheet["week_start"], "2026-11-29")
        self.assertEqual(sheet["total_hours"], 2.0)
        # Without a PJCD the Translation kind books the code for either classification (669B first).
        self.assertEqual(sheet["rows"][0]["pj_code"], "missing")
        self.assertEqual(sheet["rows"][0]["sessions"], [self.entry["id"]])
        self.assertEqual(
            A.activity_line("timesheet", {}, sheet), "Read the timesheet for the week of 2026-11-29"
        )

    def test_the_assistant_books_sessions_and_sets_defaults_with_undo(self):
        from dayframe.integrations import assistant as A

        ctx = self.context()
        A.run_tool(ctx, "set_default_codes", {"project": "CIT", "pj_code": "3860202"})
        out = A.run_tool(ctx, "book_sessions", {"sessions": [self.entry["id"]], "task_code": "6939"})
        self.assertIn("業務CD 6939  移動・出張", out["proposed"])
        self.assertIn(
            "error", A.run_tool(ctx, "book_sessions", {"sessions": [self.entry["id"]], "task_code": "x"})
        )
        self.assertIn("error", A.run_tool(ctx, "set_default_codes", {"ticket": "CIT", "pj_code": "1908"}))
        applied = self.apply(ctx)
        self.assertEqual(self.s.read("project", self.project["id"])["pj_code"], seed("project", "3860202"))
        self.assertEqual(self.s.read("entry", self.entry["id"])["task_code"], seed("task", "6939"))
        undo = applied[1]["undo"]
        self.s.command(undo["method"], undo["payload"])
        self.assertEqual(self.s.read("entry", self.entry["id"])["task_code"], "")
        # update_session takes codes too, and "default" clears them.
        ctx = self.context()
        A.run_tool(ctx, "update_session", {"session": self.entry["id"], "pj_code": "1908"})
        self.assertIn("PJCD 1908", ctx.proposals[0]["summary"])
        self.apply(ctx)
        ctx = self.context()
        A.run_tool(ctx, "update_session", {"session": self.entry["id"], "pj_code": "default"})
        self.assertIn("PJCD the default", ctx.proposals[0]["summary"])

    def test_the_assistant_adds_edits_and_removes_codes(self):
        from dayframe.integrations import assistant as A

        ctx = self.context()
        self.assertIn(
            "error", A.run_tool(ctx, "save_work_code", {"type": "業務CD", "code": "669B", "name": "x"})
        )
        self.assertIn("error", A.run_tool(ctx, "save_work_code", {"code": "1", "name": "x"}))
        out = A.run_tool(
            ctx,
            "save_work_code",
            {"type": "PJCD", "code": "3860301", "name": "MONAKA", "classification": "開発"},
        )
        self.assertEqual(out["proposed"], "Add PJCD 3860301  MONAKA")
        A.run_tool(ctx, "save_work_code", {"existing": "6939", "when_to_use": "Travel days"})
        A.run_tool(ctx, "remove_work_code", {"code": "6119"})
        applied = self.apply(ctx)
        monaka = self.s.read("workcode", applied[0]["record_id"])
        self.assertEqual((monaka["code_type"], monaka["variant"]), ("project", "dev"))
        self.assertEqual(self.s.read("workcode", seed("task", "6939"))["note"], "Travel days")
        self.assertEqual(self.s.read("workcode", seed("task", "6119"))["archived"], 1)
        undo = applied[0]["undo"]
        self.assertEqual(undo["payload"], {"id": monaka["id"], "archived": 1})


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
        # Both devices add the starter codes before hearing of each other: the same records
        # under the same ids, so they meet without conflicts.
        self.a.command("workcode.seed")
        self.b.command("workcode.seed")
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.snapshot()["conflicts"], [])
        self.a.command("workcode.save", {"id": seed("task", "669B"), "name": "翻訳"})
        project = self.a.command("project.save", {"name": "CITRUS", "pj_code": seed("project", "3860202")})
        entry = self.a.command(
            "time.add", {"ticket_id": "", "start_at": at(2026, 12, 1, 9), "end_at": at(2026, 12, 1, 10)}
        )
        self.a.command("time.codes", {"items": [{"id": entry["id"], "task_code": seed("task", "6959")}]})
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.snapshot()["conflicts"], [])
        self.assertEqual(self.b.read("workcode", seed("task", "669B"))["name"], "翻訳")
        self.assertEqual(self.b.read("project", project["id"])["pj_code"], seed("project", "3860202"))
        self.assertEqual(self.b.read("entry", entry["id"])["task_code"], seed("task", "6959"))
        self.assertEqual(len(self.b.list("workcode")), len(WC.seed_records()))
        # Once a device has the hub's codes, seeding adds nothing to edit over.
        self.assertEqual(self.b.command("workcode.seed"), [])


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

    def visible(self, kind, name):
        return [w for w in self.w.findChildren(kind, name) if w.isVisible()]

    def test_signing_in_adds_the_starter_codes_once(self):
        self.assertEqual(len(self.w.data["workcode"]), len(WC.seed_records()))
        self.w.execute("workcode.save", {"id": seed("task", "6119"), "archived": 1})
        self.w.signed_in()
        self.assertEqual(self.s.read("workcode", seed("task", "6119"))["archived"], 1)

    def test_a_device_set_up_for_sync_waits_for_the_hub(self):
        from dayframe.ui.window import DayFrame

        store = Store(self.root / "synced")
        store.register("owner", "pw")
        store.settings({"syncEnabled": True, "syncUrl": "http://127.0.0.1:1"})
        window = DayFrame(store)
        try:
            self.assertEqual(window.data["workcode"], [])
            window.sync_finished({"connected": False, "error": "offline"}, quiet=True)
            self.assertEqual(store.list("workcode"), [])
            window.sync_finished({"connected": True, "error": None}, quiet=True)
            self.assertEqual(len(store.list("workcode")), len(WC.seed_records()))
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
            store.close()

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
        citrus, task = seed("project", "3860202"), seed("task", "6939")
        self.assertTrue(self.w.apply_session_codes(self.w.row_entries([table.rows[r]]), citrus, task))
        self.assertEqual(self.s.read("entry", entry["id"])["task_code"], task)
        self.w.undo()
        self.assertEqual(self.s.read("entry", entry["id"])["task_code"], "")
        # The dialog keeps codes that differ ("mixed") unless one is chosen.
        from dayframe.ui.widgets import FormDialog
        from PySide6.QtWidgets import QDialog

        other = self.w.execute(
            "time.add", {"ticket_id": "", "start_at": now - 600_000, "end_at": now - 60_000}
        )
        self.w.execute("time.codes", {"items": [{"id": other["id"], "pj_code": citrus}]})
        entries = [self.s.read("entry", entry["id"]), self.s.read("entry", other["id"])]

        def accept(dialog):
            self.assertIsNone(dialog.pj_field.value)
            dialog.task_field.set_value(task)
            return QDialog.Accepted

        with patch.object(FormDialog, "exec", new=accept):
            self.assertTrue(self.w.set_session_codes(entries))
        self.assertEqual(self.s.read("entry", other["id"])["pj_code"], citrus)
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
            dialog.code.setText("681B")
            dialog.name.setText("ローカライズ")
            dialog.work.setCurrentText("Localization")
            dialog.variant.setCurrentIndex(dialog.variant.findData("dev"))
            return QDialog.Accepted

        with patch.object(CodeEditDialog, "exec", new=fill):
            self.assertTrue(library.add("task"))
        added = next(c for c in self.s.list("workcode") if c["code"] == "681B")
        self.assertEqual((added["variant"], added["work_type"]), ("dev", "Localization"))
        table.select_id(added["id"])
        self.assertTrue(library.remove("task"))
        self.assertEqual(self.s.read("workcode", added["id"])["archived"], 1)
        self.w.undo()
        self.assertEqual(self.s.read("workcode", added["id"])["archived"], 0)
        library.reload()
        library.pages["task"]["search"].setText("移動")
        self.assertEqual([WC.all_codes(self.w.data)[i]["code"] for i in table.ids], ["6939", "693B"])
        # Project defaults save from the defaults tab.
        project = self.w.data["project"][0]
        pj, task = library.project_fields[project["id"]]
        pj.set_value(seed("project", "1908"))
        self.assertEqual(self.s.read("project", project["id"])["pj_code"], seed("project", "1908"))
        self.w.undo()
        self.assertEqual(self.s.read("project", project["id"])["pj_code"], "")
        library.general[0].set_value(seed("project", "1908"))
        self.assertEqual(self.s.settings()["generalPjCode"], seed("project", "1908"))
        library.close()
        # The picker searches, filters 開発/なし and returns the chosen id.
        picker = CodePicker(self.w, "task", "", "Default", True, "other")
        self.assertTrue(
            all(WC.all_codes(self.w.data)[i]["variant"] in ("other", "") for i in picker.table.ids if i)
        )
        picker.search.setText("translation")
        self.assertEqual([WC.all_codes(self.w.data)[i]["code"] for i in picker.table.ids], ["6699"])
        picker.choose()
        self.assertEqual(picker.value, seed("task", "6699"))

    def test_session_and_ticket_editors_carry_codes(self):
        from PySide6.QtWidgets import QDialog

        from dayframe.ui.ticket_editor import TicketEditor
        from dayframe.ui.widgets import FormDialog

        ticket = self.w.data["ticket"][0]
        editor = TicketEditor(self.w, ticket)
        self.assertEqual(editor.task_code.value, "")
        editor.task_code.set_value(seed("task", "659B"))
        self.assertEqual(editor.payload(), {"task_code": seed("task", "659B")})
        self.w.execute("ticket.save", {"id": ticket["id"], **editor.payload()})
        editor.deleteLater()
        self.settle()
        now = int(time.time() * 1000)
        entry = self.w.execute(
            "time.add", {"ticket_id": ticket["id"], "start_at": now - 3600_000, "end_at": now - 60_000}
        )

        def accept(dialog):
            pj, task = dialog.code_fields
            self.assertIn("659B", task.text())
            pj.set_value(seed("project", "3860202"))
            return QDialog.Accepted

        with patch.object(FormDialog, "exec", new=accept):
            self.assertTrue(self.w.manual_time(self.s.read("entry", entry["id"])))
        saved = self.s.read("entry", entry["id"])
        self.assertEqual((saved["pj_code"], saved["task_code"]), (seed("project", "3860202"), ""))
        self.w.undo()
        self.assertEqual(self.s.read("entry", entry["id"])["pj_code"], "")


if __name__ == "__main__":
    unittest.main()
