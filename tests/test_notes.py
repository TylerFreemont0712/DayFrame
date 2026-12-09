"""Notes: the Obsidian vault index (private folders, search in English and Japanese, bounded
reads, safe writes), the notes settings, the assistant's notes tools, the MCP server and
the Notes page with its ticket links. Every vault here is made up under build/test-data."""

import io
import json
import shutil
import unittest
import uuid
from pathlib import Path

from dayframe import notes_mcp as M
from dayframe.core import preferences as PREFS
from dayframe.data.store import Store
from dayframe.integrations import assistant as A
from dayframe.integrations import notes as N

BASE = Path("build/test-data")

ACME = """---
tags: [client]
---
# Acme

Prefers British spelling.

## Ordering

Orders go through the portal every Monday.

## 用語

納品書は月末に送る。翻訳メモリを使う。
"""


def make_vault(root):
    (root / "Information" / "Clients").mkdir(parents=True)
    (root / "Information" / "Clients" / "Acme.md").write_bytes(ACME.encode("utf-8"))
    (root / "Information" / "Onboarding.md").write_bytes(
        "# Onboarding\n\nSee [[Acme]] for the first client.\n".encode("utf-8")
    )
    (root / "パスワード").mkdir()
    (root / "パスワード" / "accounts.md").write_bytes(b"made-up secret 1234")
    (root / "Old").mkdir()
    (root / "Old" / "archive.md").write_bytes(b"# Archive\n\nold portal notes")
    (root / ".obsidian").mkdir()
    (root / ".obsidian" / "workspace.md").write_bytes(b"portal")
    (root / "My secrets.md").write_bytes(b"hidden portal")
    long = "# Long\n\n" + "\n\n".join(
        "Paragraph %d about the portal and nothing else." % i for i in range(300)
    )
    (root / "Information" / "Long.md").write_bytes(long.encode("utf-8"))


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / ("vault-" + uuid.uuid4().hex)
        make_vault(self.root)
        self.vault = N.Vault(self.root, self.root.parent / (self.root.name + ".db"), ["Old"])

    def tearDown(self):
        self.vault.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_private_and_excluded_folders_are_never_indexed_or_read(self):
        paths = [n["path"] for n in self.vault.notes()]
        self.assertEqual(
            paths, ["Information/Clients/Acme.md", "Information/Long.md", "Information/Onboarding.md"]
        )
        self.assertEqual([r["path"] for r in self.vault.search("1234")], [])
        self.assertNotIn("Old/archive.md", [r["path"] for r in self.vault.search("portal", limit=20)])
        for reference in ("パスワード/accounts", "Old/archive.md", "../outside", "My secrets"):
            with self.assertRaises(N.NotesError, msg=reference):
                self.vault.read(reference)
        with self.assertRaises(N.NotesError):
            self.vault.write("パスワード/new.md", "x")
        with self.assertRaises(N.NotesError):
            self.vault.write("../escape.md", "x")
        self.assertGreaterEqual(self.vault.stats()["skipped"], 4)

    def test_search_finds_english_and_japanese_with_short_snippets(self):
        found = self.vault.search("How do orders work?")
        self.assertEqual(found[0]["path"], "Information/Clients/Acme.md")
        self.assertEqual(found[0]["heading"], "Acme > Ordering")
        self.assertIn("portal every Monday", found[0]["snippet"])
        self.assertEqual(self.vault.search("納品書")[0]["heading"], "Acme > 用語")
        self.assertEqual(self.vault.search("翻訳メモリ")[0]["path"], "Information/Clients/Acme.md")
        # Two-character words still match.
        self.assertEqual(self.vault.search("用語")[0]["path"], "Information/Clients/Acme.md")
        many = self.vault.search("portal", limit=20)
        self.assertLessEqual(sum(r["path"] == "Information/Long.md" for r in many), 2)
        self.assertTrue(all(len(r["snippet"]) <= N.SNIPPET_CHARS + 2 for r in many))
        self.assertEqual(self.vault.search("   "), [])

    def test_reads_are_bounded_and_continue(self):
        section = self.vault.read("Acme", section="Ordering")
        self.assertEqual(section["text"].strip(), "## Ordering\n\nOrders go through the portal every Monday.")
        self.assertIsNone(section["next_offset"])
        self.assertEqual(section["headings"], ["Acme", "Acme > Ordering", "Acme > 用語"])
        first = self.vault.read("Long", max_chars=1000)
        self.assertLessEqual(len(first["text"]), 1000)
        second = self.vault.read("Long", offset=first["next_offset"], max_chars=1000)
        self.assertTrue(first["text"] + second["text"] in self.vault.text("Long")[1])
        whole = self.vault.read("Information/Clients/Acme.md")
        self.assertTrue(whole["text"].startswith("# Acme"), "front matter is skipped")
        self.assertEqual(self.vault.backlinks("Acme"), ["Information/Onboarding.md"])

    def test_writes_never_overwrite_and_undo_only_their_own_text(self):
        path = self.vault.new_path("Meeting: Q4/plan")
        self.assertEqual(path, "DayFrame/Meeting Q4 plan.md")
        text = self.vault.compose("Meeting: Q4/plan", "Decided to ship.", ["dayframe"])
        self.assertIsNone(self.vault.write(path, text))
        self.assertEqual(self.vault.new_path("Meeting: Q4/plan"), "DayFrame/Meeting Q4 plan 2.md")
        with self.assertRaises(N.NotesError):
            self.vault.write(path, "again")
        self.assertEqual(self.vault.search("Decided to ship")[0]["path"], path)
        # Appending keeps a note's own line endings; restore puts the exact bytes back.
        crlf = self.root / "Information" / "Onboarding.md"
        crlf.write_bytes(b"# Onboarding\r\n\r\nFirst line.\r\n")
        original = crlf.read_bytes()
        _, before = self.vault.append("Onboarding", "Second line.", "Update")
        self.assertEqual(
            crlf.read_bytes(), b"# Onboarding\r\n\r\nFirst line.\r\n\r\n## Update\r\n\r\nSecond line.\r\n"
        )
        self.vault.restore("Information/Onboarding.md", before, self.vault.text("Onboarding")[1])
        self.assertEqual(crlf.read_bytes(), original)
        # A note changed by the owner meanwhile is left alone.
        (self.root / path).write_text("changed by hand", encoding="utf-8")
        with self.assertRaises(N.NotesError):
            self.vault.restore(path, None, text)
        self.assertTrue((self.root / path).exists())

    def test_tags_are_counted_and_filter_the_notes(self):
        (self.root / "Information" / "Standup.md").write_bytes(
            "---\ntags: meeting, Client\n---\n# Standup\n\nWeekly #meeting/weekly call.\n".encode("utf-8")
        )
        (self.root / "Information" / "Review.md").write_bytes(b"---\ntags:\n  - '#Meeting'\n---\n# Review\n")
        self.vault.refresh(force=True)
        self.assertEqual(N.clean_tags(["#a, b", "A", "c/d/", " "]), ["a", "b", "c/d"])
        self.assertEqual(self.vault.tags(), [("client", 2), ("meeting", 2), ("meeting/weekly", 1)])
        self.assertEqual(
            [n["path"] for n in self.vault.notes(tag="#MEETING")],
            ["Information/Review.md", "Information/Standup.md"],
        )
        self.assertEqual(
            [n["path"] for n in self.vault.notes(tag="meeting/weekly")], ["Information/Standup.md"]
        )
        self.assertEqual(self.vault.notes(tag="meet"), [])
        (standup,) = self.vault.notes(tag="meeting/weekly")
        self.assertEqual(standup["tags"], ["meeting", "Client", "meeting/weekly"])

    def test_terms_and_front_matter(self):
        self.assertEqual(N.terms("What do my notes say about ordering?"), ["ordering"])
        self.assertEqual(N.terms("翻訳メモリ"), ["翻訳メ", "訳メモ", "メモリ"])
        fields, body = N.split_frontmatter("---\ntitle: Hello\ntags:\n  - a\n  - b\n---\nText")
        self.assertEqual(fields, {"title": "Hello", "tags": ["a", "b"]})
        self.assertEqual(body, "Text")
        self.assertEqual(N.ticket_keys("See WRK-1A2B3C and WRK-1A2B3C, not wrk-1a2b3c"), ["WRK-1A2B3C"])


