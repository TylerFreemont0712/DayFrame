"""Knowledge's second phase: templates, filing suggestions, the Review queue and the folder
Claude's proposals wait in, files and pictures in notes, version history and summaries drafted
when a ticket is finished. Every workspace here is made up under build/test-data."""

import json
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

from dayframe import notes_mcp as M
from dayframe.core import domain as D
from dayframe.core import knowledge as KN
from dayframe.data import knowledge as KD
from dayframe.data.store import Store

BASE = Path("build/test-data")


def key(project, ticket):
    return project["project_key"] + "-" + ticket["id"][:6].upper()


def workspace():
    s = Store(BASE / uuid.uuid4().hex)
    s.register("owner", "pw")
    p = s.command("project.save", {"name": "Harbor", "project_key": "HBR"})
    t = s.command("ticket.save", {"project_id": p["id"], "title": "Crane survey"})
    return s, p, t


class TemplateAndFilingTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()

    def tearDown(self):
        self.s.close()

    def test_placeholders_are_filled(self):
        moment = datetime(2026, 12, 11, 9, 30)
        text = KN.fill_template(
            "# {{title}}\n{{weekday}} {{date}} {{time}}, {{ month }} · {{week}}", "Sync", moment
        )
        self.assertIn("# Sync", text)
        self.assertIn("Friday 2026-12-11 09:30", text)
        self.assertIn("December 2026", text)
        self.assertIn(KN.week_title("2026-12-06"), text)
        self.assertEqual(KN.fill_template("{{unknown}}"), "{{unknown}}")

    def test_templates_live_in_their_folder(self):
        self.s.command("note.save", {"title": "Meeting", "folder": "Templates", "body": "## Agenda\n"})
        self.s.command("note.save", {"title": "Standup", "folder": "Templates/Team", "body": "Yesterday\n"})
        self.s.command("note.save", {"title": "Meeting log", "body": "Not a template\n"})
        brain = KD.brain(self.s)
        self.assertEqual([h["title"] for h in brain.templates()], ["Meeting", "Standup"])
        self.assertEqual(brain.template_for("meeting")["title"], "Meeting")
        self.assertIsNone(brain.template_for("person"))

    def test_filing_suggestions(self):
        self.s.command(
            "note.save", {"title": "Dock rules", "folder": "Sites/Harbor", "tags": ["safety"], "body": "x"}
        )
        self.s.command("note.save", {"title": "Old", "tags": ["cranes"], "body": "y"})
        inbox = self.s.command(
            "note.save",
            {
                "title": "Call notes",
                "body": "Talked about %s and cranes on the Harbor site." % key(self.p, self.t),
                "tags": ["safety"],
                "inbox": 1,
            },
        )
        found = KD.brain(self.s).filing_suggestions(inbox["id"])
        fields = {(f["field"], f["value"]) for f in found}
        self.assertIn(("project_id", self.p["id"]), fields)
        self.assertIn(("folder", "Sites/Harbor"), fields)
        self.assertIn(("tags", "cranes"), fields)
        self.assertNotIn(("tags", "safety"), fields)
        self.assertTrue(all(f["why"] for f in found))


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()

    def tearDown(self):
        self.s.close()

    def proposal(self, **payload):
        return {
            "method": "note.append",
            "payload": {"id": "day:2026-12-11", "text": "Hi", **payload},
            "summary": "Add",
        }

    def test_items_are_checked_kept_and_decided(self):
        with self.assertRaises(ValueError):
            self.s.command("review.add", {"proposals": []})
        with self.assertRaises(ValueError):
            self.s.command("review.add", {"proposals": [{"method": "trash.purge", "payload": {}}]})
        made = self.s.command(
            "review.add", {"source": "Claude", "summary": "Add a line", "proposals": [self.proposal()]}
        )
        # The same item twice (a file read again) is kept once.
        self.s.command("review.add", {"id": made["id"], "proposals": [self.proposal()]})
        items = self.s.review_items("pending")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], "Claude")
        self.assertEqual(items[0]["proposals"][0]["payload"]["text"], "Hi")
        self.s.command("review.decide", {"id": made["id"], "state": "applied", "result": {"undo": []}})
        self.assertEqual(self.s.review_items("pending"), [])
        self.assertEqual(self.s.review_items("applied")[0]["result"], {"undo": []})
        with self.assertRaises(ValueError):
            self.s.command("review.decide", {"id": "missing", "state": "skipped"})

    def test_folder_hand_off(self):
        account = self.s.account["id"]
        made = KD.send_for_review(self.s.root, account, {"source": "Claude", "proposals": [self.proposal()]})
        KD.send_for_review(self.s.root, "someone-else", {"proposals": [self.proposal()]})
        (self.s.root / KD.REVIEW_INBOX / "broken.json").write_text("{", encoding="utf-8")
        (self.s.root / KD.REVIEW_INBOX / "half.part").write_text("{}", encoding="utf-8")
        waiting = KD.waiting_reviews(self.s.root, account)
        self.assertEqual([item["id"] for _, item in waiting], [made])


