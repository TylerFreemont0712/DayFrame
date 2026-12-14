"""The translation workbench (D-130): its own SQLite database, the fill pipeline, proposals,
termbase, memory, rules, review sheets, learning and permanent deletion with a backup.

Every database lives under build/test-data; all text is made up.
"""

import io
import shutil
import sqlite3
import unittest
import uuid
from importlib import resources
from pathlib import Path

from dayframe.translate.errors import ConflictError, ValidationError, WorkspaceError
from dayframe.translate.workbench import Workbench, ai_actor, check_actor, human_actor
from dayframe.translate.workbench.db import import_file
from dayframe.translate.workbench.review import HEADERS

BASE = Path("build/test-data").absolute()
LINES = [
    ("menu.load", "ロード"),
    ("item.1", "ポーションを3個手に入れた。"),
    ("msg.1", "勇者は剣を抜いた。"),
    ("msg.2", "港町の朝は賑やかだ。"),
]


def csv_bytes(lines):
    return ("key,ja,en\n" + "".join("%s,%s,\n" % pair for pair in lines)).encode("utf-8")


class WorkbenchCase(unittest.TestCase):
    def setUp(self):
        self.root = BASE / ("translate-" + uuid.uuid4().hex[:8])
        self.root.mkdir(parents=True)
        self.wb = Workbench(self.root / "translation.db", "human:tester")
        self.project = self.wb.create_project("Harbor Tale", direction="ja>en")
        self.pid = self.project["id"]

    def tearDown(self):
        self.wb.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def import_lines(self, lines=LINES, name="strings.csv"):
        return self.wb.import_bytes(self.pid, csv_bytes(lines), name)

    def row(self, key):
        return next(r for r in self.wb.rows(self.pid) if r["key"] == key)


class ActorTests(unittest.TestCase):
    def test_actor_names(self):
        self.assertEqual(human_actor("Sam Lee"), "human:Sam_Lee")
        self.assertEqual(ai_actor("qwen3:8b q4"), "ai:qwen3_8b_q4")
        self.assertEqual(check_actor("system:learner"), "system:learner")
        with self.assertRaises(ValidationError):
            check_actor("robot:x")


