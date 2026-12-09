"""Deleting projects, tickets and events into the Trash: Store rules, sync, the migration,
the window's delete actions and Trash view, and the assistant's delete and restore tools."""

import unittest
import uuid
from pathlib import Path

from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.integrations import assistant as A
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")


class TrashStoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Web", "project_key": "WEB"})
        self.parent = self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Parent"})
        self.child = self.s.command(
            "ticket.save", {"project_id": self.p["id"], "title": "Child", "parent_id": self.parent["id"]}
        )
        self.other = self.s.command(
            "ticket.save",
            {"project_id": self.p["id"], "title": "Other", "dependencies": [self.parent["id"]]},
        )

    def tearDown(self):
        self.s.close()

    def ids(self, kind):
        return {r["id"] for r in self.s.snapshot()[kind] if not r["archived"]}

    def test_a_ticket_goes_to_the_trash_with_its_children_and_comes_back(self):
        block = self.s.command(
            "block.save",
            {
                "ticket_id": self.parent["id"],
                "date": "2026-12-09",
                "start_time": "09:00",
                "end_time": "10:00",
            },
        )
        self.s.command("timer.action", {"action": "start", "ticket_id": self.child["id"]})
        result = self.s.command("trash.delete", {"kind": "ticket", "id": self.parent["id"]})
        self.assertEqual(set(result["tickets"]), {self.parent["id"], self.child["id"]})
        self.assertEqual(self.ids("ticket"), {self.other["id"]})
        snapshot = self.s.snapshot()
        # Deleted tickets stay readable for the time booked to them, but hidden as archived;
        # their work blocks leave the calendar and they no longer block anything.
        self.assertTrue(all(t["archived"] for t in snapshot["ticket"] if t["deleted_at"]))
        self.assertNotIn(block["id"], {b["id"] for b in snapshot["block"]})
        from dayframe.core import ticket_stats as S

        by_id = {t["id"]: t for t in snapshot["ticket"]}
        self.assertFalse(S.is_blocked(by_id[self.other["id"]], by_id))
        # The running timer stopped and kept its session.
        self.assertTrue(any(e["ticket_id"] == self.child["id"] for e in snapshot["entry"]))
        trash = self.s.trash()
        self.assertEqual(
            [(i["kind"], i["id"], i["tickets"]) for i in trash], [("ticket", self.parent["id"], 1)]
        )
        with self.assertRaisesRegex(ValueError, "already in the Trash"):
            self.s.command("trash.delete", {"kind": "ticket", "id": self.parent["id"]})
        self.s.command("trash.restore", {"kind": "ticket", "id": self.parent["id"]})
        self.assertEqual(self.ids("ticket"), {self.parent["id"], self.child["id"], self.other["id"]})
        self.assertIn(block["id"], {b["id"] for b in self.s.snapshot()["block"]})
        self.assertEqual(self.s.trash(), [])

    def test_a_project_takes_its_tickets_and_restores_only_those(self):
        earlier = self.s.command("trash.delete", {"kind": "ticket", "id": self.other["id"]})
        result = self.s.command("trash.delete", {"kind": "project", "id": self.p["id"]})
        self.assertEqual(set(result["tickets"]), {self.parent["id"], self.child["id"]})
        self.assertEqual(self.ids("project"), set())
        self.assertEqual([i["kind"] for i in self.s.trash()], ["project", "ticket"])
        with self.assertRaisesRegex(ValueError, "restore the project first"):
            self.s.command("trash.restore", {"kind": "ticket", "id": earlier["id"]})
        self.s.command("trash.restore", {"kind": "project", "id": self.p["id"]})
        # The ticket deleted on its own earlier stays in the Trash.
        self.assertEqual(self.ids("ticket"), {self.parent["id"], self.child["id"]})
        self.assertEqual([i["id"] for i in self.s.trash()], [self.other["id"]])

    def test_events_and_unknown_kinds(self):
        event = self.s.command(
            "event.save",
            {"title": "Dentist", "date": "2026-12-10", "start_time": "15:00", "end_time": "16:00"},
        )
        self.s.command("trash.delete", {"kind": "event", "id": event["id"]})
        self.assertEqual(self.ids("event"), set())
        self.s.command("trash.purge", {"kind": "event", "id": event["id"]})
        self.assertIsNone(self.s.read("event", event["id"]))
        with self.assertRaisesRegex(ValueError, "Only projects"):
            self.s.command("trash.delete", {"kind": "entry", "id": "x"})
        with self.assertRaisesRegex(ValueError, "Trash first"):
            self.s.command("trash.purge", {"kind": "ticket", "id": self.other["id"]})

    def test_purge_removes_everything_but_keeps_tracked_time(self):
        code = self.s.command("workcode.save", {"code_type": "project", "code": "P1", "name": "Made up"})
        self.s.command("project.save", {"id": self.p["id"], "pj_code": code["id"]})
        post = self.s.command(
            "post.save", {"ticket_id": self.parent["id"], "body": "Note", "author": "owner"}
        )
        self.s.command(
            "time.add",
            {"ticket_id": self.parent["id"], "start_at": 1_000_000, "end_at": 4_600_000, "note": ""},
        )
        self.s.command("trash.delete", {"kind": "project", "id": self.p["id"]})
        self.s.command("trash.purge", {"kind": "project", "id": self.p["id"]})
        for kind, record_id in (
            ("project", self.p["id"]),
            ("ticket", self.parent["id"]),
            ("ticket", self.child["id"]),
            ("post", post["id"]),
        ):
            self.assertIsNone(self.s.read(kind, record_id), kind)
        (entry,) = self.s.list("entry")
        self.assertEqual((entry["ticket_id"], entry["note"], entry["pj_code"]), ("", "Parent", code["id"]))
        self.assertEqual(self.s.trash(), [])

    def test_version_14_profile_migrates_to_15(self):
        root = self.s.root
        self.s.db.execute("DELETE FROM schema_migrations WHERE version>=15")
        self.s.db.execute("ALTER TABLE tickets DROP COLUMN deleted_at")
        self.s.db.execute("ALTER TABLE tickets DROP COLUMN pj_code")
        self.s.db.execute("ALTER TABLE work_codes DROP COLUMN labels")
        self.s.db.commit()
        self.s.close()
        self.s = Store(root)
        self.assertTrue(self.s.restore_session() or self.s.login("owner", "pw"))
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.assertEqual(self.s.read("ticket", self.parent["id"])["deleted_at"], 0)
        self.assertEqual(self.s.read("ticket", self.parent["id"])["title"], "Parent")


