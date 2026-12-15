"""Moving from LocForge (D-130, D-131): where each account's translation database lives, the
one-time copy of a LocForge workspace and relinking translation jobs to their documents.

The LocForge workspace here is made up: a workbench database renamed locforge.db and given
LocForge's Alembic table, which is what a real one looks like. No test opens a real workspace.
"""

import shutil
import sqlite3
import unittest
import uuid
from pathlib import Path

from dayframe.integrations import workbench as W
from dayframe.translate.workbench import Workbench

BASE = Path("build/test-data").absolute()
ACCOUNT = {"id": "a1b2c3", "username": "tester"}


def csv_bytes(lines):
    return ("key,ja,en\n" + "".join("%s,%s,\n" % pair for pair in lines)).encode("utf-8")


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / ("translate-move-" + uuid.uuid4().hex[:8])
        self.profile = self.root / "profile"
        self.workspace = self.root / "LocForge" / "workspace"
        self.workspace.mkdir(parents=True)
        source = self.workspace / "locforge.db"
        wb = Workbench(source, "human:tester")
        project = wb.create_project("Sample client", direction="ja>en")
        doc = wb.import_bytes(project["id"], csv_bytes([("a", "港町の朝"), ("b", "船が出る")]), "lines.csv")
        line = wb.rows(project["id"])[0]
        wb.approve(line["id"], base_revision=line["revision"], target="Morning in the port town")
        self.document_id = doc["document"]["id"]
        wb.close()
        with sqlite3.connect(source) as conn:
            conn.executescript(
                "PRAGMA user_version=0; CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY);"
                "INSERT INTO alembic_version VALUES ('0005'); CREATE TABLE packets (id INTEGER PRIMARY KEY);"
            )
        conn.close()
        self.before = source.read_bytes()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_paths_and_finding_locforge(self):
        self.assertEqual(W.database_path(self.profile, "a1b2c3"), self.profile / "translation" / "a1b2c3.db")
        with self.assertRaises(ValueError):
            W.database_path(self.profile, "../other")
        source = self.workspace / "locforge.db"
        for place in (self.workspace, self.workspace.parent, source):
            self.assertEqual(W.locforge_database(place), source)
        self.assertIsNone(W.locforge_database(self.root / "nowhere"))
        self.assertEqual(
            W.find_locforge({"locforgeWorkspace": "", "locforgeFolder": str(self.workspace.parent)}), source
        )
        self.assertIsNone(W.find_locforge({"locforgeWorkspace": "", "locforgeFolder": ""}))

    def test_the_workspace_is_copied_once_and_jobs_are_relinked(self):
        result = W.migrate(self.workspace, self.profile, ACCOUNT)
        self.assertEqual((result["counts"]["documents"], result["counts"]["segments"]), (1, 2))
        self.assertEqual((self.workspace / "locforge.db").read_bytes(), self.before)
        self.assertTrue(W.has_database(self.profile, ACCOUNT["id"]))
        with self.assertRaisesRegex(ValueError, "already has"):
            W.migrate(self.workspace, self.profile, ACCOUNT)
        self.assertFalse(W.has_database(self.profile, "someone-else"))

        tickets = [
            {"id": "same", "ticket_type": "translation", "details": {
                "locforge_document": self.document_id, "locforge_workspace": str(self.workspace)}},
            {"id": "archived", "ticket_type": "translation", "archived": 1, "details": {"locforge_document": self.document_id}},
            {"id": "missing", "ticket_type": "translation", "details": {"locforge_document": 999}},
            {"id": "elsewhere", "ticket_type": "translation", "details": {
                "locforge_document": self.document_id, "locforge_workspace": str(self.root / "other")}},
            {"id": "unsent", "ticket_type": "translation", "details": {"client": "Sample client"}},
            {"id": "task", "ticket_type": "task", "details": {}},
        ]  # fmt: skip
        wb = W.open_workbench(self.profile, ACCOUNT)
        try:
            patches = {p["id"]: p["details"] for p in W.relink_plan(tickets, wb, self.workspace)}
        finally:
            wb.close()
        self.assertEqual(sorted(patches), ["archived", "elsewhere", "missing", "same"])
        same = patches["same"]
        self.assertNotIn("locforge_workspace", same)
        self.assertEqual(same["locforge_project"], "Sample client")
        self.assertEqual((same["segments"], same["translated"], same["approved"]), (2, 1, 1))
        self.assertEqual(patches["archived"]["locforge_document"], self.document_id)
        for name in ("missing", "elsewhere"):
            self.assertTrue(patches[name][W.REIMPORT])
            self.assertNotIn("locforge_document", patches[name])

    def test_a_refused_copy_leaves_nothing_behind(self):
        with sqlite3.connect(self.workspace / "locforge.db") as conn:
            conn.execute("UPDATE alembic_version SET version_num='0003'")
        conn.close()
        with self.assertRaises(Exception):
            W.migrate(self.workspace, self.profile, ACCOUNT)
        self.assertEqual(list((self.profile / "translation").glob("*")), [])
        with self.assertRaisesRegex(ValueError, "No LocForge"):
            W.migrate(self.root / "nowhere", self.profile, ACCOUNT)


if __name__ == "__main__":
    unittest.main()
