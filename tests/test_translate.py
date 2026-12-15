"""Translation jobs and the Translate page (D-096, D-130–D-137): routing rules, file samples, and
the page on the built-in workbench (jobs, the editor, proposals, the library tabs and moving
LocForge's work in).

Every test has its own profile under build/test-data; the LocForge workspace is made up.
"""

import json
import sqlite3
import sys
import threading
import time
import unittest
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from dayframe.core import domain as D
from dayframe.core import preferences as PREFS
from dayframe.core import translation as TR
from dayframe.data.store import Store
from dayframe.integrations import assistant as A
from dayframe.integrations import drafts as DR
from dayframe.integrations import llm
from dayframe.integrations import scans as SC
from dayframe.integrations import workbench as W
from dayframe.translate.workbench import Workbench

BASE = Path("build/test-data").absolute()
TOKYO = ZoneInfo("Asia/Tokyo")
NOW = int(datetime(2026, 12, 7, 14, 0, tzinfo=TOKYO).timestamp() * 1000)  # a Monday
SCRIPT = "港町リエラ。朝の市場は今日も賑やかだ。\nミナ「起きて！船が出ちゃうよ！」\n店主「いらっしゃい、新鮮な魚だよ」\n"


def job(**fields):
    details = fields.pop("details", {})
    return {
        "id": fields.pop("id", uuid.uuid4().hex),
        "ticket_type": "translation",
        "archived": 0,
        "status": "ready",
        "due_date": "",
        "created_at": 0,
        "completed_at": 0,
        "details": details,
        **fields,
    }


def made_up_locforge(workspace):
    """A LocForge workspace as LocForge leaves it: a workbench database with its Alembic table."""
    workspace.mkdir(parents=True)
    source = workspace / "locforge.db"
    wb = Workbench(source, "human:tester")
    project = wb.create_project("Sample client", direction="ja>en")
    doc = wb.import_bytes(project["id"], "key,ja,en\na,港町の朝,\nb,船が出る,\n".encode("utf-8"), "lines.csv")
    wb.close()
    with sqlite3.connect(source) as conn:
        conn.executescript(
            "PRAGMA user_version=0; CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY);"
            "INSERT INTO alembic_version VALUES ('0005');"
            # LocForge never had DayFrame's later tables.
            "DROP TABLE phrase_pairs; DROP TABLE alignments; DROP TABLE character_profiles;"
            "DROP TABLE fit_changes; DROP TABLE fit_runs;"
        )
    conn.close()
    return source, doc["document"]["id"]