class TrashSyncTests(unittest.TestCase):
    def test_a_delete_and_restore_reach_the_other_device(self):
        root = BASE / uuid.uuid4().hex
        hub = Hub(root / "hub", port=0, setup_token="setup").start()
        url = f"http://127.0.0.1:{hub.port}"
        a, b = Store(root / "a"), Store(root / "b")
        try:
            a.register("owner", "pw")
            sa = Sync(a, False)
            sa.publish({"url": url, "password": "pw", "setupToken": "setup"})
            sb = Sync(b, False)
            sb.connect({"url": url, "username": "owner", "password": "pw"}, True)
            p = a.command("project.save", {"name": "P"})
            t = a.command("ticket.save", {"project_id": p["id"], "title": "Work"})
            a.command("trash.delete", {"kind": "project", "id": p["id"]})
            for sync in (sa, sb):
                result = sync.run(force=True)
                self.assertTrue(result["connected"], result["error"])
            self.assertTrue(b.read("ticket", t["id"])["deleted_at"])
            self.assertEqual([i["kind"] for i in b.trash()], ["project"])
            b.command("trash.restore", {"kind": "project", "id": p["id"]})
            for sync in (sb, sa):
                sync.run(force=True)
            self.assertEqual(a.read("ticket", t["id"])["deleted_at"], 0)
        finally:
            a.close()
            b.close()
            hub.close()


class TrashToolTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.t = self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Report"})
        self.key = "WRK-" + self.t["id"][:6].upper()

    def tearDown(self):
        self.s.close()

    def apply(self, p):
        before = self.s.read(p["kind"], p["record_id"])
        self.s.command(p["method"], p["payload"])
        return A.undo_plan(p, before, self.s.read(p["kind"], p["record_id"]))

    def test_delete_restore_and_sections(self):
        ctx = A.Context(self.s.snapshot())
        out = A.run_tool(ctx, "delete", {"kind": "ticket", "id": self.key})
        self.assertIn("Trash", out["proposed"])
        self.assertIsNone(self.s.read("ticket", self.t["id"])["deleted_at"] or None)
        plan = self.apply(ctx.proposals[0])
        self.assertTrue(self.s.read("ticket", self.t["id"])["deleted_at"])
        listed = A.run_tool(A.Context(self.s.snapshot()), "trash", {})
        self.assertEqual(listed["items"][0]["key"], self.key)
        # Undo of an applied delete restores it.
        current = self.s.read(plan["kind"], plan["id"])
        self.assertEqual(A.undo_blocker(plan, current), "")
        self.s.command(plan["method"], plan["payload"])
        self.assertEqual(self.s.read("ticket", self.t["id"])["deleted_at"], 0)
        self.s.command("trash.delete", {"kind": "ticket", "id": self.t["id"]})
        ctx = A.Context(self.s.snapshot())
        A.run_tool(ctx, "restore", {"kind": "ticket", "id": self.key})
        self.apply(ctx.proposals[0])
        self.assertEqual(self.s.read("ticket", self.t["id"])["deleted_at"], 0)
        section = self.s.command("section.save", {"project_id": self.p["id"], "name": "Backlog"})
        ctx = A.Context(self.s.snapshot())
        found = A.run_tool(ctx, "sections", {"project": "WRK"})
        self.assertEqual(found["sections"][0]["name"], "Backlog")
        A.run_tool(ctx, "delete", {"kind": "section", "id": "Backlog", "project": "WRK"})
        self.apply(ctx.proposals[0])
        self.assertEqual(self.s.read("section", section["id"])["archived"], 1)
        ctx = A.Context(self.s.snapshot())
        A.run_tool(ctx, "delete", {"kind": "project", "id": "WRK"})
        self.assertIn("1 tickets", ctx.proposals[0]["summary"])
        self.assertIn("error", A.run_tool(ctx, "delete", {"kind": "entry", "id": "x"}))


class TrashUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Web", "project_key": "WEB"})
        self.t = self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Delete me"})
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.app.processEvents()

    def tearDown(self):
        from PySide6.QtCore import QEvent

        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def test_delete_with_undo_and_the_trash_view(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QTableWidget

        self.w.navigate("Projects")
        self.w.select_ticket(self.t["id"])
        with patch("dayframe.ui.window.trash.confirm", return_value=False):
            self.assertIsNone(self.w.delete_ticket(self.w.find_ticket(self.t["id"])))
        self.assertEqual(self.s.read("ticket", self.t["id"])["deleted_at"], 0)
        with patch("dayframe.ui.window.trash.confirm", return_value=True):
            self.w.delete_ticket(self.w.find_ticket(self.t["id"]))
        self.app.processEvents()
        self.assertTrue(self.s.read("ticket", self.t["id"])["deleted_at"])
        self.assertIsNone(self.w.selected)
        self.w.undo()
        self.assertEqual(self.s.read("ticket", self.t["id"])["deleted_at"], 0)
        with patch("dayframe.ui.window.trash.confirm", return_value=True):
            self.w.delete_project(self.p["id"])
        self.app.processEvents()
        self.w.navigate("Tickets")
        self.w.change_tickets_view("Trash")
        self.app.processEvents()
        table = next(t for t in self.w.workspace.findChildren(QTableWidget) if t.accessibleName() == "Trash")
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual(table.item(0, 0).text(), "Project")
        table.cellDoubleClicked.emit(0, 0)
        self.app.processEvents()
        self.assertEqual(self.s.read("project", self.p["id"])["deleted_at"], 0)
        self.assertEqual(self.s.read("ticket", self.t["id"])["deleted_at"], 0)

    def test_delete_permanently_asks_and_cannot_be_undone(self):
        from unittest.mock import patch

        self.s.command("trash.delete", {"kind": "ticket", "id": self.t["id"]})
        self.w.refresh()
        (item,) = self.s.trash()
        with patch("dayframe.ui.window.trash.confirm", return_value=True):
            self.w.purge_record(item)
        self.assertIsNone(self.s.read("ticket", self.t["id"]))


if __name__ == "__main__":
    unittest.main()
