"""Knowledge outside the data layer: its preferences, the local AI's notes tools, the MCP server
for Claude, and the Knowledge page with the ticket page's notes panel. Every workspace here is
made up under build/test-data."""

import io
import json
import shutil
import sqlite3
import unittest
import uuid
from pathlib import Path
from unittest import mock

from dayframe import notes_mcp as M
from dayframe.core import domain as D
from dayframe.core import preferences as PREFS
from dayframe.data import knowledge as KD
from dayframe.data.store import Store
from dayframe.integrations import assistant as A

BASE = Path("build/test-data")


def workspace():
    """A Store with a project, a ticket, an owner's note and a private note."""
    s = Store(BASE / uuid.uuid4().hex)
    s.register("owner", "pw")
    p = s.command("project.save", {"name": "Work", "project_key": "WRK"})
    t = s.command("ticket.save", {"project_id": p["id"], "title": "Acme order", "description": "Order forms"})
    s.command(
        "note.save",
        {"title": "Ordering at Acme", "body": "Orders go through the portal every Monday. #client\n"},
    )
    s.command(
        "note.save",
        {"title": "Salary talk", "body": "Raise discussed, keep this to myself.\n", "private": 1},
    )
    s.command("note.save", {"title": "Wifi", "body": "The office wifi password: hunter22\n"})
    s.command("note.save", {"id": D.note_id("ticket", t["id"]), "body": "Called Acme about the forms.\n"})
    return s, p, t