class PipelineTests(WorkbenchCase):
    def test_fill_proposals_and_approval_feed_the_memory(self):
        self.wb.tm_add(self.pid, "ロード", "Load")
        glossary = self.wb.default_glossary(self.pid)
        self.wb.add_concept(
            glossary["id"], [{"lang": "ja", "text": "ポーション"}, {"lang": "en", "text": "Potion"}]
        )
        self.wb.create_rule(
            self.pid, name="items", direction="ja>en",
            source_regex=r"^(?P<item>.+?)を(?P<n>\d+)個手に入れた(?P<end>[。！]*)$",
            target_template="Obtained {item} x{n}{end}", slots={"n": "number", "end": "punct", "item": "termbase"},
        )  # fmt: skip
        summary = self.import_lines()
        self.assertEqual(summary["added"], 4)
        job = self.wb.run_fill(self.pid)
        self.assertEqual(job["status"], "done")
        self.assertEqual(self.row("menu.load")["target"], "Load")
        self.assertEqual(self.row("item.1")["target"], "Obtained Potion x3.")
        self.assertEqual(self.row("msg.1")["flags"], ("needs_translation",))
        self.assertTrue(self.wb.replay_run(job["id"])["identical"])

        line = self.row("msg.1")
        ai = self.wb.acting_as(ai_actor("local"))
        proposal = ai.submit_translation(
            line["id"], "The hero drew the sword.", base_revision=line["revision"]
        )
        self.assertEqual(self.wb.count_pending()["translation"], 1)
        with self.assertRaisesRegex(ValidationError, "only the owner"):
            ai.accept(proposal["id"])
        with self.assertRaisesRegex(ValidationError, "only the owner"):
            ai.reject(proposal["id"])
        accepted = self.wb.accept(proposal["id"], edited="The hero drew his sword.")
        self.assertEqual(accepted["status"], "accepted")
        current = self.wb.translation(line["id"])
        self.assertEqual((current["target"], current["status"]), ("The hero drew his sword.", "approved"))
        found = self.wb.tm_lookup(self.pid, "勇者は剣を抜いた。", "ja")
        self.assertEqual([m.to_dict()["target"] for m in found], ["The hero drew his sword."])

        data, name = self.wb.export_bytes(summary["document"]["id"])
        self.assertEqual(name, "strings.translated.csv")
        self.assertIn("msg.1,勇者は剣を抜いた。,The hero drew his sword.", data.decode("utf-8-sig"))
        _content, _profile, _doc, targets = self.wb.export_targets(
            summary["document"]["id"], overrides={line["id"]: "PREVIEW"}
        )
        self.assertIn("PREVIEW", [text for _locator, text in targets])
        self.assertNotIn("The hero drew his sword.", [text for _locator, text in targets])

    def test_edits_history_and_conflicts(self):
        self.import_lines()
        line = self.row("msg.2")
        first = self.wb.set_target(line["id"], "The port is busy.", base_revision=line["revision"])
        with self.assertRaises(ConflictError):
            self.wb.set_target(line["id"], "Stale edit", base_revision=line["revision"])
        second = self.wb.set_target(line["id"], "The harbor town is lively.", base_revision=first["revision"])
        self.assertEqual([r["target"] for r in self.wb.history(line["id"])][-2:],
                         ["The port is busy.", "The harbor town is lively."])  # fmt: skip
        restored = self.wb.restore_revision(line["id"], first["revision"], base_revision=second["revision"])
        self.assertEqual(restored["target"], "The port is busy.")
        preview = self.wb.replace_preview(self.pid, "port", "harbor")
        self.assertEqual(len(preview), 1)
        done = self.wb.bulk_replace(
            self.pid, "port", "harbor", segment_ids=[line["id"]],
            expected_revisions={line["id"]: restored["revision"]},
        )  # fmt: skip
        self.assertEqual(self.wb.translation(line["id"])["target"], "The harbor is busy.")
        self.assertTrue(done)

    def test_reimport_keeps_work_and_marks_changed_sources(self):
        first = self.import_lines()
        line = self.row("msg.1")
        self.wb.approve(line["id"], base_revision=line["revision"], target="The hero drew his sword.")
        changed = [(k, s if k != "msg.1" else "勇者は盾を構えた。") for k, s in LINES]
        again = self.wb.import_bytes(self.pid, csv_bytes(changed), "strings.csv")
        self.assertEqual(again["document"]["id"], first["document"]["id"])
        self.assertEqual(again["changed"], 1)
        self.assertIn("source_changed", self.row("msg.1")["flags"])
        unchanged = self.wb.import_bytes(self.pid, csv_bytes(changed), "strings.csv")
        self.assertEqual((unchanged["added"], unchanged["changed"]), (0, 0))


class TermbaseTests(WorkbenchCase):
    def test_concepts_snapshots_import_export_and_deletion(self):
        glossary = self.wb.default_glossary(self.pid)
        concept = self.wb.add_concept(
            glossary["id"], [{"lang": "ja", "text": "勇者"}, {"lang": "en", "text": "hero"}]
        )
        hits = self.wb.find_terms(self.pid, "勇者は剣を抜いた。", "ja")
        self.assertEqual([h["concept_id"] for h in hits], [concept["id"]])
        with self.assertRaises(ConflictError):
            self.wb.update_concept(concept["id"], base_revision=concept["revision"] + 5, notes="x")
        updated = self.wb.update_concept(
            concept["id"], base_revision=concept["revision"], notes="main character"
        )
        self.assertEqual(updated["revision"], concept["revision"] + 1)
        self.assertEqual(len(self.wb.concept_history(concept["id"])), 2)

        sheet = self.root / "terms.csv"
        sheet.write_text("ja,en,category\n港町,harbor town,place\n剣,sword,item\n", encoding="utf-8")
        result = self.wb.import_terms_file(glossary["id"], sheet)
        self.assertEqual((result["created"], result["errors"]), (2, []))
        out = self.root / "export.xlsx"
        self.wb.export_terms_file(out, glossary["id"])
        self.assertTrue(out.is_file())
        old = self.wb.snapshot(self.pid)

        report = self.wb.delete_concepts([concept["id"]])
        self.assertEqual(report["counts"]["terms"], 1)
        self.assertTrue((self.root / "backups" / report["backup"]).is_file())
        self.assertEqual(self.wb.find_terms(self.pid, "勇者", "ja"), [])
        diff = self.wb.diff_snapshots(old["id"], self.wb.snapshot(self.pid)["id"])
        self.assertEqual(len(diff["removed"]), 1)
        gone = self.wb.delete_glossary(glossary["id"], backup=False)
        self.assertEqual(gone["counts"]["terms"], 2)
        self.assertIsNone(gone["backup"])

    def test_the_owner_accepts_term_candidates_and_others_propose(self):
        lines = [
            ("l%d" % i, text)
            for i, text in enumerate(["魔導書を開いた。", "魔導書が光る。", "魔導書を閉じた。"])
        ]
        self.import_lines(lines)
        found = self.wb.extract_term_candidates(self.pid, min_frequency=2)
        self.assertGreater(found["new"], 0)
        texts = {c["text"]: c for c in self.wb.term_candidates(self.pid)}
        self.assertIn("魔導書", texts)
        learner = self.wb.acting_as("system:learner")
        proposed = learner.accept_candidate(texts["魔導書"]["id"], target="grimoire")
        self.assertIn("proposal", proposed)
        self.assertEqual(proposed["candidate"]["status"], "accepted")
        others = [c for c in self.wb.term_candidates(self.pid) if c["id"] != texts["魔導書"]["id"]]
        if others:
            self.assertEqual(self.wb.reject_candidate(others[0]["id"])["status"], "rejected")