class RuleTests(unittest.TestCase):
    def test_direction_type_and_checklist_come_from_the_file(self):
        self.assertEqual(TR.detect_direction([SCRIPT]), "ja>en")
        self.assertEqual(TR.detect_direction(["Please translate the attached memo by Friday."]), "en>ja")
        self.assertEqual(TR.detect_direction(["", "123"]), "")
        self.assertEqual(TR.guess_type("ev01_シナリオ.xlsx"), "game_script")
        self.assertEqual(TR.guess_type("Q3 review.pptx"), "slides")
        self.assertEqual(TR.guess_type("expense app guide.docx"), "manual")
        self.assertEqual(TR.guess_type("training.srt"), "subtitles")
        self.assertEqual(TR.guess_type("strings.json"), "game_ui")
        self.assertEqual(TR.guess_type("unknown.bin"), "other")
        self.assertEqual(TR.kit("game_ui"), "game")
        self.assertEqual(TR.kit("memo"), "business")
        steps = TR.checklist("game_script")
        self.assertEqual(steps[0], {"text": "Import and fill from memory, terms and rules", "done": False})
        self.assertIn("placeholders", steps[2]["text"])
        self.assertEqual(TR.source_characters(["港町 リエラ", "ab c"]), 8)

    def test_estimates_start_from_a_default_speed_and_learn_from_finished_jobs(self):
        self.assertEqual(TR.estimate(1000, "ja>en"), (120, False))
        self.assertEqual(TR.estimate(10, "ja>en"), (TR.MIN_ESTIMATE, False))
        done = job(status="done", completed_at=5, details={"direction": "ja>en", "characters": 3000})
        entries = [{"ticket_id": done["id"], "start_at": 0, "end_at": 2 * 3_600_000}]
        self.assertEqual(TR.speed([done], entries, "ja>en"), (1500, True))
        self.assertEqual(TR.estimate(1500, "ja>en", [done], entries), (60, True))
        # Another direction keeps its own default.
        self.assertEqual(TR.speed([done], entries, "en>ja"), (TR.DEFAULT_SPEED["en>ja"], False))

    def test_clients_remember_their_locforge_project(self):
        older = job(created_at=1, details={"client": "Acme", "locforge_project": "Acme Games"})
        newer = job(created_at=2, details={"client": "acme ", "locforge_project": "Acme 2027"})
        other = job(created_at=3, details={"client": "Birch"})
        tickets = [older, newer, other, job(archived=1, details={"client": "Gone"})]
        self.assertEqual(TR.clients(tickets), ["Birch", "acme"])
        self.assertEqual(TR.project_for_client(tickets, "ACME"), "Acme 2027")
        self.assertEqual(TR.project_for_client(tickets, "Birch"), "")
        self.assertEqual(TR.safe_project_name("  Acme   Games "), "Acme Games")

    def test_free_slots_keep_to_work_hours_and_avoid_each_other(self):
        root = BASE / uuid.uuid4().hex
        s = Store(root / "profile")
        try:
            s.register("owner", "pw")
            s.command(
                "event.save",
                {"title": "Meeting", "date": "2026-12-08", "start_time": "13:00", "end_time": "14:00"},
            )
            snapshot = s.snapshot()
        finally:
            s.close()
        zone = "Asia/Tokyo"
        # Today from 14:00 (now), never in the past.
        self.assertEqual(
            TR.free_slot(snapshot, "2026-12-09", 120, zone, NOW), ("2026-12-07", "14:00", "16:00")
        )
        slots = TR.plan_slots(snapshot, "2026-12-09", [120, 120, 120, 300], zone, NOW)
        self.assertEqual(slots[0], ("2026-12-07", "14:00", "16:00"))
        self.assertEqual(slots[1], ("2026-12-07", "16:00", "18:00"))
        # Tuesday: 09:00–12:00 is free before lunch and the meeting.
        self.assertEqual(slots[2], ("2026-12-08", "09:00", "11:00"))
        # Blocks are at most three hours.
        self.assertEqual(slots[3], ("2026-12-08", "14:00", "17:00"))
        # Nothing before a deadline that has passed.
        self.assertIsNone(TR.free_slot(snapshot, "2026-12-06", 60, zone, NOW))

    def test_document_names_jobs_and_steps(self):
        self.assertEqual(TR.unique_name("a.xlsx", ["b.xlsx"], "2026-12-07"), "a.xlsx")
        self.assertEqual(TR.unique_name("a.xlsx", ["A.xlsx"], "2026-12-07"), "a (2026-12-07).xlsx")
        taken = ["a.xlsx", "a (2026-12-07).xlsx"]
        self.assertEqual(TR.unique_name("a.xlsx", taken, "2026-12-07"), "a (2026-12-07 2).xlsx")
        late = job(due_date="2026-12-08", created_at=2)
        early = job(due_date="2026-12-07", created_at=3)
        loose = job(created_at=1)
        delivered = job(status="done", completed_at=9)
        tickets = [late, early, loose, delivered, {**job(), "ticket_type": "task"}]
        self.assertEqual(
            [t["id"] for t in TR.visible(tickets, "open")], [early["id"], late["id"], loose["id"]]
        )
        self.assertEqual([t["id"] for t in TR.visible(tickets, "done")], [delivered["id"]])
        self.assertEqual(len(TR.visible(tickets, "all")), 4)
        steps = TR.checklist("memo")
        ticked = TR.tick_step(steps, "Run QA")
        self.assertEqual([s["done"] for s in ticked], [False, False, False, True, False, False])
        self.assertIsNone(TR.tick_step(ticked, "Run QA"))
        self.assertTrue(all(s["done"] for s in TR.deliver_steps(steps)))
        self.assertEqual(TR.duration(135), "2h 15m")
        self.assertEqual(TR.duration(45), "45m")
        files = [
            {"owner_kind": "ticket", "owner_id": "t", "archived": 0, "role": "other", "name": "notes.txt", "created_at": 3},
            {"owner_kind": "ticket", "owner_id": "t", "archived": 0, "role": "source", "name": "a.docx", "created_at": 1},
            {"owner_kind": "ticket", "owner_id": "t", "archived": 0, "role": "other", "name": "pic.png", "created_at": 5},
        ]  # fmt: skip
        self.assertEqual(TR.source_file(files, "t")["name"], "a.docx")
        files[1]["archived"] = 1
        self.assertEqual(TR.source_file(files, "t")["name"], "notes.txt")
        files[0]["archived"] = 1
        self.assertEqual(TR.source_file(files, "t")["name"], "pic.png")
        used = job(details={"locforge_document": 4})
        self.assertEqual(TR.linked_documents([used]), {4})
        self.assertEqual(TR.linked_documents([used], used["id"]), set())

    def test_translation_preferences_are_checked(self):
        PREFS.validate({"locforgeActor": "", "locforgeFolder": "C:\\Program1\\Translation"})
        PREFS.validate({"locforgeActor": "human:tyler.f"})
        for bad in ("tyler", "robot:x", "human:two words"):
            with self.assertRaises(ValueError):
                PREFS.validate({"locforgeActor": bad})
        self.assertEqual(W.human_actor("Tyler F"), "human:Tyler_F")
        self.assertEqual(W.human_actor(""), "human:owner")


class SampleTextTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.root.mkdir(parents=True)

    def test_text_is_read_from_documents_spreadsheets_and_plain_files(self):
        docx = self.root / "memo.docx"
        with zipfile.ZipFile(docx, "w") as archive:
            archive.writestr(
                "word/document.xml",
                "<w:document><w:body><w:p><w:r><w:t>在宅勤務について</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>R&amp;D</w:t></w:r></w:p></w:body></w:document>",
            )
        self.assertEqual(W.sample_text(docx).split(), ["在宅勤務について", "R&D"])
        xlsx = self.root / "scene.xlsx"
        with zipfile.ZipFile(xlsx, "w") as archive:
            archive.writestr("xl/sharedStrings.xml", "<sst><si><t>ID</t></si><si><t>おはよう</t></si></sst>")
            archive.writestr(
                "xl/worksheets/sheet1.xml",
                '<worksheet><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c><c><v>42</v></c></row></worksheet>',
            )
        self.assertEqual(W.sample_text(xlsx).split(), ["ID", "おはよう"])
        srt = self.root / "training.srt"
        srt.write_text(
            "1\n00:00:01,000 --> 00:00:03,000\nようこそ\n\n2\n00:00:04,000 --> 00:00:05,000\n次へ\n",
            encoding="utf-8",
        )
        self.assertEqual(W.sample_text(srt).split(), ["ようこそ", "次へ"])
        page = self.root / "faq.html"
        page.write_text(
            "<html><style>p{}</style><body><p>よくある質問 &amp; 回答</p></body></html>", encoding="utf-8"
        )
        self.assertEqual(W.sample_text(page).split(), ["よくある質問", "&", "回答"])
        sjis = self.root / "notice.txt"
        sjis.write_bytes("お知らせ".encode("cp932"))
        self.assertEqual(W.sample_text(sjis), "お知らせ")
        self.assertEqual(W.sample_text(self.root / "scan.pdf"), "")
        self.assertEqual(W.sample_text(self.root / "missing.docx"), "")


