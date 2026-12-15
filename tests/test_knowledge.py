"""Knowledge (D-120 to D-127): notes as database records, the ticket change log, notes that
exist on their own (ticket, meeting, daily, weekly, monthly, project, person), links, tags,
private notes, the search index, bounded reads, the Markdown folder import, the schema 18 to
19 migration and sync through the hub."""

import unittest
import uuid
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dayframe.core import knowledge as KN
from dayframe.data import knowledge as KD
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")


def ms(day, hhmm, zone="Asia/Tokyo"):
    moment = datetime.combine(
        date.fromisoformat(day), datetime.strptime(hhmm, "%H:%M").time(), ZoneInfo(zone)
    )
    return int(moment.timestamp() * 1000)


class StoreNotesTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Web", "project_key": "WEB"})
        self.t = self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Fix login"})

    def tearDown(self):
        self.s.close()

    def test_ticket_changes_are_logged_for_local_edits_only(self):
        self.assertEqual(self.s.activity(self.t["id"]), [])
        self.s.command("ticket.save", {"id": self.t["id"], "status": "doing", "due_date": "2026-12-20"})
        self.s.command("ticket.save", {"id": self.t["id"], "title": "Fix the login form", "description": "x"})
        rows = [(r["field"], r["old_value"], r["new_value"]) for r in self.s.activity(self.t["id"])]
        self.assertEqual(
            rows,
            [
                ("status", "inbox", "doing"),
                ("due_date", "", "2026-12-20"),
                ("title", "Fix login", "Fix the login form"),
            ],
        )
        # A change arriving through sync brings its own log rows instead.
        self.s._save("ticket", {"id": self.t["id"], "status": "done"}, queue=False)
        self.assertEqual(len(self.s.activity(self.t["id"])), 3)
        self.s.command("trash.delete", {"kind": "ticket", "id": self.t["id"]})
        self.assertEqual(self.s.activity(self.t["id"])[-1]["field"], "deleted_at")

    def test_notes_about_records_live_under_fixed_ids(self):
        day = self.s.command("note.save", {"id": "day:2026-12-11", "body": "Busy"})
        self.assertEqual(
            (day["note_type"], day["subject_id"], day["date"]), ("daily", "2026-12-11", "2026-12-11")
        )
        made = self.s.command(
            "note.save", {"note_type": "ticket", "subject_id": self.t["id"], "title": "T", "body": "a"}
        )
        self.assertEqual(made["id"], "ticket:" + self.t["id"])
        again = self.s.command("note.save", {"note_type": "ticket", "subject_id": self.t["id"], "body": "b"})
        self.assertEqual((again["id"], again["title"]), (made["id"], "T"))
        month = self.s.command("note.save", {"id": "month:2026-12", "body": "x"})
        self.assertEqual(month["note_type"], "monthly")
        for bad in (
            {"id": "day:2026-13-01", "body": "x"},
            {"id": "month:2026-1", "body": "x"},
            {"id": "ticket:abc", "note_type": "note", "title": "x"},
            {"id": "week:", "note_type": "weekly", "subject_id": ""},
        ):
            with self.assertRaises(ValueError):
                self.s.command("note.save", bad)
        free = self.s.command(
            "note.save", {"title": "How to deploy", "note_type": "reference", "folder": "Ops/Deploy"}
        )
        self.assertTrue(free["date"])
        self.assertGreater(free["created_at"], 0)
        with self.assertRaises(ValueError):
            self.s.command("note.save", {"title": "x", "folder": "../outside"})
        with self.assertRaises(ValueError):
            self.s.command("note.save", {"title": "x", "note_type": "diary"})

    def test_append_makes_the_note_when_needed(self):
        note = self.s.command(
            "note.append", {"id": "ticket:" + self.t["id"], "text": "First", "heading": "Plan"}
        )
        self.assertEqual(note["body"], "## Plan\n\nFirst\n")
        note = self.s.command("note.append", {"id": note["id"], "text": "Second"})
        self.assertEqual(note["body"], "## Plan\n\nFirst\n\nSecond\n")
        self.assertEqual(note["note_type"], "ticket")

    def test_notes_go_to_the_trash_and_come_back(self):
        note = self.s.command("note.save", {"title": "Glossary", "body": "terms"})
        self.s.command("trash.delete", {"kind": "note", "id": note["id"]})
        (item,) = self.s.trash()
        self.assertEqual((item["kind"], item["title"]), ("note", "Glossary"))
        self.assertTrue(next(n for n in self.s.snapshot()["note"] if n["id"] == note["id"])["archived"])
        self.assertNotIn(note["id"], self.s.note_texts())
        self.s.command("trash.restore", {"kind": "note", "id": note["id"]})
        self.assertEqual(self.s.note_texts()[note["id"]], "terms")
        self.s.command("trash.delete", {"kind": "note", "id": note["id"]})
        self.s.command("trash.purge", {"kind": "note", "id": note["id"]})
        self.assertIsNone(self.s.read("note", note["id"]))

    def test_purging_a_ticket_keeps_its_note_unless_asked(self):
        other = self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Other"})
        for ticket in (self.t, other):
            self.s.command(
                "note.save", {"id": "ticket:" + ticket["id"], "title": ticket["title"], "body": "keep"}
            )
            self.s.command("ticket.save", {"id": ticket["id"], "status": "doing"})
            self.s.command("trash.delete", {"kind": "ticket", "id": ticket["id"]})
        self.s.command("trash.purge", {"kind": "ticket", "id": self.t["id"]})
        self.s.command("trash.purge", {"kind": "ticket", "id": other["id"], "notes": True})
        self.assertEqual(self.s.read("note", "ticket:" + self.t["id"])["body"], "keep")
        self.assertIsNone(self.s.read("note", "ticket:" + other["id"]))
        self.assertEqual(self.s.activity(), [])

    def test_a_version_is_kept_per_sitting_and_before_other_writers(self):
        note = self.s.command("note.save", {"title": "Plan", "body": "one"})
        self.s.command("note.save", {"id": note["id"], "body": "one two"})
        self.s.command("note.save", {"id": note["id"], "body": "one two three"})
        self.assertEqual([v["body"] for v in self.s.note_versions(note["id"])], ["one"])
        self.s.command("note.save", {"id": note["id"], "body": "by the AI", "source": "ai"})
        versions = self.s.note_versions(note["id"])
        self.assertEqual(
            [(v["body"], v["source"]) for v in versions], [("one two three", "ai"), ("one", "edit")]
        )
        # A sitting later than the gap keeps another version.
        self.s.db.execute("UPDATE notes SET updated_at=updated_at-? WHERE id=?", (11 * 60 * 1000, note["id"]))
        self.s.db.execute("UPDATE note_versions SET source='edit'")
        self.s.command("note.save", {"id": note["id"], "body": "later"})
        self.assertEqual(self.s.note_versions(note["id"])[0]["body"], "by the AI")

    def test_a_meetings_note_follows_it_when_it_becomes_a_ticket(self):
        event = self.s.command(
            "event.capture",
            {
                "event": {
                    "title": "Sync",
                    "date": "2026-12-01",
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "event_type": "meeting",
                },
                "ticket": False,
            },
        )
        self.s.command(
            "note.save", {"id": "event:" + event["id"], "title": "Sync", "body": "Attendees: Aiko"}
        )
        made = self.s.command("event.make_tickets", {"ids": [event["id"]], "project_id": self.p["id"]})
        ticket_id = made[0]["ticket"]
        self.assertEqual(self.s.read("note", "ticket:" + ticket_id)["body"], "Attendees: Aiko")
        self.assertTrue(self.s.read("note", "event:" + event["id"])["archived"])
        self.s.command("event.unmake_tickets", {"made": made})
        self.assertEqual(self.s.read("note", "event:" + event["id"])["body"], "Attendees: Aiko")
        self.assertFalse(self.s.read("note", "event:" + event["id"])["archived"])

    def test_import_saves_all_notes_together(self):
        ids = self.s.command(
            "note.import",
            {
                "notes": [
                    {"title": "A", "body": "alpha", "folder": "Old/Work"},
                    {
                        "id": "ticket:" + self.t["id"],
                        "append": True,
                        "text": "from the vault",
                        "heading": "From x.md",
                    },
                ]
            },
        )
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.s.read("note", ids[0])["folder"], "Old/Work")
        self.assertIn("from the vault", self.s.read("note", ids[1])["body"])
        with self.assertRaises(ValueError):
            self.s.command("note.import", {"notes": [{"title": "B"}, {"title": "C", "folder": "/bad"}]})
        self.assertEqual(len(self.s.list("note")), 2)

    def test_clear_workspace_removes_notes_and_their_history(self):
        note = self.s.command("note.save", {"title": "A", "body": "x"})
        self.s.command("note.save", {"id": note["id"], "body": "y", "source": "ai"})
        self.s.command("ticket.save", {"id": self.t["id"], "status": "doing"})
        self.s.command("workspace.clear")
        self.assertEqual(self.s.list("note"), [])
        self.assertEqual(self.s.activity(), [])
        self.assertEqual(self.s.note_versions(note["id"]), [])

    def test_version_18_profile_migrates_to_19(self):
        root = self.s.root
        self.s.command("note.save", {"title": "Old", "body": "kept"})
        self.s.db.execute("DELETE FROM schema_migrations WHERE version>=19")
        for table in ("activity", "note_versions", "review_items"):
            self.s.db.execute("DROP TABLE " + table)
        for column in (
            "note_type",
            "folder",
            "tags",
            "subject_id",
            "date",
            "summary",
            "details",
            "private",
            "pinned",
            "inbox",
            "created_at",
            "updated_at",
            "archived",
            "deleted_at",
        ):
            self.s.db.execute("ALTER TABLE notes DROP COLUMN " + column)
        self.s.db.commit()
        self.s.close()
        self.s = Store(root)
        self.assertTrue(self.s.restore_session() or self.s.login("owner", "pw"))
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        (note,) = self.s.list("note")
        self.assertEqual(
            (note["title"], note["body"], note["note_type"], note["tags"]), ("Old", "kept", "note", [])
        )
        self.s.command("ticket.save", {"id": self.t["id"], "status": "doing"})
        self.assertEqual(len(self.s.activity()), 1)


