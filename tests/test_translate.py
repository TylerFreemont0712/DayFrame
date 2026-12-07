"""Translation jobs (D-096): routing rules, the LocForge client and the Translate page.

A stand-in script (tests/fake_locforge.py) plays LocForge's JSON command line with its state
in the test's own folder; no test runs the real LocForge or opens a real workspace.
"""

import json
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
from dayframe.integrations import locforge as LF

BASE = Path("build/test-data").absolute()
FAKE = str(Path(__file__).with_name("fake_locforge.py").resolve())
TOKYO = ZoneInfo("Asia/Tokyo")
NOW = int(datetime(2026, 12, 7, 14, 0, tzinfo=TOKYO).timestamp() * 1000)  # a Monday
SCRIPT = "港町リエラ。朝の市場は今日も賑やかだ。\nミナ「起きて！船が出ちゃうよ！」\n店主「いらっしゃい、新鮮な魚だよ」\n"


def fake_program(folder, name):
    return [sys.executable, FAKE, name]


def fake_workspace(root):
    """A LocForge folder and workspace for the stand-in script; returns (folder, workspace)."""
    folder = root / "locforge"
    workspace = folder / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "locforge.db").write_text("{}", encoding="utf-8")
    return folder, workspace


def fake_state(workspace):
    return json.loads((Path(workspace) / "locforge.db").read_text(encoding="utf-8"))


def change_fake(workspace, change):
    state = fake_state(workspace)
    change(state)
    (Path(workspace) / "locforge.db").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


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
        self.assertEqual(steps[0], {"text": "Send to LocForge and run Translate", "done": False})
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
        used = job(details={"locforge_document": 4, "locforge_workspace": "C:\\LF\\workspace"})
        self.assertEqual(TR.linked_documents([used], "c:\\lf\\workspace"), {4})
        self.assertEqual(TR.linked_documents([used], "c:\\lf\\workspace", used["id"]), set())

    def test_locforge_preferences_are_checked(self):
        PREFS.validate({"locforgeActor": "", "locforgeFolder": "C:\\Program1\\Translation"})
        PREFS.validate({"locforgeActor": "human:tyler.f"})
        for bad in ("tyler", "robot:x", "human:two words"):
            with self.assertRaises(ValueError):
                PREFS.validate({"locforgeActor": bad})
        self.assertEqual(LF.actor_for("Tyler F"), "human:Tyler_F")
        self.assertEqual(LF.actor_for(""), "human:owner")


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
        self.assertEqual(LF.sample_text(docx).split(), ["在宅勤務について", "R&D"])
        xlsx = self.root / "scene.xlsx"
        with zipfile.ZipFile(xlsx, "w") as archive:
            archive.writestr("xl/sharedStrings.xml", "<sst><si><t>ID</t></si><si><t>おはよう</t></si></sst>")
            archive.writestr(
                "xl/worksheets/sheet1.xml",
                '<worksheet><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c><c><v>42</v></c></row></worksheet>',
            )
        self.assertEqual(LF.sample_text(xlsx).split(), ["ID", "おはよう"])
        srt = self.root / "training.srt"
        srt.write_text(
            "1\n00:00:01,000 --> 00:00:03,000\nようこそ\n\n2\n00:00:04,000 --> 00:00:05,000\n次へ\n",
            encoding="utf-8",
        )
        self.assertEqual(LF.sample_text(srt).split(), ["ようこそ", "次へ"])
        page = self.root / "faq.html"
        page.write_text(
            "<html><style>p{}</style><body><p>よくある質問 &amp; 回答</p></body></html>", encoding="utf-8"
        )
        self.assertEqual(LF.sample_text(page).split(), ["よくある質問", "&", "回答"])
        sjis = self.root / "notice.txt"
        sjis.write_bytes("お知らせ".encode("cp932"))
        self.assertEqual(LF.sample_text(sjis), "お知らせ")
        self.assertEqual(LF.sample_text(self.root / "scan.pdf"), "")
        self.assertEqual(LF.sample_text(self.root / "missing.docx"), "")


class ClientTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(LF, "program", fake_program)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = BASE / uuid.uuid4().hex
        self.folder, self.workspace = fake_workspace(self.root)
        self.lf = LF.LocForge(self.folder, self.workspace, "human:tester")
        self.source = self.root / "scene.txt"
        self.source.write_text(SCRIPT, encoding="utf-8")

    def sha(self, path):
        import hashlib

        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def test_check_preview_and_errors(self):
        status = self.lf.check()
        self.assertEqual((status["version"], status["projects"]), ("9.9-test", []))
        preview = self.lf.preview(self.source)
        self.assertEqual(preview["count"], 3)
        self.assertEqual(preview["texts"][1], "ミナ「起きて！船が出ちゃうよ！」")
        with self.assertRaisesRegex(LF.LocForgeError, "LocForge: no document 99"):
            self.lf.stats(1, 99)
        with mock.patch.object(LF, "program", lambda folder, name: None):
            missing = LF.LocForge(self.root / "nowhere", "", "human:tester")
            with self.assertRaisesRegex(LF.LocForgeError, "Settings > Integrations > Translation"):
                missing.version()
        with self.assertRaises(ValueError):
            LF.LocForge(self.folder, self.workspace, "tester")
        empty = LF.LocForge(self.folder, self.root / "no-workspace", "human:tester")
        with self.assertRaisesRegex(LF.LocForgeError, "no LocForge workspace"):
            empty.check()

    def test_sending_creates_the_project_and_never_overwrites_another_jobs_document(self):
        sha = self.sha(self.source)
        first = LF.send_document(self.lf, self.source, "Acme", "ja>en", "game", sha, day="2026-12-07")
        self.assertTrue(first["created"] and first["imported"])
        self.assertEqual(first["project"]["name"], "Acme")
        self.assertEqual(first["name"], "scene.txt")
        self.assertEqual(first["progress"], {"segments": 3, "translated": 1, "approved": 0})
        state = fake_state(self.workspace)
        self.assertEqual(state["projects"][0]["kit"], "game")
        create = next(c for c in state["calls"] if c["args"][:2] == ["project", "create"])
        self.assertIn("human:tester", create["args"])
        # The same file for a job that has no document yet links the existing one.
        again = LF.send_document(self.lf, self.source, "Acme", "ja>en", "game", sha, day="2026-12-07")
        self.assertEqual((again["document"], again["imported"]), (first["document"], False))
        # Another job already uses it: import under a dated name instead.
        other = LF.send_document(
            self.lf, self.source, "Acme", "ja>en", "game", sha, linked={first["document"]}, day="2026-12-07"
        )
        self.assertNotEqual(other["document"], first["document"])
        self.assertEqual(other["name"], "scene (2026-12-07).txt")
        # Sending a job again re-imports into its own document and reports the changes.
        self.source.write_text(SCRIPT + "追加の行\n", encoding="utf-8")
        update = LF.send_document(
            self.lf,
            self.source,
            "ignored",
            "ja>en",
            "game",
            self.sha(self.source),
            current=first["document"],
            project_id=first["project"]["id"],
        )
        self.assertEqual(update["document"], first["document"])
        self.assertEqual(update["changes"], {"added": 0, "changed": 1, "removed": 0})
        with self.assertRaisesRegex(LF.LocForgeError, "no longer has this job's project"):
            LF.send_document(self.lf, self.source, "Acme", "ja>en", "game", "", project_id=999)
        progress = LF.progress_of(self.lf, ["Acme", "Missing"])
        self.assertEqual(set(progress), {first["document"], other["document"]})

    def test_qa_export_and_drafts(self):
        sent = LF.send_document(self.lf, self.source, "Acme", "ja>en", "game", self.sha(self.source))
        project, document = sent["project"]["id"], sent["document"]
        change_fake(self.workspace, lambda s: s["documents"][0].update(qa=["error", "warning", "warning"]))
        qa = self.lf.qa(project, document)
        self.assertEqual(qa["issues"], {"blocker": 0, "error": 1, "warning": 2})
        self.assertEqual(qa["total"], 3)
        out = self.root / "out"
        out.mkdir()
        written, skipped = self.lf.export(project, document, out, approved_only=True)
        self.assertEqual([p.name for p in written], ["scene.translated.txt"])
        self.assertEqual(len(skipped), 3)
        packet = self.lf.packet(project, document, limit=5)
        self.assertEqual((packet["id"], packet["segments"]), ("P1", 2))
        self.assertEqual(
            [r["id"] for r in self.lf.queue(project, document)], [document * 1000 + 1, document * 1000 + 2]
        )
        reply = {"packet_id": "P1", "results": [{"segment_id": document * 1000 + 1, "target": "Riera."}]}
        result = self.lf.import_reply(json.dumps(reply))
        self.assertEqual((result["accepted"], result["rejected"]), (1, 0))
        last = fake_state(self.workspace)["calls"][-1]
        self.assertIn("claude:dayframe-local", last["args"])
        self.assertIn('"target": "Riera."', last["stdin"])
        self.assertEqual(self.lf.pending_segments(project), {document * 1000 + 1})
        packet = self.lf.packet(project, document, segments=[document * 1000 + 2])
        self.assertEqual(packet["segments"], 1)
        call = fake_state(self.workspace)["calls"][-1]["args"]
        self.assertEqual(call[call.index("--segment") + 1], str(document * 1000 + 2))