class StubModel:
    """Answers draft requests the way a model would: "EN " + each line's source, as JSON in a
    code fence after its thinking."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.requests = []
        self.stopped = threading.Event()

    def chat(self, messages, **_options):
        self.requests.append(messages)
        if self.mode == "wait":
            self.stopped.wait(10)
            raise llm.Aborted("Stopped.")
        if self.mode == "error":
            raise llm.LocalModelError("The local server is not answering.")
        lines = json.loads(messages[1]["content"])["lines"]
        if self.mode == "junk" and len(self.requests) == 1:
            return {"content": "Sure! Here are the translations."}
        # Like a careless model, it drops placeholders such as {name}.
        results = [
            {"id": line["id"], "target": "EN " + line["source"].replace("{name}", "")} for line in lines
        ]
        reply = json.dumps({"results": results}, ensure_ascii=False)
        return {"content": "<think>Checking the glossary.</think>```json\n" + reply + "\n```"}

    def abort(self):
        self.stopped.set()

    def status(self):
        return {
            "running": True,
            "models": ["stub"],
            "model": "stub",
            "loaded": True,
            "states": {"stub": "loaded"},
        }

    def load_model(self, _model):
        return True


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.wb = Workbench(self.root / "t.db", "human:tester")
        self.project = self.wb.create_project("Demo", direction="ja>en")["id"]
        glossary = self.wb.default_glossary(self.project)["id"]
        self.wb.add_concept(
            glossary,
            [
                {"lang": "ja", "text": "勇者"},
                {"lang": "en", "text": "hero"},
                {"lang": "en", "text": "brave", "usage": "forbidden"},
            ],
        )
        self.wb.tm_add(self.project, "勇者は剣を抜いた。", "The hero drew his sword.")
        lines = "key,ja,en\na,勇者は盾を抜いた。,\nb,{name}が来た。,\nc,船が出る。,\nd,おはよう。,\n"
        self.doc = self.wb.import_bytes(self.project, lines.encode("utf-8"), "lines.csv")["document"]["id"]
        self.rows = {r["key"]: r for r in self.wb.rows(self.project)}
        self.ai = self.wb.acting_as("ai:stub")

    def tearDown(self):
        self.wb.close()

    def test_a_line_brief_carries_terms_memory_and_placeholders(self):
        brief = DR.line_brief(self.wb.bundle(self.rows["a"]["id"]))
        self.assertEqual(brief["source"], "勇者は盾を抜いた。")
        self.assertEqual(brief["glossary"], [{"source": "勇者", "target": "hero", "not": ["brave"]}])
        self.assertEqual(brief["memory"][0]["target"], "The hero drew his sword.")
        self.assertEqual(brief["after"], ["{name}が来た。"])
        self.assertEqual(DR.line_brief(self.wb.bundle(self.rows["b"]["id"]))["keep"], ["{name}"])
        system = DR.system_message("ja>en", "game", "Use British spelling.")
        self.assertIn("video games", system)
        self.assertIn("British spelling", system)

    def test_replies_are_cleaned(self):
        reply = '<think>{"results": []}</think>Here: ```json\n{"results": [{"id": "7", "target": " Hi "}, {"id": 8}]}\n```'
        self.assertEqual(DR.reply_items(reply), {7: ("Hi", None)})
        self.assertEqual(DR.reply_items("no json here"), {})
        self.assertEqual(DR.reply_items('{"results": [{"id": "x", "target": "a"}]}'), {})

    def test_drafts_become_proposals_and_waiting_lines_are_skipped(self):
        approved = self.rows["d"]
        self.wb.approve(approved["id"], base_revision=approved["revision"], target="Good morning.")
        lines, waiting = DR.todo(self.wb, self.project, document_id=self.doc)
        self.assertEqual(sorted(lines), sorted(self.rows[k]["id"] for k in "abc"))
        model = StubModel("junk")
        result = DR.draft(self.ai, model, self.project, lines, kit="game")
        # The first answer was unusable and was asked again; {name} was dropped, so b is turned down.
        self.assertEqual(len(model.requests), 2)
        self.assertEqual((result["proposed"], result["refused"], result["unusable"]), (2, 1, 0))
        self.assertIn("{name}", result["reasons"][0])
        pending = self.wb.list_proposals(self.project)
        self.assertEqual({p["author"] for p in pending}, {"ai:stub"})
        self.assertEqual(self.wb.translation(self.rows["a"]["id"]), None)
        with self.assertRaises(Exception):
            self.ai.accept(pending[0]["id"])
        # Lines with a draft waiting are not drafted again.
        lines, waiting = DR.todo(self.wb, self.project, document_id=self.doc)
        self.assertEqual((lines, waiting), ([self.rows["b"]["id"]], 2))
        self.assertIn("drafted 2 lines", DR.summary(result))

    def test_batches_keep_to_scenes_and_carry_them(self):
        script = (
            "key,speaker,ja,en\n"
            "s1.001,ミナ,港に着いた。,\n"
            "s1.002,カイ,遅かったな。,\n"
            "s2.001,ミナ,勇者はどこ？,\n"
            "s2.002,カイ,船の上だ。,\n"
            "s2.003,ミナ,行こう。,\n"
        )
        doc = self.wb.import_bytes(self.project, script.encode("utf-8"), "script.csv")["document"]["id"]
        rows = {r["key"]: r for r in self.wb.rows(self.project, document_id=doc)}
        self.wb.approve(rows["s2.002"]["id"], base_revision=rows["s2.002"]["revision"], target="On the ship.")
        self.wb.create_profile(self.project, name="ミナ", register="casual", first_person="あたし")
        lines, _ = DR.todo(self.wb, self.project, document_id=doc)
        self.assertEqual(len(lines), 4)
        batches = DR.scene_batches(self.wb, lines)
        self.assertEqual([(label, len(ids)) for _doc, label, ids in batches], [("s1", 2), ("s2", 2)])
        model = StubModel()
        result = DR.draft(self.ai, model, self.project, lines, kit="game")
        self.assertEqual(result["proposed"], 4)
        # One request a scene, though one batch could hold every line.
        self.assertEqual(len(model.requests), 2)
        second = json.loads(model.requests[1][1]["content"])
        scene = second["scene"]
        self.assertEqual(
            [line["source"] for line in scene["lines"]], ["勇者はどこ？", "船の上だ。", "行こう。"]
        )
        self.assertEqual(scene["lines"][1], {"id": rows["s2.002"]["id"], "source": "船の上だ。", "speaker": "カイ",
                                             "translation": "On the ship."})  # fmt: skip
        self.assertEqual(scene["speakers"]["ミナ"]["register"], "casual")
        for brief in second["lines"]:
            self.assertNotIn("before", brief)
            self.assertNotIn("speaker_profile", brief)
        self.assertIn("A scene, when given", model.requests[1][0]["content"])

    def test_stopping_and_model_errors(self):
        lines, _ = DR.todo(self.wb, self.project, document_id=self.doc)
        stop = threading.Event()
        stop.set()
        self.assertTrue(DR.draft(self.ai, StubModel(), self.project, lines, cancelled=stop.is_set)["stopped"])
        with self.assertRaises(llm.LocalModelError):
            DR.draft(self.ai, StubModel("error"), self.project, lines)
        self.assertEqual(self.wb.count_pending(), {})


class AssistantToolTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        project = self.s.command("project.save", {"name": "Translation", "project_key": "TR"})
        wb = W.open_workbench(self.s.root, self.s.account)
        tproject = wb.create_project("Demo", direction="ja>en")["id"]
        wb.add_concept(
            wb.default_glossary(tproject)["id"],
            [{"lang": "ja", "text": "港町"}, {"lang": "en", "text": "port town"}],
        )
        lines = "key,ja,en\na,港町の朝。,\nb,船が出る。,\n"
        doc = wb.import_bytes(tproject, lines.encode("utf-8"), "lines.csv")["document"]["id"]
        wb.close()
        details = {"direction": "ja>en", "locforge_project_id": tproject, "locforge_document": doc}
        ticket = {
            "project_id": project["id"],
            "title": "Port",
            "ticket_type": "translation",
            "details": details,
        }
        self.job = self.s.command("ticket.capture", {"ticket": ticket})
        self.access = W.AssistantAccess(self.s.root, self.s.account, "qwen3")
        self.ctx = A.Context(self.s.snapshot(), translation=self.access)

    def tearDown(self):
        self.s.close()

    def test_the_translation_mode_reads_and_proposes_but_never_approves(self):
        key = self.ctx.key(self.ctx.ticket(self.job["id"]))
        found = A.run_tool(self.ctx, "translation_lines", {"job": key})
        self.assertEqual(found["count"], 2)
        line = found["lines"][0]
        detail = A.run_tool(self.ctx, "translation_line", {"line": line["id"]})
        self.assertEqual(detail["glossary"][0]["target"], "port town")
        lookup = A.run_tool(self.ctx, "translation_lookup", {"text": "港町", "job": key})
        self.assertEqual(lookup["terms"][0]["en"], ["port town"])
        made = A.run_tool(
            self.ctx, "propose_translation", {"line": line["id"], "translation": "Morning in the port town."}
        )
        self.assertEqual(made["waits_in"], "Translate > Proposals")
        term = A.run_tool(self.ctx, "propose_term", {"job": key, "japanese": "船", "english": "ship"})
        self.assertIn("proposal", term)
        wb = W.open_workbench(self.s.root, self.s.account)
        try:
            pending = wb.list_proposals()
            self.assertEqual({p["author"] for p in pending}, {"ai:qwen3"})
            self.assertIsNone(wb.translation(line["id"]))
        finally:
            wb.close()
        self.assertIn("translation_lines", A.MODES["translation"]["tools"])
        self.assertIn("error", A.run_tool(A.Context(self.s.snapshot()), "translation_lines", {"job": key}))

    def test_it_sees_the_scene_proposals_learning_profiles_and_phrases(self):
        key = self.ctx.key(self.ctx.ticket(self.job["id"]))
        wb = W.open_workbench(self.s.root, self.s.account)
        try:
            project = wb.list_projects()[0]["id"]
            wb.create_profile(project, name="Mina", first_person="I", register="casual")
        finally:
            wb.close()
        line = A.run_tool(self.ctx, "translation_lines", {"job": key})["lines"][0]
        scene = A.run_tool(self.ctx, "translation_scene", {"line": line["id"]})
        self.assertEqual([x["source"] for x in scene["lines"]], ["港町の朝。", "船が出る。"])
        A.run_tool(
            self.ctx, "propose_translation", {"line": line["id"], "translation": "Morning in the port town."}
        )
        waiting = A.run_tool(self.ctx, "translation_proposals", {"job": key})
        (draft,) = waiting["proposals"]
        self.assertEqual((draft["line"], draft["source"]), (line["id"], "港町の朝。"))
        self.assertEqual(draft["author"], "ai:qwen3")
        learning = A.run_tool(self.ctx, "translation_learning", {"job": key})
        self.assertIn("ai:qwen3", learning["progress"]["trust"])
        profiles = A.run_tool(self.ctx, "character_profiles", {"job": key})
        self.assertEqual(profiles["profiles"], 1)
        self.assertEqual(A.run_tool(self.ctx, "translation_phrases", {"job": key}), {"phrases": []})
        # A CSV has no layout to fit.
        self.assertIn("error", A.run_tool(self.ctx, "measure_layout", {"job": key}))
        for name in ("translation_scene", "translation_proposals", "measure_layout", "fit_layout"):
            self.assertIn(name, A.MODES["translation"]["tools"])
        # Accepting stays with the owner: there is no tool for it.
        self.assertFalse([n for n in A.TOOLS if "accept" in n or "approve" in n])


class Router:
    """LLMLauncher's router as ModelAside sees it: models with their states."""

    def __init__(self, states):
        self.states = dict(states)
        self.calls = []

    def status(self):
        return {"running": True, "states": dict(self.states)}

    def unload_model(self, model):
        self.calls.append(("unload", model))
        self.states[model] = "unloaded"

    def load_model(self, model):
        self.calls.append(("load", model))
        self.states[model] = "loaded"


