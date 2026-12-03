"""Schema 7 records: type details, reminders, related links, templates and stored files."""

import base64
import hashlib
import json
import os
import sqlite3
import unittest
import uuid
from pathlib import Path

from dayframe.core import domain as D
from dayframe.data.store import Store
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
        with self.assertRaises(ValueError):
            self.s.command("relation.save", {"ticket_id": a["id"], "other_id": stranger["id"]})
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
        with sqlite3.connect(root / "timemanager.db") as db:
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
        self.assertEqual(self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 7)
        kept = self.s.read("ticket", t["id"])
        self.assertEqual((kept["ticket_type"], kept["details"], kept["reminders"]), ("task", {}, []))
        self.assertEqual(self.s.read("section", section["id"])["placed"], 0)
        self.s.command("file.add", {"owner_id": t["id"], "name": "after.txt", "content": b"ok"})

    def test_newer_database_is_refused(self):
        root = self.s.root
        self.s.close()
        with sqlite3.connect(root / "timemanager.db") as db:
            db.execute("INSERT INTO schema_migrations VALUES(8)")
        with self.assertRaisesRegex(ValueError, "newer DayFrame"):
            Store(root)
        with sqlite3.connect(root / "timemanager.db") as db:
            db.execute("DELETE FROM schema_migrations WHERE version=8")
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


if __name__ == "__main__":
    unittest.main()