class ReviewTests(WorkbenchCase):
    def test_review_sheet_round_trip_and_conflicts(self):
        import openpyxl

        self.import_lines()
        line = self.row("msg.2")
        data = self.wb.export_review_sheet(self.pid)
        book = openpyxl.load_workbook(io.BytesIO(data))
        sheet = book["Review"]
        col = {
            HEADERS[str(c.value).casefold()]: c.column for c in sheet[1] if str(c.value).casefold() in HEADERS
        }
        for r in range(2, sheet.max_row + 1):
            if sheet.cell(r, col["segment_id"]).value == line["id"]:
                sheet.cell(r, col["target"]).value = "The harbor town is lively in the morning."
                sheet.cell(r, col["approve"]).value = "yes"
        buf = io.BytesIO()
        book.save(buf)
        result = self.wb.import_review_sheet(buf.getvalue())
        self.assertEqual(result["approved"], [line["id"]])
        self.assertEqual(self.wb.translation(line["id"])["status"], "approved")
        again = self.wb.import_review_sheet(data)
        self.assertEqual(again["conflicts"], [])
        self.assertEqual(again["approved"], [])

    def test_questions_and_autosaved_drafts(self):
        self.import_lines()
        line = self.row("msg.1")
        query = self.wb.raise_query(line["id"], "Is the hero a woman?")
        self.assertIn("query_open", self.row("msg.1")["flags"])
        self.wb.answer_query(query["id"], "Unknown; keep it neutral.", close=True)
        self.assertNotIn("query_open", self.row("msg.1")["flags"])
        self.wb.save_draft("segment", line["id"], {"target": "half typed"})
        self.assertEqual(self.wb.load_draft("segment", line["id"])["content"], {"target": "half typed"})
        self.wb.discard_draft("segment", line["id"])
        self.assertIsNone(self.wb.load_draft("segment", line["id"]))