def blank_page(path):
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 800), "white").save(path)
    return path


class ScanTests(unittest.TestCase):
    def setUp(self):
        from dayframe.translate.formats import ocr_engine, ocrfmt

        self.root = BASE / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.addCleanup(ocr_engine.configure, None)
        self.addCleanup(ocrfmt.set_second_reader, None)

    def test_next_ocr_is_looked_for_in_its_folder_and_checked_by_windows_ocr(self):
        from dayframe.translate.formats import ocr_engine, ocrfmt

        folder = self.root / "ocr"
        SC.setup(str(folder), True)
        self.assertEqual(ocr_engine.home(), folder)
        self.assertFalse(SC.ready())
        self.assertIn("not ready in %s" % folder, SC.describe())
        self.assertIn(str(folder), SC.missing_message())
        if sys.platform == "win32":
            self.assertEqual(ocrfmt.second_reader_name(), "Windows OCR")
            self.assertTrue(SC.describe().endswith("Windows OCR checks each page."))
        SC.setup("", False)
        self.assertEqual(str(ocr_engine.home()), SC.DEFAULT_FOLDER)
        self.assertFalse(ocrfmt.crosscheck_available())

    def test_pictures_and_scans_need_ocr(self):
        self.assertTrue(SC.needs_ocr(blank_page(self.root / "page.png")))
        csv = self.root / "lines.csv"
        csv.write_text("key,ja\na,港町\n", encoding="utf-8")
        self.assertFalse(SC.needs_ocr(csv))
        self.assertFalse(SC.needs_ocr(self.root / "missing.png"))
        self.assertIn(".png", TR.SUPPORTED)
        self.assertEqual(TR.guess_type("第1話_絵コンテ.pdf"), "storyboard")
        self.assertEqual(TR.kit("storyboard"), "game")

    def test_the_local_ai_is_set_aside_while_next_ocr_reads(self):
        router = Router({"chat@fast": "loaded", "chat@long": "unloaded"})
        with SC.ModelAside(router):
            self.assertEqual(router.states["chat@fast"], "unloaded")
        self.assertEqual(router.calls, [("unload", "chat@fast"), ("load", "chat@fast")])
        self.assertEqual(router.states["chat@long"], "unloaded")
        # The model comes back when the reading fails too.
        with self.assertRaises(RuntimeError), SC.ModelAside(router):
            raise RuntimeError("the page could not be read")
        self.assertEqual(router.states["chat@fast"], "loaded")
        # A single model llama-server cannot unload, and a server that is not running, are left alone.
        single = Router({"model.gguf": ""})
        with SC.ModelAside(single):
            pass
        self.assertEqual(single.calls, [])
        down = mock.Mock()
        down.status.side_effect = llm.LocalModelError("The local server is not answering.")
        with SC.ModelAside(down):
            pass
        down.unload_model.assert_not_called()


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.errors = []
        for where in (
            "translate",
            "translate_editor",
            "translate_review",
            "translate_library",
            "translate_drafts",
            "translate_fit",
        ):
            patcher = mock.patch(
                "dayframe.ui.window.%s.error" % where, lambda parent, exc: self.errors.append(str(exc))
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.source = self.root / "in" / "ev01_シナリオ.txt"
        self.source.parent.mkdir(parents=True)
        self.source.write_text(SCRIPT, encoding="utf-8")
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

    def settle(self, rounds=4):
        for _ in range(rounds):
            self.app.processEvents()

    def wait(self, condition, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                self.settle()
                return
            time.sleep(0.02)
        self.fail("timed out")

    def jobs(self):
        return TR.jobs(self.w.data["ticket"])

    def intake(self, paths=None, client="Acme", send=True, direction=None):
        """Read the source files and save them as jobs the way the dialog does."""
        from dayframe.ui.translate_dialog import JobIntakeDialog

        self.w.navigate("Translate")
        analyses = [W.analyse_file(p) for p in (paths or [self.source])]
        projects = self.w.workbench().list_projects()
        dialog = JobIntakeDialog(self.w, analyses, projects, True)
        dialog.client.setCurrentText(client)
        dialog.send.setChecked(send)
        for r in dialog.rows if direction else ():
            r["direction"].setCurrentIndex(r["direction"].findData(direction))
        values = dialog.values()
        dialog.deleteLater()
        count = len(self.jobs())
        self.w.create_jobs(values)
        self.wait(lambda: len(self.jobs()) == count + len(analyses))
        if send:
            self.wait(lambda: not self.w.translate_running)
        created = sorted(self.jobs(), key=lambda t: t["created_at"])[count:]
        return [self.w.find_ticket(t["id"]) for t in created], analyses, values

    def test_the_page_has_its_tabs_and_palette(self):
        from PySide6.QtWidgets import QTabBar

        self.assertIn("Translate", self.w.nav)
        self.w.navigate("Translate")
        tabs = next(t for t in self.w.findChildren(QTabBar) if t.objectName() == "translateTabs")
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], list(W_TABS))
        self.assertTrue(W.has_database(self.s.root, self.s.account["id"]))
        for name in W_TABS:
            self.w.set_translate_tab(name)
            self.settle()
            self.assertEqual(self.w.translate_tab, name)
        entries = [text for text, _glyph, _action in self.w.palette_entries()]
        self.assertIn("Go to Editor", entries)
        self.assertIn("New job…", entries)
        self.assertEqual(self.errors, [])

    def test_a_new_job_is_routed_saved_and_imported(self):
        (job,), (analysis,), values = self.intake()
        self.assertEqual((analysis["direction"], analysis["document_type"]), ("ja>en", "game_script"))
        self.assertEqual(analysis["segments"], 3)
        self.assertEqual(values["locforge_project"], "Acme")
        self.assertEqual(job["title"], "ev01_シナリオ")
        self.assertEqual(job["status"], "doing")
        details = job["details"]
        self.assertEqual(details["locforge_project"], "Acme")
        self.assertEqual(details["segments"], 3)
        self.assertTrue(job["checklist"][0]["done"])
        project = next(p for p in self.w.data["project"] if p["id"] == job["project_id"])
        self.assertEqual(project["name"], "Translation")
        files = [f for f in self.w.data["file"] if f["owner_id"] == job["id"]]
        self.assertEqual([(f["name"], f["role"]) for f in files], [("ev01_シナリオ.txt", "source")])
        self.assertEqual(len([b for b in self.w.data["block"] if b["ticket_id"] == job["id"]]), 1)
        wb = self.w.workbench()
        document = wb.get_document(details["locforge_document"])
        self.assertEqual(document["name"], "ev01_シナリオ.txt")
        self.assertEqual(document["project_id"], details["locforge_project_id"])
        self.assertGreater(wb.count_terms(project=details["locforge_project_id"]), 100)  # the starter kit
        # The next job for the client goes to the same projects without asking again.
        self.source.write_text(SCRIPT + "次の場面\n", encoding="utf-8")
        (second,), _, values = self.intake()
        self.assertEqual(values["project_id"], job["project_id"])
        self.assertEqual(second["details"]["locforge_project_id"], details["locforge_project_id"])
        self.assertNotEqual(second["details"]["locforge_document"], details["locforge_document"])
        self.assertEqual(len(wb.list_projects()), 1)
        self.assertEqual(self.errors, [])

    def test_jobs_imported_together_wait_their_turn(self):
        second = self.source.with_name("ui_menu.txt")
        second.write_text("はじめる\nつづきから\n", encoding="utf-8")
        self.w.navigate("Translate")
        analyses = [W.analyse_file(p) for p in (self.source, second)]
        from dayframe.ui.translate_dialog import JobIntakeDialog

        dialog = JobIntakeDialog(self.w, analyses, [], True)
        dialog.client.setCurrentText("Birch")
        values = dialog.values()
        dialog.deleteLater()
        self.w.create_jobs(values)
        self.wait(lambda: len(self.jobs()) == 2)
        self.assertEqual(len(self.w.translate_running), 2)
        self.wait(lambda: not self.w.translate_running)
        wb = self.w.workbench()
        self.assertEqual([p["name"] for p in wb.list_projects()], ["Birch"])
        self.assertEqual(sorted(d["name"] for d in wb.document_rows()), ["ev01_シナリオ.txt", "ui_menu.txt"])
        self.assertTrue(all(t["details"]["locforge_document"] for t in self.jobs()))
        self.assertEqual(self.errors, [])

    def test_the_editor_approves_and_moves_to_the_next_line(self):
        (job,), _, _ = self.intake()
        self.w.open_job_document(job["id"])
        self.settle()
        self.assertEqual(self.w.translate_tab, "Editor")
        first = self.w.translate_rows[0]["id"]
        self.assertEqual(self.w.__dict__["translate_segment"], first)
        self.w.line_editor.setPlainText("Port town Riera. The morning market is lively again today.")
        self.assertTrue(self.w.has_draft())
        self.w.approve_line(first, self.w.workbench().bundle(first)["base_revision"])
        self.settle()
        self.assertEqual(self.w.workbench().translation(first)["status"], "approved")
        self.assertNotEqual(self.w.__dict__["translate_segment"], first)
        self.assertEqual(self.w.find_ticket(job["id"])["details"]["approved"], 1)
        # Keeping a draft does not approve it.
        current = self.w.__dict__["translate_segment"]
        self.w.line_editor.setPlainText("Mina: Wake up! The ship is leaving!")
        self.w.keep_line(current, self.w.workbench().bundle(current)["base_revision"])
        self.assertEqual(self.w.workbench().translation(current)["status"], "draft")
        self.assertFalse(self.w.has_draft())
        self.assertEqual(self.errors, [])

    def test_proposals_wait_for_the_owner(self):
        (job,), _, _ = self.intake()
        wb = self.w.workbench()
        line = wb.rows(job["details"]["locforge_project_id"])[1]
        ai = wb.acting_as("ai:test-model")
        proposal = ai.submit_translation(
            line["id"], "Mina: Wake up! The ship is leaving!", base_revision=line["revision"]
        )
        with self.assertRaises(Exception):
            ai.accept(proposal["id"])
        self.w.set_translate_tab("Proposals")
        self.settle()
        self.assertEqual(self.w.translate_tab_counts()["Proposals"], 1)
        self.w.accept_proposal(proposal["id"])
        self.assertEqual(wb.translation(line["id"])["status"], "approved")
        self.assertEqual(wb.count_pending(), {})
        self.assertEqual(self.errors, [])

    def test_qa_export_progress_and_delivery(self):
        (job,), _, _ = self.intake()
        self.w.qa_job(job["id"])
        self.wait(lambda: not self.w.translate_running)
        job = self.w.find_ticket(job["id"])
        self.assertIn("qa_issues", job["details"])
        self.w.export_job(job["id"])
        self.wait(lambda: not self.w.translate_running)
        outputs = [f for f in self.w.data["file"] if f["owner_id"] == job["id"] and f["role"] == "output"]
        self.assertEqual(len(outputs), 1)
        self.assertTrue(self.s.read_file(outputs[0]["id"]))
        # Work in the editor shows up on the ticket when the page reads the progress again.
        wb = self.w.workbench()
        for line in wb.rows(job["details"]["locforge_project_id"]):
            wb.approve(line["id"], base_revision=line["revision"], target="Done " + line["key"])
        self.w.refresh_progress(force=True)
        self.wait(lambda: self.w.find_ticket(job["id"])["details"]["approved"] == 3)
        self.w.mark_delivered(job["id"])
        # Delivering runs the learning loop quietly in the background.
        self.assertIn("learn", self.w.translate_running)
        self.wait(lambda: not self.w.translate_running)
        with wb.db.read() as db:
            runs = db.execute("SELECT count(*) FROM events WHERE kind='learn.run'").fetchone()[0]
        self.assertEqual(runs, 1)
        job = self.w.find_ticket(job["id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["details"]["delivered"], D.day_key(self.w.data["settings"]["timezone"]))
        self.w.undo()
        self.assertEqual(self.w.find_ticket(job["id"])["status"], "doing")
        self.assertEqual(self.errors, [])

    def test_locforge_work_is_moved_in_once(self):
        from PySide6.QtWidgets import QPushButton

        source, document_id = made_up_locforge(self.root / "LocForge" / "workspace")
        before = source.read_bytes()
        self.s.settings({"locforgeWorkspace": str(source.parent)})
        project = self.s.command("project.save", {"name": "Translation", "project_key": "TR"})
        ticket = {
            "project_id": project["id"], "title": "Old job", "ticket_type": "translation", "status": "doing",
            "details": {"direction": "ja>en", "locforge_document": document_id, "locforge_workspace": str(source.parent)},
        }  # fmt: skip
        linked = self.s.command("ticket.capture", {"ticket": ticket})
        self.w.data = self.s.snapshot()
        self.w.navigate("Translate")
        move = next(b for b in self.w.findChildren(QPushButton) if b.text() == "Move LocForge's work in")
        move.click()
        self.wait(lambda: W.has_database(self.s.root, self.s.account["id"]) and not self.w.translate_running)
        details = self.w.find_ticket(linked["id"])["details"]
        self.assertEqual(details["locforge_project"], "Sample client")
        self.assertEqual(details["segments"], 2)
        self.assertNotIn("locforge_workspace", details)
        self.assertEqual(source.read_bytes(), before)
        self.assertTrue(list((self.s.root / "backups").glob("before-translate-move-*.db")))
        self.assertTrue(self.w.toast.text().startswith("Moved 1 document"))
        self.assertEqual(self.errors, [])

    def test_the_library_tabs_add_terms_memory_and_rules(self):
        (job,), _, _ = self.intake()
        wb = self.w.workbench()
        project = job["details"]["locforge_project_id"]
        self.w.set_translate_tab("Termbase")
        self.w.translate_term_search = "ミナ"
        self.w.refresh_page()
        wb.add_concept(
            wb.default_glossary(project)["id"],
            [{"lang": "ja", "text": "ミナ"}, {"lang": "en", "text": "Mina"}],
        )
        self.w.refresh_page()
        found = wb.search_terms("ミナ", project=project)
        self.assertIn("Mina", [f["text"] for c in found for f in c["forms"]])
        self.w.set_translate_tab("Memory")
        wb.tm_add(project, "港町", "port town")
        self.w.translate_memory_search = "港町"
        self.w.refresh_page()
        self.w.set_translate_tab("Rules")
        wb.create_rule(
            project,
            name="Greeting",
            direction="ja>en",
            source_regex="^いらっしゃい$",
            target_template="Welcome!",
        )
        self.w.refresh_page()
        for tab in ("Learn", "Stats"):
            self.w.set_translate_tab(tab)
            self.settle()
        self.assertEqual(self.errors, [])

    def test_drafting_with_the_local_ai_and_stopping(self):
        from PySide6.QtWidgets import QDialog, QPushButton

        from dayframe.ui.window import translate_drafts

        (job,), _, _ = self.intake()
        model = StubModel()
        with (
            mock.patch.object(translate_drafts.llm, "Client", lambda *_a, **_k: model),
            mock.patch.object(translate_drafts.DraftDialog, "exec", lambda _d: QDialog.Accepted),
        ):
            self.w.translate_job = job["id"]
            self.w.draft_job(job["id"])
            self.assertIsNotNone(self.w.draft_run)
            self.wait(lambda: self.w.draft_run is None)
        self.assertEqual(self.w.toast.text(), "The local AI drafted 3 lines. They wait for you in Proposals.")
        wb = self.w.workbench()
        self.assertEqual({p["author"] for p in wb.list_proposals()}, {"ai:stub"})
        # Drafts are proposals: the job's progress is unchanged until they are accepted.
        self.assertEqual(self.w.find_ticket(job["id"])["details"]["approved"], 0)
        # A slow answer is stopped from the page.
        wb.import_bytes(
            job["details"]["locforge_project_id"], "key,ja,en\nz,新しい行。,\n".encode(), "more.csv"
        )
        more = max(d["id"] for d in wb.document_rows())
        slow = StubModel("wait")
        doc = wb.get_document(more)
        with (
            mock.patch.object(translate_drafts.llm, "Client", lambda *_a, **_k: slow),
            mock.patch.object(translate_drafts.DraftDialog, "exec", lambda _d: QDialog.Accepted),
        ):
            self.w.open_document(more)
            self.w.draft_document({**doc, "project_id": doc["project_id"]})
            self.wait(lambda: slow.requests)
            stop = next(b for b in self.w.findChildren(QPushButton) if b.text() == "Stop drafting")
            stop.click()
            self.wait(lambda: self.w.draft_run is None)
        self.assertTrue(self.w.toast.text().startswith("Stopped."))
        self.assertEqual(self.errors, [])

    def test_the_pipeline_fills_drafts_and_stops_for_review(self):
        from PySide6.QtWidgets import QDialog

        from dayframe.ui.window import translate_fit

        (job,), _, _ = self.intake()
        model = StubModel()
        with (
            mock.patch.object(translate_fit.llm, "Client", lambda *_a, **_k: model),
            mock.patch.object(translate_fit.PipelineDialog, "exec", lambda _d: QDialog.Accepted),
        ):
            self.w.translate_job = job["id"]
            self.w.pipeline_selected_job()
            self.assertIsNotNone(self.w.fit_job)
            # A draft cannot start while the pipeline runs.
            self.assertFalse(self.w.draft_control(1, lambda: None).isEnabled())
            self.wait(lambda: self.w.fit_job is None)
        self.assertEqual(self.errors, [])
        self.assertIn("The local AI drafted 3 lines", self.w.toast.text())
        # A script is not fitted; the drafts wait in Proposals, which the page opens.
        self.assertEqual(self.w.translate_tab, "Proposals")
        wb = self.w.workbench()
        self.assertEqual({p["author"] for p in wb.list_proposals()}, {"ai:stub"})
        self.assertIsNone(wb.fit_run(self.w.job_target(self.w.find_ticket(job["id"]))[1]))

    def test_a_scan_is_read_by_next_ocr_with_the_local_ai_set_aside(self):
        from dayframe.translate.formats import ocr_engine, ocrfmt
        from dayframe.ui.window import translate as page

        self.addCleanup(ocr_engine.configure, None)
        self.addCleanup(ocrfmt.set_second_reader, None)
        scan = blank_page(self.root / "in" / "port_絵コンテ.png")
        router = Router({"chat@fast": "loaded"})
        reading = ocr_engine.Reading(
            "CUT: 1\nACTION: 港の全景\nDIALOGUE ミナ: 港町の朝が来た。\nCUT: 2\nDIALOGUE ?: 船がゆっくりと出ていく。",
            True,
            1.0,
        )
        prompts, said = [], []

        def read_image(_png, prompt, **_options):
            prompts.append(prompt)
            said.append(dict(self.w.translate_running))
            return reading

        with (
            mock.patch.object(ocr_engine, "ready", lambda: False),
            mock.patch.object(page.llm, "Client", lambda *_a, **_k: router),
        ):
            (job,), analyses, _ = self.intake([scan], direction="ja>en")
        self.assertEqual((analyses[0]["document_type"], analyses[0]["direction"]), ("storyboard", ""))
        self.assertIn("next-ocr is not in", self.errors[-1])
        self.assertFalse(self.w.job_target(self.w.find_ticket(job["id"])))
        self.errors.clear()
        # While next-ocr reads, drafts wait for the graphics card.
        self.w.scans_running.add("import:somewhere")
        self.w.start_draft(1, 1, [("todo", "Lines still to translate")], "game")
        self.assertIn("next-ocr is reading a scan", self.errors.pop())
        self.w.scans_running.clear()
        with (
            mock.patch.object(ocr_engine, "ready", lambda: True),
            mock.patch.object(ocr_engine, "require", lambda: None),
            mock.patch.object(ocr_engine, "read_image", read_image),
            mock.patch.object(
                SC, "windows_page", lambda _png: "港町の朝が来た。\n全く別の文章が書いてある。"
            ),
            mock.patch.object(page.llm, "Client", lambda *_a, **_k: router),
        ):
            self.w.import_job(job["id"])
            self.wait(lambda: not self.w.translate_running)
        self.assertEqual(self.errors, [])
        self.assertEqual(self.w.scans_running, set())
        self.assertEqual(router.calls, [("unload", "chat@fast"), ("load", "chat@fast")])
        self.assertTrue(prompts and all(p == ocrfmt.STORYBOARD_PROMPT for p in prompts))
        project, document = self.w.job_target(self.w.find_ticket(job["id"]))
        rows = self.w.workbench().rows(project, document_id=document)
        sources = [r["source"] for r in rows]
        self.assertIn("港町の朝が来た。", sources)
        self.assertIn("船がゆっくりと出ていく。", sources)
        self.assertTrue(any(r["speaker"] == "ミナ" for r in rows))
        self.assertEqual(said[0][job["id"]], "Reading with next-ocr: reading page 1 of 1 (storyboard)")
        if sys.platform == "win32":
            self.assertIn(
                "To check against the page", self.w.toast.text().replace("line(s) to check", "To check")
            )

    def test_the_learn_tab_shows_what_the_loop_found_and_learned(self):
        from PySide6.QtWidgets import QLabel, QPushButton, QTreeWidget

        (job,), _, _ = self.intake()
        wb = self.w.workbench()
        project = job["details"]["locforge_project_id"]
        ai = wb.acting_as("ai:stub")
        for line in wb.rows(project):
            proposal = ai.submit_translation(
                line["id"], "At the hotel " + line["key"], base_revision=line["revision"]
            )
            wb.accept(proposal["id"], edited="At the inn " + line["key"])
        self.w.set_translate_tab("Learn")
        self.settle()
        learn = next(b for b in self.w.findChildren(QPushButton) if b.text() == "Run the learning loop")
        learn.click()
        self.wait(lambda: not self.w.translate_running)
        self.assertIn("1 corrections", self.w.toast.text())
        self.w.refresh_page()
        self.settle()
        tables = {t.accessibleName(): t for t in self.w.findChildren(QTreeWidget)}
        trend = tables["Weekly trend"]
        last = trend.topLevelItem(trend.topLevelItemCount() - 1)
        self.assertEqual([last.text(i) for i in (1, 2, 3)], ["3", "3", "0%"])
        sources = tables["Corrections by source"]
        self.assertEqual(
            [sources.topLevelItem(0).text(i) for i in (0, 1, 2)], ["Local AI (stub)", "3", "100%"]
        )
        # The starter glossary already has "inn", so the loop proposes marking "hotel" as not to use.
        waiting = next(b for b in self.w.findChildren(QPushButton) if b.text() == "Term change: 1")
        waiting.click()
        self.settle()
        self.assertEqual((self.w.translate_tab, self.w.translate_proposal_kind), ("Proposals", "term_change"))
        pending = wb.list_proposals(project, kind="term_change")
        self.assertIn("You made this change in 3 lines.", [w.text() for w in self.w.findChildren(QLabel)])
        wb.accept(pending[0]["id"])
        self.w.set_translate_tab("Learn")
        self.settle()
        learned = {t.accessibleName(): t for t in self.w.findChildren(QTreeWidget)}["Learned so far"]
        self.assertEqual(learned.topLevelItem(0).text(1), "Mark “hotel” as not to use")
        self.assertEqual(self.errors, [])

    def test_saving_the_form_keeps_progress_read_meanwhile(self):
        (job,), _, _ = self.intake()
        self.w.translate_job = job["id"]
        self.w.refresh_page()
        form, due, estimate = self.w.job_editor
        form.editors["client"].setText("Acme Games")
        due.setText("2026-12-20")
        self.assertTrue(self.w.has_draft())
        self.s.command("ticket.save", {"id": job["id"], "details": {**job["details"], "approved": 2}})
        self.w.data = self.s.snapshot()
        self.assertTrue(self.w.save_job(job["id"]))
        saved = self.w.find_ticket(job["id"])
        self.assertEqual(saved["details"]["client"], "Acme Games")
        self.assertEqual(saved["details"]["approved"], 2)
        self.assertEqual(saved["due_date"], "2026-12-20")
        self.w.undo()
        self.assertEqual(self.w.find_ticket(job["id"])["details"]["client"], "Acme")


W_TABS = ("Jobs", "Editor", "Proposals", "Fit", "Termbase", "Memory", "Rules", "Learn", "Stats")


if __name__ == "__main__":
    unittest.main()