class PreferencesTests(unittest.TestCase):
    def test_private_tags_are_checked(self):
        PREFS.validate({"knowledgePrivateTags": ["private", "personal"], "notesAssistant": False})
        for bad in (
            {"knowledgePrivateTags": "private"},
            {"knowledgePrivateTags": ["two words"]},
            {"knowledgePrivateTags": ["#private"]},
            {"knowledgePrivateTags": ["x"] * 21},
            {"notesAssistant": "yes"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                PREFS.validate(bad)


class AssistantKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()
        self.index = KD.Index(self.s.root / KD.INDEX_FILE)

    def tearDown(self):
        self.index.close()
        self.s.close()

    def context(self):
        reader = KD.Reader(KD.brain(self.s), self.index, self.s.account["id"])
        return A.Context(self.s.snapshot(), knowledge=reader)

    def apply(self, proposal):
        before = self.s.read(proposal["kind"], proposal["record_id"])
        self.s.command(proposal["method"], proposal["payload"])
        after = self.s.read(proposal["kind"], proposal["record_id"])
        return A.undo_plan(proposal, before, after)

    def test_tools_search_read_and_list(self):
        ctx = self.context()
        found = A.run_tool(ctx, "search_notes", {"query": "portal"})
        self.assertEqual(found["results"][0]["title"], "Ordering at Acme")
        key = ctx.key(self.t)
        read = A.run_tool(ctx, "read_note", {"note": key})
        self.assertIn("Called Acme about the forms.", read["text"])
        self.assertEqual(read["type"], "ticket")
        # The local AI reads private notes too (D-125).
        self.assertTrue(A.run_tool(ctx, "search_notes", {"query": "raise discussed"})["count"])
        summary = A.run_tool(ctx, "list_notes", {})
        self.assertEqual(summary["notes"]["ticket"], 1)
        self.assertIn({"tag": "client", "notes": 1}, summary["tags"])
        listed = A.run_tool(ctx, "list_notes", {"type": "note"})
        self.assertIn("Ordering at Acme", [n["title"] for n in listed["notes"]])
        self.assertIn("error", A.run_tool(ctx, "read_note", {"note": "Nothing like it"}))
        # Without Knowledge the tools are not offered and say why.
        bare = A.Context(self.s.snapshot())
        self.assertIn(
            "Settings > Integrations > Knowledge", A.run_tool(bare, "search_notes", {"query": "x"})["error"]
        )

    def test_write_note_proposes_and_undoes(self):
        ctx = self.context()
        key = ctx.key(self.t)
        A.run_tool(
            ctx, "write_note", {"title": "Decision", "text": "Ship on Friday.", "folder": "Work/Decisions"}
        )
        A.run_tool(ctx, "write_note", {"append_to": key, "heading": "Follow-up", "text": "Send the forms."})
        A.run_tool(ctx, "write_note", {"append_to": key, "summary": True, "text": "Forms sorted out."})
        new, append, summary = ctx.proposals
        self.assertEqual((new["method"], new["kind"]), ("note.save", "note"))
        plans = [self.apply(p) for p in (new, append, summary)]
        note = self.s.read("note", new["record_id"])
        self.assertEqual((note["title"], note["folder"]), ("Decision", "Work/Decisions"))
        ticket_note = self.s.read("note", D.note_id("ticket", self.t["id"]))
        self.assertIn("## Follow-up\n\nSend the forms.", ticket_note["body"])
        self.assertEqual(ticket_note["summary"], "Forms sorted out.")
        versions = self.s.note_versions(ticket_note["id"])
        self.assertEqual(versions[0]["source"], A.AUTHOR)
        for plan in reversed(plans):
            for method, payload in A.undo_steps(plan):
                self.s.command(method, payload)
        self.assertEqual(self.s.read("note", new["record_id"])["archived"], 1)
        ticket_note = self.s.read("note", D.note_id("ticket", self.t["id"]))
        self.assertEqual(
            (ticket_note["body"], ticket_note["summary"]), ("Called Acme about the forms.\n", "")
        )
        # Only notes that exist can be added to: a day long before any work has none.
        self.assertIn("error", A.run_tool(ctx, "write_note", {"append_to": "2020-01-01", "text": "y"}))

    def test_write_note_files_a_new_note_under_a_project(self):
        ctx = self.context()
        A.run_tool(ctx, "write_note", {"title": "Debrief", "text": "All of it.", "project": self.p["name"]})
        self.apply(ctx.proposals[0])
        self.assertEqual(self.s.read("note", ctx.proposals[0]["record_id"])["project_id"], self.p["id"])
        self.assertIn("error", A.run_tool(ctx, "write_note", {"title": "X", "text": "y", "project": "Nope"}))

    def test_write_note_keeps_pictures_as_the_notes_files(self):
        ctx = self.context()
        ctx.keep_picture("chart.png", b"\x89PNG fake", "image/png", 3, 2)
        key = ctx.key(self.t)
        A.run_tool(ctx, "write_note", {"append_to": key, "text": "The chart.", "pictures": ["chart"]})
        proposal = ctx.proposals[0]
        self.assertIn("with 1 picture", proposal["summary"])
        (picture,) = proposal["files"]
        self.assertEqual((picture["owner_kind"], picture["owner_id"]), ("note", proposal["record_id"]))
        self.assertIn("![chart.png](file:%s)" % picture["id"], proposal["payload"]["text"])
        self.s.command(proposal["method"], proposal["payload"])
        self.s.command(
            "file.add", {**{k: v for k, v in picture.items() if k != "data"}, "content": b"\x89PNG fake"}
        )
        self.assertEqual(self.s.read_file(picture["id"]), b"\x89PNG fake")
        with self.assertRaises(ValueError):
            self.s.command("file.add", {**{k: v for k, v in picture.items() if k != "data"}, "content": b"x"})
        self.assertIn(
            "error",
            A.run_tool(
                ctx, "write_note", {"append_to": key, "summary": True, "text": "x", "pictures": ["chart"]}
            ),
        )
        plan = A.with_files_undo({"method": "note.save", "payload": {"id": "n"}}, [picture["id"]])
        self.assertEqual(
            A.undo_steps(plan)[-1], ("file.save_many", {"files": [{"id": picture["id"], "archived": 1}]})
        )


class McpTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()
        self.root = self.s.root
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

    def test_initialize_list_and_call(self):
        init = M.handle(
            self.k,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        )
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        tools = M.handle(self.k, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertTrue({"search_notes", "read_note", "list_notes", "overview", "get_ticket"} <= names)
        # Only the proposal tools change anything, and only through the Review queue.
        reads = [t for t in tools if t["name"] not in M.PROPOSE_TOOLS]
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in reads))
        # Claude has no screenshots of this computer, so its tools take no pictures.
        self.assertNotIn("pictures", json.dumps(tools))
        self.assertIn("pictures", A.TOOLS["write_note"]["parameters"]["properties"])
        found, failed = self.call("search_notes", {"query": "portal"})
        self.assertFalse(failed)
        self.assertEqual(found["results"][0]["title"], "Ordering at Acme")
        overview, failed = self.call("overview", {})
        self.assertFalse(failed)
        self.assertIn("projects", json.dumps(overview))
        # Notification: no answer.
        self.assertIsNone(M.handle(self.k, {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_private_notes_and_secrets_stay_out(self):
        found, _ = self.call("search_notes", {"query": "raise discussed"})
        self.assertEqual(found["count"], 0)
        text, failed = self.call("read_note", {"note": "Salary talk"})
        self.assertTrue(failed)
        self.assertIn("no note called", text)
        wifi, _ = self.call("read_note", {"note": "Wifi"})
        self.assertNotIn("hunter22", json.dumps(wifi))
        listed, _ = self.call("list_notes", {"type": "note"})
        self.assertNotIn("Salary talk", [n["title"] for n in listed["notes"]])

    def test_reads_without_writing_and_sees_new_changes(self):
        db = self.root / "timemanager.db"
        before = db.read_bytes()
        self.call("list_notes", {})
        self.assertEqual(db.read_bytes(), before)
        writer = Store(self.root)
        writer.restore_session() or writer.login("owner", "pw")
        writer.command("note.save", {"title": "Fresh", "body": "Brand new idea about turnips.\n"})
        writer.close()
        found, _ = self.call("search_notes", {"query": "turnips"})
        self.assertEqual(found["count"], 1)

    def test_other_schema_versions_are_refused(self):
        copy = BASE / uuid.uuid4().hex
        copy.mkdir(parents=True)
        shutil.copy(self.root / "timemanager.db", copy / "timemanager.db")
        db = sqlite3.connect(copy / "timemanager.db")
        db.execute("INSERT INTO schema_migrations VALUES(999)")
        db.commit()
        db.close()
        with self.assertRaises(ValueError) as caught:
            M.Knowledge(copy)
        self.assertIn("another DayFrame version", str(caught.exception))
        with self.assertRaises(ValueError):
            M.Knowledge(BASE / uuid.uuid4().hex)

    def test_serve_reads_lines(self):
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "nothing"}),
        ]
        out = io.BytesIO()
        M.serve(self.k, io.BytesIO(("\n".join(lines) + "\n").encode()), out)
        answers = [json.loads(line) for line in out.getvalue().decode().splitlines()]
        self.assertEqual(answers[0]["result"], {})
        self.assertEqual(answers[1]["error"]["code"], -32700)
        self.assertEqual(answers[2]["error"]["code"], -32601)


class KnowledgePageTests(unittest.TestCase):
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

    def editor(self):
        from dayframe.ui.views.note_editor import NoteEditor

        editors = [e for e in self.w.findChildren(NoteEditor) if e.isVisible()]
        self.assertTrue(editors)
        return editors[0]

    def test_page_opens_today_and_saves_typing(self):
        from PySide6.QtWidgets import QTreeWidget

        self.w.navigate("Knowledge")
        self.settle()
        today = D.note_id("daily", self.w.brain().today)
        self.assertEqual(self.w.current_note_id(), today)
        trees = [t for t in self.w.findChildren(QTreeWidget) if t.isVisible()]
        self.assertTrue(trees)
        editor = self.editor()
        editor.setPlainText("Planned the Acme rollout. #rollout")
        self.assertTrue(editor.pending())
        # Leaving the note stores what was typed.
        # The key as the ticket views show it (WRK · 1A2B3C) finds the note too.
        self.w.open_note(self.w.ticket_key(self.t))
        self.settle()
        self.assertEqual(self.s.read("note", today)["body"], "Planned the Acme rollout. #rollout")
        self.assertEqual(self.w.current_note_id(), D.note_id("ticket", self.t["id"]))
        self.assertIn("Called Acme", self.editor().toPlainText())
        self.w.knowledge_back()
        self.settle()
        self.assertEqual(self.w.current_note_id(), today)
        for view in ("project", "type", "folder", "tag"):
            self.w.set_knowledge_view(view)
            self.settle()
        self.w.filter_knowledge_by_tag("rollout")
        self.settle()
        self.assertEqual(self.w.knowledge_tag, "rollout")
        self.w.search_knowledge("portal")
        self.settle()
        self.assertEqual(self.w.knowledge_search("portal")[0]["title"], "Ordering at Acme")

    def test_new_notes_fields_delete_and_undo(self):
        self.w.navigate("Knowledge")
        note_id = self.w.new_note("reference", "Printer setup")
        self.settle()
        self.assertEqual(self.w.current_note_id(), note_id)
        self.assertEqual(self.s.read("note", note_id)["note_type"], "reference")
        self.w.set_note_field(note_id, "private", 1, "Private")
        self.assertEqual(self.s.read("note", note_id)["private"], 1)
        self.w.undo()
        self.assertEqual(self.s.read("note", note_id)["private"], 0)
        self.w.set_note_field(note_id, "folder", "Office/IT", "Moved")
        self.assertIn(note_id, [h["id"] for h in self.w.brain().notes(folder="Office")])
        person = self.w.new_note("person", "Dana Smith")
        self.assertEqual(person, "person:dana smith")
        self.assertEqual(self.w.new_note("person", "dana  SMITH"), person)
        with mock.patch("dayframe.ui.window.knowledge.confirm", return_value=True):
            self.w.delete_note(note_id)
        self.assertTrue(self.s.read("note", note_id)["deleted_at"])
        self.assertIn("note", [i["kind"] for i in self.s.trash()])
        self.w.undo()
        self.assertFalse(self.s.read("note", note_id)["deleted_at"])

    def test_ticket_page_panel_inspector_and_purge(self):
        self.w.open_ticket_details(self.t["id"])
        self.settle()
        editor = self.editor()
        self.assertEqual(editor.toPlainText(), "Called Acme about the forms.\n")
        editor.setPlainText("Called Acme about the forms.\nThey will reply Monday.")
        editor.flush()
        self.assertIn("reply Monday", self.s.read("note", D.note_id("ticket", self.t["id"]))["body"])
        self.assertEqual(self.w.ticket_note_line(self.t), "Called Acme about the forms.")
        self.w.execute("trash.delete", {"kind": "ticket", "id": self.t["id"]})
        item = next(i for i in self.s.trash() if i["kind"] == "ticket")
        self.assertEqual(self.w.purged_notes(item), 1)
        with mock.patch("dayframe.ui.window.trash.confirm_with_option", return_value=False):
            self.w.purge_record(item)
        # The note stays, marked as the ticket's, which is gone (D-126).
        self.assertTrue(self.s.read("note", D.note_id("ticket", self.t["id"])))

    def test_import_and_undo(self):
        folder = BASE / ("md-" + uuid.uuid4().hex)
        (folder / "Clients").mkdir(parents=True)
        (folder / "Clients" / "Contoso.md").write_text(
            "# Contoso\n\nLikes short emails. #client\n", encoding="utf-8"
        )
        key = self.w.brain().key(self.t)
        (folder / (key + " Acme order.md")).write_text("Old vault text about forms.\n", encoding="utf-8")
        notes, skipped = KD.import_plan(folder, self.w.data)
        with mock.patch("dayframe.ui.window.knowledge.confirm", return_value=True):
            self.w.confirm_import(str(folder), notes, skipped)
        brain = self.w.brain()
        contoso = brain.resolve("Contoso")
        self.assertEqual(brain.headers[contoso]["folder"], "Clients")
        ticket_note = self.s.read("note", D.note_id("ticket", self.t["id"]))
        self.assertIn("Old vault text", ticket_note["body"])
        self.assertIn("Called Acme", ticket_note["body"])
        # A reference to a vault path made before Knowledge finds the imported note.
        self.assertEqual(self.w.vault_note("Clients/Contoso.md"), contoso)
        self.w.undo()
        self.assertEqual(self.s.read("note", contoso)["archived"], 1)
        self.assertEqual(
            self.s.read("note", D.note_id("ticket", self.t["id"]))["body"], "Called Acme about the forms.\n"
        )
        shutil.rmtree(folder, ignore_errors=True)

    def test_assistant_note_proposals_apply_and_undo(self):
        chat = self.w.current_chat()
        knowledge = self.w.assistant_knowledge()
        ctx = A.Context(self.w.data, knowledge=knowledge)
        A.run_tool(ctx, "write_note", {"title": "Decision", "text": "Ship on Friday."})
        chat["proposals"] = ctx.proposals
        chat["items"].append({"type": "proposals", "ids": [p["id"] for p in ctx.proposals]})
        proposal = ctx.proposals[0]
        self.w.apply_proposal(proposal["id"])
        self.assertEqual(proposal["status"], "applied")
        self.assertEqual(self.s.read("note", proposal["record_id"])["body"], "Ship on Friday.\n")
        self.assertIn(proposal["record_id"], self.w.brain().headers)
        self.w.undo()
        self.assertEqual(proposal["status"], "undone")
        self.assertNotIn(proposal["record_id"], self.w.brain().headers)
        # Turning reading off keeps Knowledge from the local AI.
        self.w.execute("settings.save", {"notesAssistant": False})
        self.assertIsNone(self.w.assistant_knowledge())


if __name__ == "__main__":
    unittest.main()