class LearningTests(WorkbenchCase):
    def test_repeated_corrections_become_learner_proposals_once(self):
        lines = [("l%d" % i, "%d番目の宿屋に泊まった。" % i) for i in range(3)]
        self.import_lines(lines)
        ai = self.wb.acting_as(ai_actor("local"))
        for key, _source in lines:
            line = self.row(key)
            proposal = ai.submit_translation(line["id"], "Stayed at the hotel number %s." % key[1:], base_revision=line["revision"])  # fmt: skip
            self.wb.accept(proposal["id"], edited="Stayed at the inn number %s." % key[1:])
        mined = self.wb.mine_edits(self.pid)
        self.assertEqual(mined["edits"], 3)
        self.assertEqual([(p["kind"], p["find"], p["replace"]) for p in mined["proposals"]],
                         [("substitution", "hotel", "inn")])  # fmt: skip
        self.assertEqual(self.wb.mine_edits(self.pid)["proposals"], [])
        progress = self.wb.progress(self.pid)
        self.assertEqual(progress["approved"], 3)
        self.assertEqual(progress["trust"]["ai:local"]["accepted_after_edit"], 3)
        overview = self.wb.document_rows(self.pid)
        self.assertEqual((overview[0]["status"], overview[0]["percent_approved"]), ("complete", 100))
        self.assertEqual(self.wb.project_rows()[0]["proposals"], 1)
        # This week's approvals were all corrected first; what the owner accepts is listed as learned.
        week = self.wb.trend(self.pid, weeks=4)
        self.assertEqual(len(week), 4)
        self.assertEqual((week[-1]["approved"], week[-1]["corrected"], week[-1]["as_they_were"]), (3, 3, 0.0))
        self.assertIsNone(week[0]["as_they_were"])
        self.assertEqual(self.wb.learned(self.pid), [])
        self.wb.accept(mined["proposals"][0]["proposal_id"])
        self.assertEqual([p["kind"] for p in self.wb.learned(self.pid)], ["substitution"])
        line = self.row("l0")
        self.wb.approve(line["id"], base_revision=line["revision"], target="Stayed at inn number 0.")
        self.assertEqual(self.wb.trend(self.pid, weeks=1)[0]["approved"], 4)


class DeletionTests(WorkbenchCase):
    def test_documents_and_projects_are_backed_up_before_deletion(self):
        summary = self.import_lines()
        line = self.row("msg.1")
        self.wb.approve(line["id"], base_revision=line["revision"], target="The hero drew his sword.")
        report = self.wb.delete_document(summary["document"]["id"])
        self.assertEqual((report["counts"]["segments"], report["counts"]["tm_units"]), (4, 1))
        self.assertTrue((self.root / "backups" / report["backup"]).is_file())
        self.assertEqual(self.wb.tm_count(self.pid), 0)
        self.import_lines(name="again.csv")
        report = self.wb.delete_project(self.pid)
        self.assertEqual(report["counts"]["segments"], 4)
        self.assertEqual(self.wb.list_projects(), [])
        # Shared starter and reference glossaries are never deleted with a project.
        self.assertTrue(
            all(g["name"].startswith(("Starter: ", "Reference: ")) for g in self.wb.list_glossaries())
        )


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / ("translate-migrate-" + uuid.uuid4().hex[:8])
        self.root.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def locforge_file(self, revision="0005"):
        path = self.root / "locforge.db"
        script = resources.files("dayframe.translate").joinpath("schema.sql").read_text("utf-8")
        with sqlite3.connect(path) as conn:
            conn.executescript(script)
            conn.executescript(
                "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);"
                "CREATE TABLE packets (id INTEGER PRIMARY KEY);"
                "INSERT INTO alembic_version VALUES ('%s');"
                "INSERT INTO projects (name, slug, direction, config_json, config_hash, archived, created_at, updated_at)"
                " VALUES ('Sample', 'sample', 'ja>en', '{}', '', 0, '2026-01-01 00:00:00.000000',"
                " '2026-01-01 00:00:00.000000');" % revision
            )
        conn.close()
        return path

    def test_a_locforge_copy_opens_and_the_original_is_untouched(self):
        source = self.locforge_file()
        before = source.read_bytes()
        target = import_file(source, self.root / "translation.db")
        wb = Workbench(target, "human:tester")
        try:
            self.assertEqual(wb.db.scalar("PRAGMA user_version"), 1)
            tables = {
                r[0] for r in wb.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            self.assertNotIn("alembic_version", tables)
            self.assertNotIn("packets", tables)
            self.assertEqual([p["name"] for p in wb.list_projects()], ["Sample"])
        finally:
            wb.close()
        self.assertEqual(source.read_bytes(), before)
        with self.assertRaises(WorkspaceError):
            import_file(source, target)

    def test_other_revisions_are_refused(self):
        source = self.locforge_file("0004")
        target = import_file(source, self.root / "translation.db")
        with self.assertRaisesRegex(WorkspaceError, "revision 0004"):
            Workbench(target, "human:tester")


if __name__ == "__main__":
    unittest.main()