class SettingsTests(unittest.TestCase):
    def test_notes_preferences_are_checked(self):
        PREFS.validate(
            {
                "notesVault": "C:/Vault",
                "notesExclude": ["Old", "Work/Private"],
                "notesFolder": "DayFrame/Inbox",
            }
        )
        for bad in (
            {"notesExclude": "Old"},
            {"notesFolder": "../outside"},
            {"notesFolder": "C:/elsewhere"},
            {"notesAuto": "yes"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                PREFS.validate(bad)


class AssistantNotesTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / ("vault-" + uuid.uuid4().hex)
        make_vault(self.root)
        self.vault = N.Vault(self.root, self.root.parent / (self.root.name + ".db"))
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")

    def tearDown(self):
        self.vault.close()
        self.s.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_tools_search_read_and_propose_notes(self):
        ctx = A.Context(self.s.snapshot(), vault=self.vault)
        found = A.run_tool(ctx, "search_notes", {"query": "ordering"})
        self.assertEqual(found["results"][0]["path"], "Information/Clients/Acme.md")
        read = A.run_tool(ctx, "read_note", {"note": "Acme", "section": "用語"})
        self.assertIn("納品書", read["text"])
        self.assertNotIn("next_offset", read)
        listed = A.run_tool(ctx, "list_notes", {})
        self.assertIn("Information", listed["folders"])
        self.assertEqual(listed["tags"], [{"tag": "client", "notes": 1}])
        tagged = A.run_tool(ctx, "list_notes", {"tag": "#client"})
        self.assertEqual(
            [(n["path"], n["tags"]) for n in tagged["notes"]], [("Information/Clients/Acme.md", ["client"])]
        )
        self.assertNotIn("tags", tagged)
        self.assertIn("error", A.run_tool(ctx, "read_note", {"note": "パスワード/accounts"}))
        out = A.run_tool(
            ctx, "write_note", {"title": "Acme ordering", "text": "Mondays, through the portal."}
        )
        self.assertEqual(out["proposed"], "New note DayFrame/Acme ordering.md")
        self.assertEqual(ctx.proposals[0]["method"], "notes.write")
        self.assertIn("# Acme ordering", ctx.proposals[0]["payload"]["text"])
        self.assertFalse((self.root / "DayFrame").exists(), "nothing is written until applied")
        out = A.run_tool(ctx, "write_note", {"append_to": "Acme", "text": "New rule.", "heading": "2026"})
        self.assertEqual(
            ctx.proposals[1]["payload"],
            {"path": "Information/Clients/Acme.md", "text": "New rule.", "heading": "2026"},
        )
        # Without a vault the tools say how to set one up, and are not sent at all.
        bare = A.Context(self.s.snapshot())
        self.assertIn("Settings > Integrations", A.run_tool(bare, "search_notes", {"query": "x"})["error"])
        self.assertIn("search_notes", A.mode_tools("notes"))


class McpTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / ("vault-" + uuid.uuid4().hex)
        make_vault(self.root)
        self.vault = N.Vault(self.root, self.root.parent / (self.root.name + ".db"))

    def tearDown(self):
        self.vault.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def exchange(self, messages, allow_write=False):
        reader = io.BytesIO("".join(json.dumps(m) + "\n" for m in messages).encode("utf-8"))
        writer = io.BytesIO()
        M.serve(self.vault, reader, writer, allow_write)
        return [json.loads(line) for line in writer.getvalue().decode("utf-8").splitlines()]

    def test_initialize_list_and_call(self):
        answers = self.exchange(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "search_notes", "arguments": {"query": "納品書"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "read_note", "arguments": {"note": "パスワード/accounts"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "write_note", "arguments": {"text": "x", "title": "y"}},
                },
                {"jsonrpc": "2.0", "id": 6, "method": "resources/list"},
            ]
        )
        self.assertEqual([a["id"] for a in answers], [1, 2, 3, 4, 5, 6])
        self.assertEqual(answers[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(
            [t["name"] for t in answers[1]["result"]["tools"]], ["search_notes", "read_note", "list_notes"]
        )
        found = json.loads(answers[2]["result"]["content"][0]["text"])
        self.assertEqual(found["results"][0]["path"], "Information/Clients/Acme.md")
        self.assertTrue(answers[3]["result"]["isError"])
        self.assertTrue(answers[4]["result"]["isError"], "write_note needs --allow-write")
        self.assertEqual(answers[5]["error"]["code"], -32601)

    def test_writing_when_allowed(self):
        (answer,) = self.exchange(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "write_note", "arguments": {"title": "From MCP", "text": "Hello"}},
                }
            ],
            allow_write=True,
        )
        self.assertFalse(answer["result"]["isError"])
        self.assertTrue((self.root / "DayFrame" / "From MCP.md").exists())


class NotesPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.root = BASE / ("vault-" + uuid.uuid4().hex)
        make_vault(self.root)
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.t = self.s.command(
            "ticket.save", {"project_id": self.p["id"], "title": "Acme order", "description": "Order forms"}
        )
        self.s.settings({"notesVault": str(self.root)})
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
        shutil.rmtree(self.root, ignore_errors=True)

    def settle(self):
        for _ in range(4):
            self.app.processEvents()

    def test_page_lists_searches_and_opens_notes_with_ticket_links(self):
        from PySide6.QtWidgets import QTextBrowser, QTreeWidget

        from dayframe.ui.window.notes import note_key

        key = note_key(self.w.data, self.t)
        (self.root / "Information" / "Onboarding.md").write_bytes(
            ("# Onboarding\n\nSee [[Acme]]. Tracked in %s.\n" % key).encode("utf-8")
        )
        self.w.navigate("Notes")
        self.settle()
        tree = next(t for t in self.w.findChildren(QTreeWidget) if t.accessibleName() == "Notes in the vault")
        self.assertEqual(tree.topLevelItem(0).text(0), "Information")
        self.w.search_notes("ordering")
        self.settle()
        self.w.open_note("Information/Onboarding.md")
        self.settle()
        view = next(v for v in self.w.findChildren(QTextBrowser, "noteView") if v.isVisible())
        self.assertIn("ticket:" + key, view.toMarkdown())
        self.assertIn("note:Acme", view.toMarkdown())
        from PySide6.QtCore import QUrl

        self.w.note_link(QUrl("ticket:" + key))
        self.assertEqual(self.w.selected, self.t["id"])

    def test_tickets_are_saved_to_notes_by_hand_and_when_finished(self):
        path = self.w.save_ticket_note(self.w.find_ticket(self.t["id"]))
        key = "WRK-" + self.t["id"][:6].upper()
        self.assertEqual(path, "DayFrame/Tickets/%s Acme order.md" % key)
        text = (self.root / path).read_text(encoding="utf-8")
        self.assertIn("- Ticket: " + key, text)
        self.assertIn("Order forms", text)
        self.w.undo()
        self.assertFalse((self.root / path).exists())
        self.w.execute("settings.save", {"notesAuto": True})
        self.w.execute("ticket.save", {**self.s.read("ticket", self.t["id"]), "status": "done"})
        self.assertTrue((self.root / path).exists(), "a finished ticket writes its note")
        # Saving it again adds a dated update to the same note.
        self.w.save_ticket_note(self.w.find_ticket(self.t["id"]))
        self.assertIn("## Update", (self.root / path).read_text(encoding="utf-8"))

    def test_tags_list_notes_and_tickets_and_meetings_write_them(self):
        from PySide6.QtWidgets import QFrame, QInputDialog, QListWidget
        from unittest.mock import patch

        self.w.execute("ticket.save", {"id": self.t["id"], "labels": ["meeting", "after hours"]})
        path = self.w.save_ticket_note(self.w.find_ticket(self.t["id"]))
        front = (self.root / path).read_text(encoding="utf-8").split("---")[1]
        self.assertIn("tags: [dayframe, ticket, after-hours, meeting]", front)
        self.w.navigate("Notes")
        self.settle()
        (tags,) = [t for t in self.w.findChildren(QListWidget, "notesTags") if t.isVisible()]
        shown = [tags.item(i).data(0x0100) for i in range(tags.count())]
        self.assertTrue({"after-hours", "client", "dayframe", "meeting", "ticket"} <= set(shown), shown)
        meeting = next(tags.item(i) for i in range(tags.count()) if tags.item(i).data(0x0100) == "meeting")
        tags.itemClicked.emit(meeting)
        self.settle()
        self.assertEqual(self.w.notes_tag, "meeting")
        cards = {w.accessibleName() for w in self.w.findChildren(QFrame, "panel") if w.isVisible()}
        self.assertIn("WRK-%s Acme order" % self.t["id"][:6].upper(), cards)
        self.assertNotIn("Acme", cards, "notes without the tag are not listed")

        with patch.object(QInputDialog, "getText", return_value=("Kickoff", True)):
            note = self.w.meeting_note(self.w.find_ticket(self.t["id"]))
        self.settle()
        text = (self.root / note).read_text(encoding="utf-8")
        self.assertIn("tags: [dayframe, meeting, after-hours]", text)
        for part in (
            "- Attendees: ",
            "- Ticket: WRK-",
            "## Agenda",
            "## Decisions",
            "## Action items",
            "- [ ]",
        ):
            self.assertIn(part, text)
        self.assertTrue(self.w.notes_editing, "a meeting note opens for writing")
        self.w.notes_editing = False
        self.w.filter_notes_by_tag("meeting")
        self.settle()
        self.assertEqual(self.w.notes_tag, "meeting")
        self.w.filter_notes_by_tag("meeting")
        self.assertEqual(self.w.notes_tag, "", "choosing the tag again shows every note")
        self.w.undo()
        self.assertFalse((self.root / note).exists())

    def test_assistant_note_proposals_apply_and_undo(self):
        chat = self.w.current_chat()
        vault = self.w.assistant_vault()
        ctx = A.Context(self.w.data, vault=vault)
        A.run_tool(ctx, "write_note", {"title": "Decision", "text": "Ship on Friday."})
        chat["proposals"] = ctx.proposals
        chat["items"].append({"type": "proposals", "ids": [p["id"] for p in ctx.proposals]})
        proposal = ctx.proposals[0]
        self.w.apply_proposal(proposal["id"])
        self.assertEqual(proposal["status"], "applied")
        target = self.root / "DayFrame" / "Decision.md"
        self.assertTrue(target.exists())
        self.w.undo()
        self.assertEqual(proposal["status"], "undone")
        self.assertFalse(target.exists())
        # Turning reading off keeps the vault from the local AI.
        self.w.execute("settings.save", {"notesAssistant": False})
        self.assertIsNone(self.w.assistant_vault())


if __name__ == "__main__":
    unittest.main()
