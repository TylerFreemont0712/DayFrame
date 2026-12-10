"""Schema 7 records: type details, reminders, related links, templates and stored files."""

import base64
import hashlib
from contextlib import closing
import json
import os
import sqlite3
import unittest
import uuid
from pathlib import Path

from dayframe.core import domain as D
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("tester", "pw")
        self.p = self.s.command("project.save", {"name": "Project", "project_key": "P"})

    def tearDown(self):
        self.s.close()

    def ticket(self, **fields):
        return self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Ticket", **fields})

    def test_details_and_reminders_are_stored_and_validated(self):
        event = self.s.command(
            "event.save",
            {
                "title": "Mum",
                "date": "2026-12-12",
                "event_type": "birthday",
                "details": {"person": "Mum", "birth_year": 1965},
                "reminders": [10080, 0],
            },
        )
        stored = self.s.read("event", event["id"])
        self.assertEqual(stored["details"], {"person": "Mum", "birth_year": 1965})
        self.assertEqual(stored["reminders"], [10080, 0])
        ticket = self.ticket(ticket_type="translation", details={"direction": "ja>en"}, reminders=[1440])
        self.assertEqual(self.s.read("ticket", ticket["id"])["ticket_type"], "translation")
        self.assertEqual(self.ticket()["ticket_type"], "task")
        before = self.s.snapshot()["pending"]
        for bad in (
            {"details": []},
            {"details": {"x" * 61: 1}},
            {"details": {"long": "x" * (D.MAX_DETAILS_CHARS + 1)}},
            {"reminders": [1, 2, 3, 4, 5, 6]},
            {"reminders": [-1]},
            {"reminders": [5, 5]},
            {"reminders": [True]},
            {"event_type": "Not Valid!"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.s.command("event.save", {"id": event["id"], **bad})
        self.assertEqual(self.s.snapshot()["pending"], before)

    def test_details_merge_key_by_key(self):
        base = {"person": "Mum", "birth_year": 1965}
        local = {"person": "Mum", "birth_year": 1964}
        remote = {"person": "Mother", "birth_year": 1965, "gift": "Tea"}
        merged, conflicts = D.merge_fields({"details": base}, {"details": local}, {"details": remote})
        self.assertEqual(conflicts, [])
        self.assertEqual(merged["details"], {"person": "Mother", "birth_year": 1964, "gift": "Tea"})
        # Removing a key locally removes it from the merged record.
        merged, conflicts = D.merge_fields(
            {"details": base}, {"details": {"person": "Mum"}}, {"details": base}
        )
        self.assertEqual(merged["details"], {"person": "Mum"})
        # Both devices changing the same key is a conflict.
        merged, conflicts = D.merge_fields(
            {"details": base}, {"details": {**base, "person": "A"}}, {"details": {**base, "person": "B"}}
        )
        self.assertEqual(conflicts, ["details"])
        self.assertEqual(merged["details"]["person"], "B")

    def test_related_links_are_symmetric_and_scoped(self):
        a, b = self.ticket(title="A"), self.ticket(title="B")
        first = self.s.command("relation.save", {"ticket_id": b["id"], "other_id": a["id"]})
        again = self.s.command("relation.save", {"ticket_id": a["id"], "other_id": b["id"]})
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(self.s.snapshot()["relation"]), 1)
        with self.assertRaises(ValueError):
            self.s.command("relation.save", {"ticket_id": a["id"], "other_id": a["id"]})
        other_project = self.s.command("project.save", {"name": "Other"})
        stranger = self.s.command("ticket.save", {"project_id": other_project["id"], "title": "C"})
        # Related links may join projects (D-107), but only existing tickets.
        self.s.command("relation.save", {"ticket_id": a["id"], "other_id": stranger["id"]})
        with self.assertRaises(ValueError):
            self.s.command("relation.save", {"ticket_id": a["id"], "other_id": "no-such-ticket"})
        self.s.command("relation.save", {"id": first["id"], "archived": 1})
        self.assertEqual(self.s.read("relation", first["id"])["archived"], 1)

    def test_templates(self):
        template = self.s.command(
            "template.save",
            {
                "name": "Translation",
                "project_id": self.p["id"],
                "ticket_type": "translation",
                "title": "翻訳: {document}",
                "labels": ["translation"],
                "checklist": [{"text": "Import", "done": False}],
                "details": {"direction": "ja>en"},
                "children": [{"title": "Review", "estimate_min": 30}],
            },
        )
        self.assertEqual(self.s.read("template", template["id"])["children"][0]["title"], "Review")
        for bad in (
            {"name": ""},
            {"children": [{"title": ""}]},
            {"children": [{"title": "X", "extra": 1}]},
            {"project_id": "missing"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.s.command("template.save", {"id": template["id"], **bad})

    def test_section_layout_fields(self):
        section = self.s.command("section.save", {"project_id": self.p["id"], "name": "Free"})
        moved = self.s.command(
            "section.save", {"id": section["id"], "x": 420, "y": 80, "width": 300, "height": 200, "placed": 1}
        )
        self.assertEqual((moved["x"], moved["placed"]), (420, 1))
        with self.assertRaises(ValueError):
            self.s.command("section.save", {"id": section["id"], "placed": 2})

    def test_files_round_trip_in_parts(self):
        t = self.ticket()
        content = os.urandom(D.FILE_PART_BYTES * 2 + 1234)
        record = self.s.command(
            "file.add", {"owner_id": t["id"], "name": "原稿 v2.docx", "content": content, "role": "source"}
        )
        self.assertEqual(record["parts"], 3)
        self.assertEqual(record["sha256"], hashlib.sha256(content).hexdigest())
        self.assertEqual(
            record["media_type"], "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        self.assertEqual(self.s.read_file(record["id"]), content)
        snapshot = self.s.snapshot()
        self.assertNotIn("file_part", snapshot)
        self.assertEqual(snapshot["file"][0]["name"], "原稿 v2.docx")
        # The same content again reuses the stored parts.
        copy = self.s.command("file.add", {"owner_id": t["id"], "name": "copy.docx", "content": content})
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM file_parts").fetchone()[0], 3)
        self.assertEqual(self.s.read_file(copy["id"]), content)
        # Names, roles and archiving can change; content and owner cannot.
        self.s.command(
            "file.save", {"id": record["id"], "name": "renamed.docx", "role": "output", "archived": 1}
        )
        other = self.ticket(title="Other")
        for fixed in ({"owner_id": other["id"]}, {"sha256": "0" * 64}, {"device_only": 1}, {"size": 1}):
            with self.assertRaises(ValueError, msg=fixed):
                self.s.command("file.save", {"id": record["id"], **fixed})

    def test_file_rules(self):
        t = self.ticket()
        event = self.s.command("event.save", {"title": "Trip", "date": "2026-12-20"})
        empty = self.s.command(
            "file.add", {"owner_kind": "event", "owner_id": event["id"], "name": "e.txt", "content": b""}
        )
        self.assertEqual((empty["parts"], self.s.read_file(empty["id"])), (0, b""))
        self.assertEqual(
            self.s.command(
                "file.add", {"owner_id": t["id"], "name": "../../evil:name?.txt", "content": b"x"}
            )["name"],
            "evil_name_.txt",
        )
        for bad in (
            {"owner_id": "missing"},
            {"owner_kind": "project", "owner_id": self.p["id"]},
            {"name": ""},
            {"role": "secret"},
            {"content": "text, not bytes"},
            {"media_type": "not a type"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.s.command("file.add", {"owner_id": t["id"], "name": "a.txt", "content": b"x", **bad})
        with self.assertRaises(ValueError):
            D.validate("file", {"size": D.MAX_FILE_BYTES + 1})

    def test_local_copies_are_reused_and_refreshed(self):
        t = self.ticket()
        record = self.s.command("file.add", {"owner_id": t["id"], "name": "CON.txt", "content": b"stored"})
        first = self.s.file_copy(record["id"])
        self.assertEqual(first.name, "_CON.txt")
        self.assertTrue(first.is_relative_to(self.s.root / "files"))
        self.assertEqual(first.read_bytes(), b"stored")
        stamp = first.stat().st_mtime_ns
        self.assertEqual(self.s.file_copy(record["id"]), first)
        self.assertEqual(first.stat().st_mtime_ns, stamp)
        # An edited copy of the same size is replaced by the stored content.
        first.write_bytes(b"edited")
        self.assertEqual(self.s.file_copy(record["id"]).read_bytes(), b"stored")
        self.assertEqual([p.name for p in first.parent.iterdir()], ["_CON.txt"])
        with self.assertRaisesRegex(ValueError, "not found"):
            self.s.file_copy("missing")
        self.s.command("workspace.clear")
        self.assertFalse((self.s.root / "files").exists())

    def test_batch_file_changes_are_all_or_nothing(self):
        t = self.ticket()
        a, b = (
            self.s.command("file.add", {"owner_id": t["id"], "name": n, "content": n.encode()})
            for n in ("a.txt", "b.txt")
        )
        self.s.command(
            "file.save_many",
            {"files": [{"id": a["id"], "role": "glossary"}, {"id": b["id"], "role": "glossary"}]},
        )
        self.assertEqual({self.s.read("file", i)["role"] for i in (a["id"], b["id"])}, {"glossary"})
        with self.assertRaises(ValueError):
            self.s.command(
                "file.save_many",
                {"files": [{"id": a["id"], "role": "output"}, {"id": b["id"], "role": "bad"}]},
            )
        self.assertEqual(self.s.read("file", a["id"])["role"], "glossary")
        with self.assertRaises(ValueError):
            self.s.command(
                "file.add_many",
                {
                    "files": [
                        {"owner_id": t["id"], "name": "c.txt", "content": b"c"},
                        {"owner_id": "missing", "name": "d.txt", "content": b"d"},
                    ]
                },
            )
        self.assertEqual(len(self.s.list("file")), 2)

    def test_damaged_or_missing_parts_are_reported(self):
        t = self.ticket()
        record = self.s.command("file.add", {"owner_id": t["id"], "name": "a.bin", "content": b"abc" * 1000})
        part = D.part_id(record["sha256"], 0)
        with self.s.atomic():
            self.s.db.execute(
                "UPDATE file_parts SET data=? WHERE id=?", (base64.b64encode(b"tampered").decode(), part)
            )
        with self.assertRaisesRegex(ValueError, "damaged"):
            self.s.read_file(record["id"])
        with self.s.atomic():
            self.s.db.execute("DELETE FROM file_parts WHERE id=?", (part,))
        with self.assertRaisesRegex(ValueError, "syncing"):
            self.s.read_file(record["id"])

    def test_device_only_files_write_no_outbox_rows(self):
        t = self.ticket()
        before = self.s.snapshot()["pending"]
        local = self.s.command(
            "file.add",
            {"owner_id": t["id"], "name": "receipt.pdf", "content": b"%PDF same", "device_only": True},
        )
        self.assertEqual(self.s.snapshot()["pending"], before)
        self.s.command("file.save", {"id": local["id"], "name": "renamed.pdf"})
        self.assertEqual(self.s.snapshot()["pending"], before)
        # Identical content in a synced file gets its own parts, which are queued.
        shared = self.s.command(
            "file.add", {"owner_id": t["id"], "name": "shared.pdf", "content": b"%PDF same"}
        )
        self.assertEqual(self.s.read_file(shared["id"]), self.s.read_file(local["id"]))
        kinds = [r[0] for r in self.s.db.execute("SELECT kind FROM outbox WHERE seq>0 ORDER BY seq")][-2:]
        self.assertEqual(kinds, ["file_part", "file"])
        self.assertEqual(
            {r[0] for r in self.s.db.execute("SELECT id FROM file_parts")},
            {D.part_id(local["sha256"], 0, True), D.part_id(local["sha256"], 0)},
        )

    def test_v6_migration_adds_schema_7(self):
        t = self.ticket(title="Kept")
        section = self.s.command("section.save", {"project_id": self.p["id"], "name": "Kept section"})
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            for table in ("ticket_relations", "ticket_templates", "files", "file_parts", "notices"):
                db.execute("DROP TABLE " + table)
            for table, field in (
                ("events", "details"),
                ("events", "reminders"),
                ("tickets", "ticket_type"),
                ("tickets", "details"),
                ("tickets", "reminders"),
                ("map_sections", "x"),
                ("map_sections", "y"),
                ("map_sections", "width"),
                ("map_sections", "height"),
                ("map_sections", "placed"),
            ):
                db.execute("ALTER TABLE " + table + " DROP COLUMN " + field)
            db.execute("DELETE FROM schema_migrations WHERE version>6")
        self.s = Store(root)
        self.assertTrue(self.s.restore_session())
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        kept = self.s.read("ticket", t["id"])
        self.assertEqual((kept["ticket_type"], kept["details"], kept["reminders"]), ("task", {}, []))
        self.assertEqual(self.s.read("section", section["id"])["placed"], 0)
        self.s.command("file.add", {"owner_id": t["id"], "name": "after.txt", "content": b"ok"})

    def test_newer_database_is_refused(self):
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            db.execute("INSERT INTO schema_migrations VALUES(?)", (SCHEMA_VERSION + 1,))
        with self.assertRaisesRegex(ValueError, "newer DayFrame"):
            Store(root)
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            db.execute("DELETE FROM schema_migrations WHERE version>?", (SCHEMA_VERSION,))
        self.s = Store(root)

    def test_notices_are_recorded_once_and_stay_local(self):
        pending = self.s.snapshot()["pending"]
        self.assertTrue(
            self.s.add_notice("reminder:event:1", "reminder", "Mum's birthday", "In 7 days", "event:1")
        )
        self.assertFalse(self.s.add_notice("reminder:event:1", "reminder", "Mum's birthday"))
        self.s.add_notice("system:test", "system", "Test")
        notices = self.s.notices()
        self.assertEqual([n["read"] for n in notices], [0, 0])
        self.s.mark_notices_read(["reminder:event:1"])
        self.assertEqual({n["id"]: n["read"] for n in self.s.notices()}["reminder:event:1"], 1)
        self.s.mark_notices_read()
        self.assertTrue(all(n["read"] for n in self.s.notices()))
        self.assertEqual(self.s.snapshot()["pending"], pending)
        with self.assertRaises(ValueError):
            self.s.add_notice("x", "teams", "Unknown source")
        # Old notices are pruned when new ones arrive.
        self.s.add_notice("old", "system", "Old", created_at=1)
        self.s.add_notice("new", "system", "New")
        self.assertNotIn("old", [n["id"] for n in self.s.notices()])


class FileSyncTests(unittest.TestCase):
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
        project = self.a.command("project.save", {"name": "P"})
        self.ticket = self.a.command("ticket.save", {"project_id": project["id"], "title": "T"})

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.hub.close()

    def run_ok(self, sync):
        state = sync.run()
        self.assertTrue(state["connected"], state["error"])

    def test_files_sync_in_parts_and_device_only_files_stay(self):
        big = os.urandom(D.FILE_PART_BYTES * 14 + 7)
        shared = self.a.command(
            "file.add", {"owner_id": self.ticket["id"], "name": "big.bin", "content": big}
        )
        local = self.a.command(
            "file.add",
            {
                "owner_id": self.ticket["id"],
                "name": "receipt.pdf",
                "content": b"private",
                "device_only": True,
            },
        )
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.read_file(shared["id"]), big)
        self.assertIsNone(self.b.read("file", local["id"]))
        rows = self.hub.db.execute("SELECT kind,id,data FROM entities").fetchall()
        self.assertFalse([r for r in rows if "private" in r["data"] or r["id"] == local["id"]])
        self.assertFalse([r for r in rows if r["id"].startswith(D.LOCAL_PART_PREFIX)])
        # Metadata edits travel; the hub refuses a device-only record pushed by hand.
        self.b.command("file.save", {"id": shared["id"], "role": "output"})
        self.run_ok(self.sb)
        self.run_ok(self.sa)
        self.assertEqual(self.a.read("file", shared["id"])["role"], "output")
        with self.assertRaisesRegex(ValueError, "Device-only"):
            self.hub.handle(
                "/push",
                {
                    "operations": [
                        {
                            "id": str(uuid.uuid4()),
                            "kind": "file",
                            "entity_id": local["id"],
                            "base": {},
                            "patch": {k: v for k, v in local.items() if k != "id"},
                        }
                    ]
                },
                {"Authorization": "Bearer " + self.sb.token},
            )

    def test_queued_parts_name_their_data_instead_of_copying_it(self):
        content = os.urandom(D.FILE_PART_BYTES * 3 + 5)
        kept = self.a.command(
            "file.add", {"owner_id": self.ticket["id"], "name": "a.bin", "content": content}
        )
        gone = self.a.command(
            "file.add", {"owner_id": self.ticket["id"], "name": "b.bin", "content": os.urandom(1000)}
        )
        patches = [
            json.loads(row[0])
            for row in self.a.db.execute("SELECT patch FROM outbox WHERE kind='file_part'").fetchall()
        ]
        self.assertEqual(len(patches), 5)
        self.assertFalse([p for p in patches if "data" in p])
        # A part removed before it was sent is dropped from the queue instead of stopping sync.
        self.a.db.execute("DELETE FROM file_parts WHERE id=?", (D.part_id(gone["sha256"], 0, 0),))
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.read_file(kept["id"]), content)
        self.assertEqual(self.a.snapshot()["pending"], 0)

    def test_pull_pages_stay_under_the_response_limit(self):
        for n in range(30):
            self.a.command(
                "file.add",
                {"owner_id": self.ticket["id"], "name": f"f{n}.bin", "content": os.urandom(150_000)},
            )
        self.run_ok(self.sa)
        token = self.sb.token
        status, page = self.hub.handle("/pull", {"cursor": 0}, {"Authorization": "Bearer " + token})
        self.assertEqual(status, 200)
        self.assertTrue(page["more"])
        self.assertLess(len(json.dumps(page)), 4 * 1024 * 1024)
        self.run_ok(self.sb)
        self.assertEqual(len([f for f in self.b.snapshot()["file"]]), 30)

    def test_relations_templates_and_details_sync(self):
        other = self.a.command("ticket.save", {"project_id": self.ticket["project_id"], "title": "U"})
        relation = self.a.command("relation.save", {"ticket_id": self.ticket["id"], "other_id": other["id"]})
        template = self.a.command("template.save", {"name": "Weekly", "children": [{"title": "Plan"}]})
        event = self.a.command(
            "event.save",
            {"title": "Mum", "date": "2026-12-12", "details": {"person": "Mum", "birth_year": 1965}},
        )
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.read("relation", relation["id"])["other_id"], relation["other_id"])
        self.assertEqual(self.b.read("template", template["id"])["children"], [{"title": "Plan"}])
        self.a.command("event.save", {"id": event["id"], "details": {"person": "Mum", "birth_year": 1964}})
        self.b.command(
            "event.save", {"id": event["id"], "details": {"person": "Mum", "birth_year": 1965, "gift": "Tea"}}
        )
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.run_ok(self.sa)
        expected = {"person": "Mum", "birth_year": 1964, "gift": "Tea"}
        self.assertEqual(self.a.read("event", event["id"])["details"], expected)
        self.assertEqual(self.b.read("event", event["id"])["details"], expected)
        self.assertEqual(self.b.snapshot()["conflicts"], [])


class FilesUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("demo", "pw")
        self.s.command("demo.load")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.ticket = next(t for t in self.s.list("ticket") if t["status"] == "doing")
        self.w.open_ticket_details(self.ticket["id"])
        self.settle()
        self.outside = self.root / "outside"
        self.outside.mkdir(parents=True)

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        QThreadPool.globalInstance().waitForDone()
        self.w.close()
        self.w.deleteLater()
        self.w = None
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self):
        from PySide6.QtCore import QThreadPool

        for _ in range(5):
            QThreadPool.globalInstance().waitForDone()
            self.app.processEvents()

    def file_list(self):
        from dayframe.ui.views.files import FileList

        # Lists from earlier page builds are hidden and waiting to be deleted.
        lists = [w for w in self.w.workspace.findChildren(FileList) if w.isVisible()]
        self.assertEqual(len(lists), 1)
        return lists[0]

    def make(self, name, content):
        path = self.outside / name
        path.write_bytes(content)
        return path

    def files(self):
        return [f for f in self.s.list("file") if not f["archived"]]

    def test_add_files_show_in_the_sidebar_and_undo(self):
        self.assertEqual(self.file_list().count(), 0)
        paths = [self.make("brief.docx", b"brief"), self.make("terms.csv", b"a,b")]
        self.w.add_files("ticket", self.ticket["id"], [*map(str, paths), str(self.outside)])
        self.settle()
        stored = self.files()
        self.assertEqual(sorted(f["name"] for f in stored), ["brief.docx", "terms.csv"])
        self.assertTrue(all(f["owner_id"] == self.ticket["id"] and not f["device_only"] for f in stored))
        self.assertIn("skipped 1 folder", self.w.toast.text())
        files = self.file_list()
        self.assertEqual(files.count(), 2)
        self.assertIn("Double-click to open", files.item(0).toolTip())
        self.w.undo()
        self.settle()
        self.assertEqual(self.files(), [])
        self.assertEqual(self.file_list().count(), 0)

    def test_device_only_choice_and_limits(self):
        from unittest.mock import patch as mock
        from PySide6.QtWidgets import QCheckBox
        from dayframe.ui.window import files as window_files

        box = next(b for b in self.w.workspace.findChildren(QCheckBox) if "device only" in b.text())
        box.setChecked(True)
        self.assertTrue(self.file_list().device_only())
        pending = self.s.snapshot()["pending"]
        self.w.add_files("ticket", self.ticket["id"], [str(self.make("receipt.pdf", b"%PDF"))], True)
        self.settle()
        self.assertEqual(self.files()[0]["device_only"], 1)
        self.assertEqual(self.s.snapshot()["pending"], pending)
        self.assertIn("this device only", self.w.toast.text())
        self.assertIn("never synced", self.file_list().item(0).toolTip())
        with mock.object(D, "MAX_FILE_BYTES", 3), mock.object(window_files, "error") as shown:
            self.w.add_files("ticket", self.ticket["id"], [str(self.make("big.bin", b"1234"))])
        self.assertIn("big.bin", shown.call_args[0][1])
        self.w.add_files("ticket", self.ticket["id"], [str(self.outside)])
        self.assertIn("Folders cannot be attached", self.w.toast.text())
        self.settle()
        self.assertEqual(len(self.files()), 1)

    def test_drop_in_and_drag_out(self):
        from unittest.mock import MagicMock, patch as mock
        from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
        from PySide6.QtGui import QDropEvent
        from dayframe.ui.views import files as view

        path = self.make("notes.txt", b"dropped")
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path)), QUrl("https://example.invalid/x")])
        files = self.file_list()
        drop = QDropEvent(QPointF(5, 5), Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier)
        files.dropEvent(drop)
        self.settle()
        self.assertEqual([f["name"] for f in self.files()], ["notes.txt"])
        files = self.file_list()
        files.item(0).setSelected(True)
        with mock.object(view, "QDrag") as drag:
            drag.return_value = MagicMock()
            files.startDrag(Qt.CopyAction)
        mime = drag.return_value.setMimeData.call_args[0][0]
        copy = Path(mime.urls()[0].toLocalFile())
        self.assertEqual(copy.read_bytes(), b"dropped")
        self.assertTrue(copy.is_relative_to(self.s.root / "files"))
        drag.return_value.exec.assert_called_once_with(Qt.CopyAction)

    def test_rename_role_remove_and_open(self):
        from unittest.mock import patch as mock
        from dayframe.ui.window import files as window_files

        self.w.add_files(
            "ticket", self.ticket["id"], [str(self.make("draft.docx", b"d")), str(self.make("run.bat", b"x"))]
        )
        self.settle()
        draft = next(f for f in self.files() if f["name"] == "draft.docx")
        script = next(f for f in self.files() if f["name"] == "run.bat")
        with mock.object(window_files, "ask_text", return_value="final"):
            self.w.rename_file(draft["id"])
        self.assertEqual(self.s.read("file", draft["id"])["name"], "final.docx")
        self.w.undo()
        self.assertEqual(self.s.read("file", draft["id"])["name"], "draft.docx")
        self.w.set_file_role([draft["id"], script["id"]], "reference")
        self.assertEqual({f["role"] for f in self.files()}, {"reference"})
        self.w.undo()
        self.assertEqual({f["role"] for f in self.files()}, {"other"})
        with mock.object(window_files.QDesktopServices, "openUrl") as opened:
            with mock.object(window_files, "confirm", return_value=False) as asked:
                self.w.open_file(script["id"])
            asked.assert_called_once()
            opened.assert_not_called()
            self.w.open_file(draft["id"])
            self.assertEqual(Path(opened.call_args[0][0].toLocalFile()).read_bytes(), b"d")
        self.assertIn("not saved", self.w.toast.text())
        with mock.object(window_files, "confirm", return_value=True):
            self.w.remove_files([draft["id"], script["id"]])
        self.assertEqual(self.files(), [])
        self.w.undo()
        self.assertEqual(len(self.files()), 2)

    def test_inspector_counts_files(self):
        from PySide6.QtWidgets import QLabel

        self.s.command("file.add", {"owner_id": self.ticket["id"], "name": "a.txt", "content": b"a"})
        self.w.navigate("Projects")
        self.w.select_ticket(self.ticket["id"])
        self.settle()
        labels = [x.text() for x in self.w.inspector.findChildren(QLabel)]
        self.assertIn("Files", labels)


if __name__ == "__main__":
    unittest.main()