def items_of(markdown):
    """The items of a packet from fake_locforge.py."""
    body = markdown[markdown.index("```json") + 7 :]
    return json.loads(body[: body.index("```")])["items"]


class StubModel:
    """Stands in for llm.Client: answers each packet from a script of reply makers."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []
        self.aborted = False
        self.released = threading.Event()

    def chat(self, messages, **options):
        from dayframe.integrations import llm

        self.requests.append(messages)
        if self.aborted:
            raise llm.Aborted("Stopped.")
        answer = self.answers.pop(0) if self.answers else "translate"
        if isinstance(answer, Exception):
            raise answer
        if answer == "wait":
            # A slow answer: it ends only when Stop aborts the request.
            self.released.wait(20)
            raise llm.Aborted("Stopped.")
        if answer == "translate":
            items = items_of(messages[1]["content"])
            results = [
                {
                    "segment_id": i["segment_id"],
                    "source_hash": i["source_hash"],
                    "target": "EN " + i["source"],
                }
                for i in items
            ]
            answer = "```json\n" + json.dumps({"packet_id": "made-up", "results": results}) + "\n```"
        return {"content": answer, "tool_calls": [], "reasoning": ""}

    def abort(self):
        self.aborted = True
        self.released.set()


class DraftTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(LF, "program", fake_program)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = BASE / uuid.uuid4().hex
        self.folder, self.workspace = fake_workspace(self.root)
        self.lf = LF.LocForge(self.folder, self.workspace, "human:tester")
        source = self.root / "long.txt"
        source.write_text("".join("行%d\n" % i for i in range(20)), encoding="utf-8")
        sent = LF.send_document(self.lf, source, "Acme", "ja>en", "game", "")
        self.project, self.document = sent["project"]["id"], sent["document"]
        self.first = self.document * 1000 + 10  # Translate filled lines 0–9

    def test_replies_are_cleaned_for_locforge(self):
        from dayframe.integrations import drafts as DR

        reply = 'Here it is:\n```json\n{"packet_id": "x", "results": [{"segment_id": 3, "target": "Hi"}, {"segment_id": 4, "target": " "}]}\n```'
        cleaned = json.loads(DR.reply_json(reply, "P7"))
        self.assertEqual(cleaned, {"packet_id": "P7", "results": [{"segment_id": 3, "target": "Hi"}]})
        for unusable in (
            "",
            "no json here",
            '{"results": "none"}',
            '{"results": [{"target": "no id"}]}',
            "{broken",
        ):
            self.assertIsNone(DR.reply_json(unusable, "P7"))
        self.assertIn("video games", DR.system_message("ja>en", "game"))
        self.assertIn("English into Japanese", DR.system_message("en>ja", "business"))

    def test_drafting_skips_waiting_lines_and_retries_an_unusable_answer(self):
        from dayframe.integrations import drafts as DR

        change_fake(self.workspace, lambda s: s.update(proposals=[self.first, self.first + 1]))
        model = StubModel("Sorry, I cannot.", "translate")
        seen = []
        result = DR.draft(
            self.lf, model, self.project, self.document, "ja>en", "game", progress=lambda *a: seen.append(a)
        )
        self.assertEqual(result["waiting"], 2)
        self.assertEqual((result["lines"], result["accepted"], result["unusable"]), (8, 8, 0))
        self.assertEqual(seen, [(8, 8)])
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(model.requests[1][-1]["content"], DR.RETRY)
        self.assertIn("video games", model.requests[0][0]["content"])
        imported = json.loads(fake_state(self.workspace)["calls"][-1]["stdin"])
        self.assertEqual(imported["packet_id"], "P1")
        self.assertEqual(
            [r["segment_id"] for r in imported["results"]], list(range(self.first + 2, self.first + 10))
        )
        self.assertIn("8 lines", DR.summary(result))
        # Everything left has a proposal waiting now.
        again = DR.draft(self.lf, StubModel(), self.project, self.document, "ja>en", "game")
        self.assertEqual((again["lines"], again["waiting"]), (0, 10))
        self.assertEqual(DR.summary(again), "Every line left already has a proposal waiting in LocForge.")

    def test_stopping_and_model_errors(self):
        from dayframe.integrations import drafts as DR
        from dayframe.integrations import llm

        change_fake(self.workspace, lambda s: s["documents"][0].update(segments=40))
        unusable = DR.draft(
            self.lf,
            StubModel("no", "still no", "translate", "translate"),
            self.project,
            self.document,
            "ja>en",
            "game",
            limit=16,
        )
        self.assertEqual((unusable["unusable"], unusable["accepted"]), (8, 8))
        model = StubModel()
        stopped = DR.draft(
            self.lf,
            model,
            self.project,
            self.document,
            "ja>en",
            "game",
            cancelled=lambda: len(model.requests) >= 1,
        )
        self.assertTrue(stopped["stopped"])
        self.assertEqual(stopped["accepted"], 0)
        self.assertTrue(DR.summary(stopped).startswith("Stopped."))
        with self.assertRaisesRegex(llm.LocalModelError, "not running"):
            DR.draft(
                self.lf,
                StubModel(llm.LocalModelError("The local model is not running.")),
                self.project,
                self.document,
                "ja>en",
                "game",
            )
        late = DR.draft(
            self.lf,
            StubModel("translate", llm.LocalModelError("The local model is not running.")),
            self.project,
            self.document,
            "ja>en",
            "game",
        )
        self.assertEqual(late["accepted"], 8)
        self.assertIn("not running", late["error"])
        aborted = StubModel()
        aborted.abort()
        self.assertTrue(DR.draft(self.lf, aborted, self.project, self.document, "ja>en", "game")["stopped"])


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        patcher = mock.patch.object(LF, "program", fake_program)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.errors = []
        errors = mock.patch(
            "dayframe.ui.window.translate.error", lambda parent, exc: self.errors.append(str(exc))
        )
        errors.start()
        self.addCleanup(errors.stop)
        self.root = BASE / uuid.uuid4().hex
        self.folder, self.workspace = fake_workspace(self.root)
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        # Never the real LocForge: point the window at the stand-in first.
        self.s.settings({"locforgeFolder": str(self.folder), "locforgeWorkspace": str(self.workspace)})
        self.source = self.root / "in" / "ev01_シナリオ.txt"
        self.source.parent.mkdir()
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

    def wait(self, condition, seconds=20):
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

    def intake(self, client="Acme", send=True):
        """Read the source file and save it as a job the way the dialog does."""
        from dayframe.ui.translate_dialog import JobIntakeDialog
        from dayframe.ui.window.translate import analyse_file

        self.w.navigate("Translate")
        self.wait(lambda: self.w.locforge_status is not None)
        analysis = analyse_file(self.source, self.w.locforge())
        dialog = JobIntakeDialog(self.w, [analysis], self.w.locforge_status["projects"], True)
        dialog.client.setCurrentText(client)
        dialog.send.setChecked(send)
        values = dialog.values()
        dialog.deleteLater()
        count = len(self.jobs())
        self.w.create_jobs(values)
        self.wait(lambda: len(self.jobs()) == count + 1)
        created = max(self.jobs(), key=lambda t: t["created_at"])
        if send:
            self.wait(lambda: not self.w.translate_running)
        return self.w.find_ticket(created["id"]), analysis, values

    def test_translate_page_checks_locforge(self):
        from PySide6.QtWidgets import QLabel

        self.assertIn("Translate", self.w.nav)
        self.w.navigate("Translate")
        self.wait(lambda: self.w.locforge_status is not None)
        self.assertTrue(self.w.locforge_status["ok"])
        state = next(w for w in self.w.findChildren(QLabel) if w.accessibleName() == "LocForge state")
        self.assertEqual(state.text(), "LocForge 9.9-test · 0 projects")

    def test_a_new_job_is_routed_saved_and_sent(self):
        job, analysis, values = self.intake()
        self.assertEqual((analysis["direction"], analysis["document_type"]), ("ja>en", "game_script"))
        self.assertEqual(analysis["segments"], 3)
        self.assertEqual(values["locforge_project"], "Acme")
        self.assertEqual(job["title"], "ev01_シナリオ")
        self.assertEqual(job["status"], "doing")
        self.assertEqual(job["estimate_min"], TR.MIN_ESTIMATE)
        details = job["details"]
        self.assertEqual(details["client"], "Acme")
        self.assertEqual(details["direction"], "ja>en")
        self.assertEqual(details["locforge_project"], "Acme")
        self.assertEqual(details["locforge_workspace"], str(self.workspace))
        self.assertEqual((details["segments"], details["translated"], details["approved"]), (3, 1, 0))
        self.assertTrue(job["checklist"][0]["done"])
        self.assertIn("placeholders", job["checklist"][2]["text"])
        project = next(p for p in self.w.data["project"] if p["id"] == job["project_id"])
        self.assertEqual(project["name"], "Translation")
        files = [f for f in self.w.data["file"] if f["owner_id"] == job["id"]]
        self.assertEqual([(f["name"], f["role"]) for f in files], [("ev01_シナリオ.txt", "source")])
        blocks = [b for b in self.w.data["block"] if b["ticket_id"] == job["id"]]
        self.assertEqual(len(blocks), 1)
        state = fake_state(self.workspace)
        self.assertEqual(state["projects"][0]["kit"], "game")
        self.assertEqual(state["documents"][0]["name"], "ev01_シナリオ.txt")
        # The next job for the client goes to the same projects without asking again.
        self.source.write_text(SCRIPT + "次の場面\n", encoding="utf-8")
        second, _, values = self.intake()
        self.assertEqual(values["project_id"], job["project_id"])
        self.assertEqual(second["details"]["locforge_project_id"], job["details"]["locforge_project_id"])
        self.assertNotEqual(second["details"]["locforge_document"], details["locforge_document"])
        self.assertEqual(len(fake_state(self.workspace)["projects"]), 1)
        self.assertEqual(self.errors, [])

    def test_jobs_sent_together_wait_their_turn(self):
        from dayframe.ui.translate_dialog import JobIntakeDialog
        from dayframe.ui.window.translate import analyse_file

        second = self.source.with_name("ui_menu.txt")
        second.write_text("はじめる\nつづきから\n", encoding="utf-8")
        self.w.navigate("Translate")
        self.wait(lambda: self.w.locforge_status is not None)
        analyses = [analyse_file(p, self.w.locforge()) for p in (self.source, second)]
        dialog = JobIntakeDialog(self.w, analyses, [], True)
        dialog.client.setCurrentText("Birch")
        values = dialog.values()
        dialog.deleteLater()
        self.w.create_jobs(values)
        self.wait(lambda: len(self.jobs()) == 2)
        self.assertEqual(
            sorted(self.w.translate_running.values()), ["Sending to LocForge…", "Waiting for LocForge…"]
        )
        self.wait(lambda: not self.w.translate_running)
        state = fake_state(self.workspace)
        self.assertEqual([p["name"] for p in state["projects"]], ["Birch"])
        self.assertEqual(sorted(d["name"] for d in state["documents"]), ["ev01_シナリオ.txt", "ui_menu.txt"])
        kinds = sorted(t["details"]["document_type"] for t in self.jobs())
        self.assertEqual(kinds, ["game_script", "game_ui"])
        self.assertTrue(all(t["details"]["locforge_document"] for t in self.jobs()))
        self.assertEqual(self.errors, [])

    def test_qa_export_progress_and_delivery(self):
        job, _, _ = self.intake()
        change_fake(self.workspace, lambda s: s["documents"][0].update(qa=[]))
        self.w.qa_job(job["id"])
        self.wait(lambda: not self.w.translate_running)
        job = self.w.find_ticket(job["id"])
        self.assertEqual(job["details"]["qa_issues"], 0)
        self.assertTrue(next(s for s in job["checklist"] if s["text"].startswith("Run QA"))["done"])
        self.w.export_job(job["id"])
        self.wait(lambda: not self.w.translate_running)
        outputs = [f for f in self.w.data["file"] if f["owner_id"] == job["id"] and f["role"] == "output"]
        self.assertEqual([f["name"] for f in outputs], ["ev01_シナリオ.translated.txt"])
        self.assertEqual(self.s.read_file(outputs[0]["id"]).decode("utf-8"), "translated ev01_シナリオ.txt")
        # Work done in LocForge's window shows up when the page reads the progress again.
        change_fake(self.workspace, lambda s: s["documents"][0].update(translated=3, approved=3))
        self.w.refresh_progress(force=True)
        self.wait(lambda: self.w.find_ticket(job["id"])["details"]["approved"] == 3)
        self.w.mark_delivered(job["id"])
        job = self.w.find_ticket(job["id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["details"]["delivered"], D.day_key(self.w.data["settings"]["timezone"]))
        self.assertTrue(all(s["done"] for s in job["checklist"]))
        self.w.undo()
        job = self.w.find_ticket(job["id"])
        self.assertEqual(job["status"], "doing")
        self.assertNotIn("delivered", job["details"])
        self.assertEqual(self.errors, [])

    def test_failures_are_reported_and_the_job_is_kept(self):
        job, _, _ = self.intake(send=False)
        self.assertEqual(job["status"], "ready")
        self.assertNotIn("locforge_document", job["details"])
        with mock.patch.dict("os.environ", {"FAKE_LOCFORGE_FAIL": "translate"}):
            self.w.send_job(job["id"])
            self.assertIn(job["id"], self.w.translate_running)
            self.wait(lambda: not self.w.translate_running)
        self.assertEqual(self.errors, ["LocForge: translate failed on purpose"])
        self.assertNotIn("locforge_document", self.w.find_ticket(job["id"])["details"])
        # The document LocForge did import is linked, not duplicated, on the next try.
        self.w.send_job(job["id"])
        self.wait(lambda: not self.w.translate_running)
        self.assertEqual(len(fake_state(self.workspace)["documents"]), 1)
        self.assertTrue(self.w.find_ticket(job["id"])["details"]["locforge_document"])

    def test_drafting_with_the_local_ai_and_stopping(self):
        from PySide6.QtWidgets import QPushButton

        job, _, _ = self.intake()
        model = StubModel()
        self.w.ai_client = lambda: model
        self.w.translate_job = job["id"]
        self.w.draft_job(job["id"])
        self.assertEqual(self.w.draft_run["job_id"], job["id"])
        self.wait(lambda: not self.w.translate_running)
        self.assertIsNone(self.w.draft_run)
        self.assertEqual(
            self.w.toast.text(), "Local AI drafted 2 lines. Review them in LocForge's proposals inbox."
        )
        document = job["details"]["locforge_document"]
        self.assertEqual(fake_state(self.workspace)["proposals"], [document * 1000 + 1, document * 1000 + 2])
        # Drafts are proposals: the job's progress is unchanged until they are accepted in LocForge.
        self.assertEqual(self.w.find_ticket(job["id"])["details"]["translated"], 1)
        # A slow answer is stopped from the page.
        change_fake(self.workspace, lambda s: s["documents"][0].update(segments=6))
        slow = StubModel("wait")
        self.w.ai_client = lambda: slow
        self.w.draft_job(job["id"])
        self.wait(lambda: slow.requests)
        self.w.refresh_page()
        stop = next(b for b in self.w.findChildren(QPushButton) if b.text() == "Stop drafting")
        self.assertTrue(stop.isEnabled())
        stop.click()
        self.wait(lambda: not self.w.translate_running)
        self.assertTrue(self.w.toast.text().startswith("Stopped."))
        self.assertIsNone(self.w.draft_run)
        self.assertEqual(self.errors, [])

    def test_saving_the_form_keeps_progress_read_meanwhile(self):
        job, _, _ = self.intake()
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


if __name__ == "__main__":
    unittest.main()