class NoteFilesTests(unittest.TestCase):
    def test_files_belong_to_notes_and_go_with_them(self):
        s, _p, _t = workspace()
        try:
            note = s.command("note.save", {"title": "Photos", "body": ""})
            f = s.command(
                "file.add", {"owner_kind": "note", "owner_id": note["id"], "name": "a.png", "content": b"png"}
            )
            self.assertEqual(s.read("file", f["id"])["owner_kind"], "note")
            s.command("trash.delete", {"kind": "note", "id": note["id"]})
            s.command("trash.purge", {"kind": "note", "id": note["id"]})
            self.assertIsNone(s.read("file", f["id"]))
            self.assertEqual(s.db.execute("SELECT count(*) FROM file_parts").fetchone()[0], 0)
        finally:
            s.close()


class McpProposalTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()
        self.s.command("note.save", {"title": "Diary", "body": "Mine.\n", "private": 1})
        self.root = self.s.root
        self.account = self.s.account["id"]
        self.key = key(self.p, self.t)
        self.s.close()
        self.k = M.Knowledge(self.root)

    def tearDown(self):
        self.k.close()

    def call(self, name, arguments):
        response = M.handle(
            self.k,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        result = response["result"]
        text = result["content"][0]["text"]
        return (json.loads(text) if not result["isError"] else text), result["isError"]

    def test_proposals_wait_in_the_folder(self):
        tools = M.handle(self.k, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        writes = {t["name"] for t in tools if not t.get("annotations", {}).get("readOnlyHint")}
        self.assertEqual(writes, {"write_note", "create_ticket", "update_ticket"})
        done, failed = self.call("write_note", {"title": "Crane vendors", "text": "Three vendors. #cranes"})
        self.assertFalse(failed, done)
        self.assertIn("Review queue", done["status"])
        done, failed = self.call("update_ticket", {"ticket": self.key, "priority": "high"})
        self.assertFalse(failed, done)
        text, failed = self.call("write_note", {"append_to": "Diary", "text": "Peeking"})
        self.assertTrue(failed)
        waiting = KD.waiting_reviews(self.root, self.account)
        self.assertEqual(len(waiting), 2)
        note = waiting[0][1]["proposals"][0]
        self.assertEqual(note["method"], "note.save")
        self.assertEqual(note["payload"]["source"], "Claude")
        self.assertEqual(note["payload"]["inbox"], 1)
        self.assertEqual(waiting[1][1]["proposals"][0]["payload"]["priority"], "high")
        # Nothing reached the database.
        s = Store(self.root)
        try:
            s.use_account()
            self.assertEqual(s.read("ticket", self.t["id"])["priority"], self.t["priority"])
            self.assertFalse([n for n in s.list("note") if n["title"] == "Crane vendors"])
        finally:
            s.close()


class ReviewPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s, self.p, self.t = workspace()
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.settle()

    def tearDown(self):
        from PySide6.QtCore import QEvent

        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self):
        for _ in range(4):
            self.app.processEvents()

    def test_claude_proposals_apply_skip_and_undo(self):
        ticket = key(self.p, self.t)
        note = {
            "method": "note.save",
            "payload": {
                "id": str(uuid.uuid4()),
                "title": "Vendors",
                "body": "List\n",
                "inbox": 1,
                "source": "Claude",
            },
            "summary": "New note Vendors",
            "kind": "note",
        }
        note["record_id"] = note["payload"]["id"]
        change = {
            "method": "ticket.save",
            "payload": {"id": self.t["id"], "priority": "urgent"},
            "summary": "Change " + ticket,
            "kind": "ticket",
            "record_id": self.t["id"],
        }
        account = self.s.account["id"]
        KD.send_for_review(self.s.root, account, {"source": "Claude", "proposals": [note]})
        KD.send_for_review(self.s.root, account, {"source": "Claude", "proposals": [change]})
        self.assertEqual(self.w.collect_reviews(force=True), 2)
        self.assertEqual(KD.waiting_reviews(self.s.root, account), [])
        self.w.set_knowledge_mode("review")
        self.settle()
        items = {i["summary"]: i["id"] for i in self.s.review_items("pending")}
        self.w.apply_review(items["New note Vendors"])
        self.assertEqual(self.s.read("note", note["record_id"])["title"], "Vendors")
        self.w.undo()
        self.assertTrue(self.s.read("note", note["record_id"])["archived"])
        self.assertEqual(self.s.review_items("undone")[0]["summary"], "New note Vendors")
        self.w.skip_review(items["Change " + ticket])
        self.assertEqual(self.s.read("ticket", self.t["id"])["priority"], self.t["priority"])
        self.w.undo()
        self.assertEqual(len(self.s.review_items("pending")), 1)
        self.w.apply_review(items["Change " + ticket])
        self.assertEqual(self.s.read("ticket", self.t["id"])["priority"], "urgent")
        self.w.undo()
        self.assertEqual(self.s.read("ticket", self.t["id"])["priority"], self.t["priority"])

    def test_inbox_filing_and_quick_notes(self):
        self.w.navigate("Knowledge")
        note_id = self.w.quick_note()
        self.settle()
        self.assertEqual(self.s.read("note", note_id)["inbox"], 1)
        self.w.save_note_text(note_id, "About the Harbor cranes")
        self.w.set_knowledge_mode("inbox")
        self.settle()
        self.assertEqual(self.w.knowledge_mode, "inbox")
        suggestion = next(f for f in self.w.brain().filing_suggestions(note_id) if f["field"] == "project_id")
        self.w.file_by_suggestion(note_id, suggestion)
        self.assertEqual(self.s.read("note", note_id)["project_id"], self.p["id"])
        self.w.mark_filed(note_id)
        self.assertEqual(self.s.read("note", note_id)["inbox"], 0)
        self.w.undo()
        self.assertEqual(self.s.read("note", note_id)["inbox"], 1)

    def test_templates_history_and_pictures(self):
        from PySide6.QtGui import QImage

        self.w.navigate("Knowledge")
        with mock.patch("dayframe.ui.window.knowledge.ask_text", return_value="Site visit"):
            template = self.w.new_note_template()
        self.assertEqual(self.s.read("note", template)["folder"], "Templates")
        self.w.save_note_text(template, "## {{title}}\nOn {{date}}")
        with mock.patch("dayframe.ui.window.knowledge_review.ask_text", return_value="Crane meeting"):
            made = self.w.new_from_note_template(template)
        self.settle()
        body = self.s.read("note", made)["body"]
        self.assertIn("## Crane meeting", body)
        self.assertIn(datetime.now().strftime("%Y-%m-%d"), body)
        # A change from somewhere else than typing keeps the earlier text as a version.
        self.s.command("note.save", {"id": made, "body": "Second", "source": "Claude"})
        self.s.command("note.save", {"id": made, "body": "Third", "source": "Claude"})
        versions = self.s.note_versions(made)
        self.assertTrue(versions)
        self.w.restore_note_version(made, versions[-1])
        self.assertEqual(self.s.read("note", made)["body"], versions[-1]["body"])
        self.w.undo()
        self.assertEqual(self.s.read("note", made)["body"], "Third")
        image = QImage(4, 4, QImage.Format_RGB32)
        image.fill(0x3366CC)
        markdown = self.w.paste_note_image(made, image)
        self.assertRegex(markdown, r"^!\[picture-[0-9-]+\.png\]\(file:[0-9a-f-]+\)$")
        files = [f for f in self.s.list("file") if f["owner_kind"] == "note"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["owner_id"], made)

    def test_finished_tickets_queue_a_summary(self):
        self.w.navigate("Knowledge")
        # The local AI has not been seen this session: nothing is queued.
        self.w.execute("ticket.save", {"id": self.t["id"], "status": "done"})
        self.assertFalse(self.w._summary_queue)
        self.w.execute("ticket.save", {"id": self.t["id"], "status": "doing"})
        self.w.assistant_status = {"running": True, "loaded": True, "model": "made-up"}
        self.w.execute("ticket.save", {"id": self.t["id"], "status": "done"})
        self.assertEqual(self.w._summary_queue, [self.t["id"]])
        self.assertTrue(self.w._summary_timer.isActive())
        self.w._summary_timer.stop()
        # Reopened before the delay is over: it is dropped without asking the model.
        self.w.execute("ticket.save", {"id": self.t["id"], "status": "doing"})
        with mock.patch.object(type(self.w), "ai_client") as client:
            self.w.next_summary()
        self.assertFalse(client.called)
        self.assertFalse(self.w._summary_queue)
        note_id = D.note_id("ticket", self.t["id"])
        self.w._summary_queue = []
        self.w.summary_drafted_for(
            note_id, "Crane survey", self.s.account["id"], {"text": "Surveyed. pin: 4321"}
        )
        item = self.s.review_items("pending")[0]
        self.assertEqual(item["proposals"][0]["payload"]["summary"], "Surveyed. pin: [hidden]")
        self.w.apply_review(item["id"])
        self.assertIn("Surveyed", self.s.read("note", note_id)["summary"])
        # Off in Settings: nothing is queued.
        self.w.execute("settings.save", {"knowledgeSummaries": False})
        self.w.execute("ticket.save", {"id": self.t["id"], "status": "doing"})
        self.w.execute("ticket.save", {"id": self.t["id"], "status": "done"})
        self.assertFalse(self.w._summary_queue)


if __name__ == "__main__":
    unittest.main()