class SyncNotesTests(unittest.TestCase):
    def test_notes_and_the_change_log_reach_the_other_device(self):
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
            a.command("ticket.save", {"id": t["id"], "status": "review"})
            a.command("note.save", {"id": "day:2026-12-11", "body": "A wrote", "tags": ["log"]})
            for sync in (sa, sb):
                result = sync.run(force=True)
                self.assertTrue(result["connected"], result["error"])
            self.assertEqual(b.read("note", "day:2026-12-11")["tags"], ["log"])
            self.assertEqual([r["new_value"] for r in b.activity(t["id"])], ["review"])
            # Both devices write the same day's note: one record, merged by field.
            b.command("note.save", {"id": "day:2026-12-11", "private": 1})
            for sync in (sb, sa):
                self.assertTrue(sync.run(force=True)["connected"])
            note = a.read("note", "day:2026-12-11")
            self.assertEqual((note["body"], note["private"]), ("A wrote", 1))
            # The hub refuses a note about a day stored under another id.
            a._save("note", {"id": "wrong", "title": "x"})
            a.db.execute(
                "UPDATE outbox SET patch=? WHERE entity_id='wrong'",
                ('{"title": "x", "note_type": "daily", "subject_id": "2026-12-12"}',),
            )
            result = sa.run(force=True)
            self.assertIn("must be saved under day:2026-12-12", result["error"])
        finally:
            a.close()
            b.close()
            hub.close()


class BrainTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.s.settings({"timezone": "Asia/Tokyo"})
        self.p = self.s.command("project.save", {"name": "Translation", "project_key": "TR"})
        self.t = self.s.command(
            "ticket.save",
            {
                "project_id": self.p["id"],
                "title": "Manual for Contoso",
                "ticket_type": "translation",
                "details": {"client": "Contoso Ltd", "direction": "ja-en"},
                "labels": ["Client"],
                "description": "Translate the **user manual**.",
                "checklist": [{"text": "Glossary", "done": True}],
                "due_date": "2026-12-20",
            },
        )
        self.s.command("ticket.save", {"id": self.t["id"], "status": "ready"})
        self.s.command(
            "post.save",
            {
                "ticket_id": self.t["id"],
                "body": "Client sent the glossary\nmore",
                "created_at": ms("2026-12-09", "15:00"),
            },
        )
        self.s.command(
            "time.add",
            {
                "ticket_id": self.t["id"],
                "start_at": ms("2026-12-09", "10:00"),
                "end_at": ms("2026-12-09", "11:30"),
                "note": "First pass",
            },
        )
        self.now = ms("2026-12-11", "12:00")

    def tearDown(self):
        self.s.close()

    def brain(self, public=False):
        return KN.Brain(
            self.s.snapshot(), self.s.note_texts(), self.s.activity(), self.now, ["private"], public
        )

    def test_every_ticket_has_a_note_with_facts_and_a_timeline(self):
        self.s.command(
            "note.save",
            {
                "id": "ticket:" + self.t["id"],
                "title": "x",
                "body": "Remember the style guide.",
                "summary": "Done in two passes.",
            },
        )
        b = self.brain()
        note_id = "ticket:" + self.t["id"]
        self.assertIn(note_id, b.headers)
        text = b.text(note_id)
        for expected in (
            "# TR-" + self.t["id"][:6].upper() + " Manual for Contoso",
            "**Kind:** Translation",
            "**Stage:** In Progress",
            "**Due:** 2026-12-20",
            "1h 30m tracked",
            "**Client:** [Contoso Ltd](note:person:contoso%20ltd)",
            "- [x] Glossary",
            "## Summary\n\nDone in two passes.",
            "Stage: Not Started → In Progress",
            "Comment: Client sent the glossary",
            "2026-12-09 10:00 · Worked 10:00–11:30 (1h 30m) — First pass",
            "## Your notes\n\nRemember the style guide.",
        ):
            self.assertIn(expected, text)
        # Deleted tickets keep notes that hold text; others leave the Brain.
        bare = self.s.command("ticket.save", {"project_id": self.p["id"], "title": "Bare"})
        self.s.command("trash.delete", {"kind": "ticket", "id": bare["id"]})
        self.s.command("trash.delete", {"kind": "ticket", "id": self.t["id"]})
        b = self.brain()
        self.assertNotIn("ticket:" + bare["id"], b.headers)
        self.assertEqual(b.headers[note_id]["state"], "deleted")
        self.assertIn("Moved to the Trash", b.text(note_id))

    def test_days_weeks_and_months(self):
        self.s.command(
            "block.save",
            {"ticket_id": self.t["id"], "date": "2026-12-15", "start_time": "13:00", "end_time": "15:00"},
        )
        self.s.command(
            "block.save",
            {"ticket_id": self.t["id"], "date": "2027-02-01", "start_time": "13:00", "end_time": "15:00"},
        )
        b = self.brain()
        days = sorted(h["date"] for h in b.headers.values() if h["type"] == "daily")
        self.assertIn("2026-12-09", days)
        self.assertIn("2026-12-10", days)  # a working day after the first activity
        self.assertIn("2026-12-11", days)  # today
        self.assertNotIn("2026-12-12", days)  # Saturday, nothing planned
        self.assertIn("2026-12-15", days)  # planned within two weeks
        self.assertNotIn("2027-02-01", days)
        day = b.text("day:2026-12-09")
        self.assertIn("TR-" + self.t["id"][:6].upper() + " Manual for Contoso — 1h 30m: First pass", day)
        self.assertIn("Comments on:", day)
        self.assertIn("(note:week:2026-12-06)", day)
        self.assertIn("13:00–15:00 Work block", b.text("day:2026-12-15"))
        week = b.text("week:2026-12-06")
        self.assertIn("[Wednesday, 9 December 2026](note:day:2026-12-09)", week)
        self.assertIn("Translation — 1h 30m", week)
        self.s.command(
            "workweek.save",
            {"id": "2026-12-06", "week_start": "2026-12-06", "summary": "Shipped the manual draft."},
        )
        self.assertIn("## What I did\n\nShipped the manual draft.", self.brain().text("week:2026-12-06"))
        self.assertIn("(note:week:2026-12-06)", b.text("month:2026-12"))

    def test_meetings_projects_and_people(self):
        event = self.s.command(
            "event.capture",
            {
                "event": {
                    "title": "Kickoff",
                    "date": "2026-12-10",
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "event_type": "meeting",
                },
                "project_id": self.p["id"],
            },
        )
        plain = self.s.command(
            "event.capture",
            {
                "event": {
                    "title": "Vendor call",
                    "date": "2026-12-11",
                    "start_time": "14:00",
                    "end_time": "15:00",
                    "event_type": "meeting",
                },
                "ticket": False,
            },
        )
        meeting = "ticket:" + event["ticket_id"]
        self.s.command(
            "note.save",
            {
                "id": meeting,
                "title": "Kickoff",
                "body": "Attendees: Aiko Tanaka, Ben\n\n## Decisions\n\n- Use the client glossary\n",
            },
        )
        b = self.brain()
        self.assertEqual(b.headers[meeting]["type"], "meeting")
        self.assertEqual(b.headers["event:" + plain["id"]]["type"], "meeting")
        self.assertEqual(b.render(meeting)["template"], KN.MEETING_TEMPLATE)
        self.assertIn("Kickoff](note:" + meeting + ")", b.text("day:2026-12-10"))
        self.assertIn("Use the client glossary", b.text("month:2026-12"))
        people = {h["title"]: h for h in b.headers.values() if h["type"] == "person"}
        self.assertEqual(set(people), {"Contoso Ltd", "Aiko Tanaka", "Ben"})
        self.assertEqual(people["Contoso Ltd"]["state"], "client")
        self.assertIn("Manual for Contoso", b.text("person:contoso ltd"))
        self.assertIn("Kickoff", b.text("person:aiko tanaka"))
        project = b.text("project:" + self.p["id"])
        self.assertIn("### In Progress (1)", project)
        self.assertIn("## Meetings", project)
        self.assertIn("## Clients", project)
        # An alias joins another spelling to the same page.
        self.s.command(
            "note.save",
            {
                "id": "person:contoso ltd",
                "title": "Contoso",
                "details": {"aliases": ["Contoso Ltd", "コントソ"]},
            },
        )
        b = self.brain()
        self.assertEqual(b.resolve("コントソ"), "person:contoso ltd")
        self.assertEqual(len([h for h in b.headers.values() if h["type"] == "person"]), 3)

    def test_links_tags_and_private_notes(self):
        guide = self.s.command(
            "note.save",
            {"title": "Style guide", "note_type": "reference", "body": "Use #terms and #private/ish.\n"},
        )
        key = "TR-" + self.t["id"][:6].upper()
        log = self.s.command(
            "note.save",
            {
                "title": "Log",
                "body": "See [[Style guide]], %s and 2026-12-09. Password: hunter2\n#private" % key,
            },
        )
        b = self.brain()
        self.assertEqual(b.resolve("style guide"), guide["id"])
        self.assertEqual(b.resolve(key), "ticket:" + self.t["id"])
        self.assertEqual(b.resolve("2026-12-09"), "day:2026-12-09")
        self.assertEqual(b.resolve("Translation"), "project:" + self.p["id"])
        self.assertEqual(
            b.links_in(b.stored[log["id"]]["body"]), [guide["id"], "ticket:" + self.t["id"], "day:2026-12-09"]
        )
        self.assertEqual(b.backlinks(guide["id"]), [log["id"]])
        self.assertEqual(b.headers[guide["id"]]["tags"], ["terms", "private/ish"])
        self.assertFalse(b.headers[guide["id"]]["private"])
        self.assertTrue(b.headers[log["id"]]["private"])
        self.assertIn(("terms", 1), b.tags())
        public = self.brain(public=True)
        self.assertNotIn(log["id"], public.headers)
        self.assertNotIn("Log", public.text("day:" + public.today))
        secret = self.s.command(
            "note.save", {"title": "Setup", "body": "token: abc123\nkey ghp_abcdefghijklmnopqrstuv\nfine"}
        )
        text = self.brain(public=True).text(secret["id"])
        self.assertNotIn("abc123", text)
        self.assertNotIn("ghp_abcdefghijklmnop", text)
        self.assertIn("fine", text)
        self.assertIn("abc123", self.brain().text(secret["id"]))

    def test_the_index_searches_and_reads_in_pieces(self):
        index = KD.Index(self.s.root / KD.INDEX_FILE)
        try:
            self.s.command(
                "note.save",
                {
                    "title": "翻訳メモ",
                    "note_type": "reference",
                    "body": "用語集は顧客から受け取る。\n\n## Checks\n\nNumbers and units.\n"
                    + "filler line\n" * 600,
                },
            )
            secret = self.s.command(
                "note.save", {"title": "Private plan", "body": "glossary budget", "private": 1}
            )
            b = self.brain()
            account = self.s.account["id"]
            self.assertEqual(index.refresh(b, account), len(b.headers))
            self.assertEqual(index.refresh(b, account), 0)
            hits = index.search(b, account, "glossary")
            self.assertTrue(any(h["id"] == "ticket:" + self.t["id"] for h in hits))
            self.assertTrue(any(h["id"] == secret["id"] for h in hits))
            self.assertNotIn(
                secret["id"], [h["id"] for h in index.search(self.brain(public=True), account, "glossary")]
            )
            (jp,) = index.search(b, account, "用語集", kinds=["reference"])
            self.assertEqual(jp["title"], "翻訳メモ")
            piece = KD.read(b, "翻訳メモ", section="Checks")
            self.assertTrue(piece["text"].startswith("## Checks"))
            whole = KD.read(b, jp["id"], max_chars=1000)
            self.assertIsNotNone(whole["next_offset"])
            rest = KD.read(b, jp["id"], offset=whole["next_offset"], max_chars=12000)
            self.assertLessEqual(len(rest["text"]), 12000)
            with self.assertRaises(KD.KnowledgeError):
                KD.read(b, "No such note")
            listed = KD.listing(b, kind="reference")
            self.assertEqual([n["title"] for n in listed], ["翻訳メモ"])
            self.assertTrue(KD.listing(b, project="TR"))
            self.s.command("note.save", {"id": jp["id"], "body": "changed"})
            self.assertEqual(index.refresh(self.brain(), account), 1)
        finally:
            index.close()

    def test_import_plan_reads_a_markdown_folder(self):
        root = BASE / uuid.uuid4().hex / "vault"
        (root / "Work" / "Clients").mkdir(parents=True)
        (root / ".obsidian").mkdir()
        (root / "Passwords").mkdir()
        (root / "DayFrame" / "Tickets").mkdir(parents=True)
        key = "TR-" + self.t["id"][:6].upper()
        (root / "Work" / "Clients" / "Contoso.md").write_text(
            "---\ncreated: 2026-11-02T09:30\ntags: [client, dayframe]\n---\n# Contoso\n\nPrefers British spelling. #style\n",
            encoding="utf-8",
        )
        (root / ".obsidian" / "app.md").write_text("x", encoding="utf-8")
        (root / "Passwords" / "bank.md").write_text("secret", encoding="utf-8")
        (root / "my secret plan.md").write_text("secret", encoding="utf-8")
        (root / "Huge.md").write_text("x" * 100_001, encoding="utf-8")
        (root / "DayFrame" / "Tickets" / (key + " Manual.md")).write_text(
            "- Ticket: %s\n\nOwner wrote this.\n" % key, encoding="utf-8"
        )
        notes, skipped = KD.import_plan(root, self.s.snapshot())
        self.assertEqual(sorted(s[0] for s in skipped), ["Huge.md", "my secret plan.md"])
        client = next(n for n in notes if n.get("title") == "Contoso")
        self.assertEqual(client["folder"], "Work/Clients")
        self.assertEqual(client["tags"], ["client"])
        self.assertEqual(client["date"], "2026-11-02")
        self.assertEqual(client["body"], "Prefers British spelling. #style\n")
        ticket = next(n for n in notes if n.get("append"))
        self.assertEqual(ticket["id"], "ticket:" + self.t["id"])
        ids = self.s.command("note.import", {"notes": notes})
        b = self.brain()
        self.assertIn("Owner wrote this.", b.text("ticket:" + self.t["id"]))
        imported = next(i for i in ids if b.headers[i]["title"] == "Contoso")
        self.assertEqual(b.headers[imported]["tags"], ["client", "style"])
        self.assertEqual(b.headers[imported]["folder"], "Work/Clients")


if __name__ == "__main__":
    unittest.main()
