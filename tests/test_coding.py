"""The assistant's coding mode (D-116): a folder the model reads freely, edits and commands
that wait for the owner, undo that refuses to overwrite later work, and the Coding space on
the Assistant page. Every folder is made under build/test-data."""

import shutil
import subprocess
import sys
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dayframe.data.store import Store
from dayframe.integrations import assistant as A
from dayframe.integrations import coding as CG

sys.path.insert(0, str(Path(__file__).parent))
from test_assistant import FakeModel, workspace  # noqa: E402

BASE = Path("build/test-data")
NOW = int(datetime(2026, 12, 7, 14, 0, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp() * 1000)
CALC = "def add(a, b):\n    return a - b\n\n\ndef twice(x):\n    return add(x, x)\n"


def sample_project():
    root = BASE / ("code-" + uuid.uuid4().hex[:10])
    (root / "pkg").mkdir(parents=True)
    (root / "node_modules" / "left").mkdir(parents=True)
    (root / "node_modules" / "left" / "index.js").write_text("add\n", encoding="utf-8")
    (root / "calc.py").write_text(CALC, encoding="utf-8")
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "notes.txt").write_bytes(b"first line\r\nsecond line\r\n")
    (root / "AGENTS.md").write_text("# Rules\n\nRun the tests before you finish.\n", encoding="utf-8")
    return root


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.root = sample_project()
        self.folder = CG.Folder(self.root)

    def test_paths_stay_inside_the_folder(self):
        self.assertEqual(self.folder.path("pkg\\__init__.py")[1], "pkg/__init__.py")
        self.assertEqual(self.folder.path(str(self.root.resolve() / "calc.py"))[1], "calc.py")
        for outside in ("../elsewhere.py", str(Path(self.root).resolve().parent / "x.py")):
            with self.assertRaisesRegex(CG.CodeError, "Only paths inside"):
                self.folder.path(outside, must_exist=False)
        with self.assertRaisesRegex(CG.CodeError, "Git's own folder"):
            self.folder.writable(".git/config")
        with self.assertRaisesRegex(CG.CodeError, "is a folder"):
            self.folder.writable("pkg")
        with self.assertRaisesRegex(CG.CodeError, "does not exist"):
            CG.Folder(self.root / "missing")

    def test_listing_reading_and_searching(self):
        listing = self.folder.listing()
        self.assertIn("pkg/", listing["entries"])
        self.assertTrue(any(e.startswith("calc.py (") for e in listing["entries"]))
        self.assertNotIn("node_modules/", listing["entries"])
        self.assertEqual(self.folder.listing("", "*.py")["matches"], ["calc.py", "pkg/__init__.py"])

        read = self.folder.read("calc.py", 2, 2)
        self.assertEqual(read["text"], "2|     return a - b")
        self.assertEqual((read["lines"], read["next_start"]), (6, 3))
        self.assertNotIn("next_start", self.folder.read("calc.py"))
        with self.assertRaisesRegex(CG.CodeError, "is a folder"):
            self.folder.read("pkg")

        found = self.folder.search("ADD")
        self.assertEqual(found["count"], 2)
        self.assertTrue(all(not m.startswith("node_modules") for m in found["matches"]))
        self.assertEqual(
            self.folder.search(r"def \w+\(x\)", regex=True)["matches"], ["calc.py:5: def twice(x):"]
        )
        self.assertEqual(self.folder.search("line", pattern="*.txt")["count"], 2)
        with self.assertRaisesRegex(CG.CodeError, "regular expression"):
            self.folder.search("(", regex=True)

    def test_edits_build_on_each_other_and_apply_with_undo(self):
        with self.assertRaisesRegex(CG.CodeError, "appears 2 times"):
            self.folder.edit("calc.py", "add(", "plus(")
        with self.assertRaisesRegex(CG.CodeError, "spaces or indentation"):
            self.folder.edit("calc.py", "return  a - b", "return a + b")
        first, diff = self.folder.edit("calc.py", "    return a - b", "    return a + b")
        self.assertIn("-    return a - b\n+    return a + b", diff)
        # The payload keeps the replacement, not the whole file.
        self.assertEqual((first["old"], first["new"]), ("    return a - b", "    return a + b"))
        self.assertNotIn("after", first)
        second, _ = self.folder.edit("calc.py", "add(", "plus(", every=True)
        self.assertIn("As your proposed changes", self.folder.read("calc.py")["note"])
        self.assertIn("def plus(a, b):\n    return a + b", self.folder.current("calc.py"))

        # The second edit was made on top of the first: it waits until the first is applied.
        with self.assertRaisesRegex(CG.CodeError, "changed after this was proposed"):
            CG.apply_change(second)
        undo_first = CG.apply_change(first)
        undo_second = CG.apply_change(second)
        self.assertEqual(
            (self.root / "calc.py").read_text(), CALC.replace("a - b", "a + b").replace("add(", "plus(")
        )
        # Undo goes back in order; the first cannot be undone over the second.
        with self.assertRaisesRegex(CG.CodeError, "changed again"):
            CG.restore(undo_first)
        CG.restore(undo_second)
        CG.restore(undo_first)
        self.assertEqual((self.root / "calc.py").read_text(), CALC)

    def test_line_endings_new_files_and_deletions(self):
        payload, _ = self.folder.edit("pkg/notes.txt", "second line", "second line, edited")
        CG.apply_change(payload)
        self.assertEqual(
            (self.root / "pkg" / "notes.txt").read_bytes(), b"first line\r\nsecond line, edited\r\n"
        )

        new, diff = self.folder.write("pkg/deep/new.py", "VALUE = 1\r\n")
        self.assertIn("/dev/null", diff)
        undo_new = CG.apply_change(new)
        self.assertEqual((self.root / "pkg" / "deep" / "new.py").read_bytes(), b"VALUE = 1\n")
        CG.restore(undo_new)
        self.assertFalse((self.root / "pkg" / "deep" / "new.py").exists())

        gone, _ = CG.Folder(self.root).delete("calc.py")
        undo_gone = CG.apply_change(gone)
        self.assertFalse((self.root / "calc.py").exists())
        CG.restore(undo_gone)
        self.assertEqual((self.root / "calc.py").read_text(), CALC)
        with self.assertRaisesRegex(CG.CodeError, "already has that content"):
            CG.Folder(self.root).write("calc.py", CALC)

    def test_commands_run_in_the_folder(self):
        done = CG.run({"folder": str(self.root), "command": "echo hello", "timeout": 60})
        self.assertEqual((done["exit"], done["timed_out"]), (0, False))
        self.assertIn("hello", done["output"])
        self.assertEqual(CG.run({"folder": str(self.root), "command": "exit 3"})["exit"], 3)
        self.assertEqual(CG.output_text("テスト".encode()), "テスト")

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_git_is_read_only(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

        git("init", "-q")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Start")
        (self.root / "calc.py").write_text(CALC.replace("a - b", "a + b"), encoding="utf-8")
        self.assertIn("calc.py", self.folder.git("status")["text"])
        self.assertIn("+    return a + b", self.folder.git("diff")["text"])
        self.assertIn("Start", self.folder.git("log")["text"])
        self.assertIn("return a - b", self.folder.git("show", rev="HEAD:calc.py")["text"])
        for rev in ("--output=x", "-p", "a b"):
            with self.assertRaisesRegex(CG.CodeError, "revision"):
                self.folder.git("diff", rev=rev)
        with self.assertRaisesRegex(CG.CodeError, "view is one of"):
            self.folder.git("push")


class AssistantCodingTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.root = sample_project()

    def tearDown(self):
        self.s.close()

    def test_coding_tools_need_a_folder_and_propose_every_change(self):
        ctx = A.Context(self.s.snapshot(), NOW)
        self.assertIn("no coding folder", A.run_tool(ctx, "read_code", {"path": "calc.py"})["error"])
        self.assertIn("list_files", A.mode_tools("code"))
        self.assertIn("web_search", A.mode_tools("code"))
        self.assertNotIn("run_shell", A.mode_tools("time"))

        ctx = A.Context(self.s.snapshot(), NOW, code=CG.Folder(self.root))
        listed = A.run_tool(ctx, "list_files", {"pattern": "*.py"})
        self.assertEqual(A.activity_line("list_files", {}, listed), "Listed . (2)")
        read = A.run_tool(ctx, "read_code", {"path": "calc.py", "start": 1, "end": 2})
        self.assertEqual(A.activity_line("read_code", {}, read), "Read calc.py lines 1–2")
        found = A.run_tool(ctx, "search_code", {"text": "twice"})
        self.assertEqual(
            A.activity_line("search_code", {"text": "twice"}, found),
            "Searched the code for “twice” (1 found)",
        )
        self.assertIn("Only paths inside", A.run_tool(ctx, "read_code", {"path": "../x.py"})["error"])

        edited = A.run_tool(ctx, "edit_file", {"path": "calc.py", "old_text": "a - b", "new_text": "a + b"})
        self.assertIn("+    return a + b", edited["diff"])
        A.run_tool(ctx, "write_file", {"path": "test_calc.py", "content": "import calc\n"})
        A.run_tool(ctx, "write_file", {"path": "calc.py", "content": "x = 1\n"})
        command = A.run_tool(ctx, "run_shell", {"command": "python -m unittest", "timeout": 9999})
        self.assertIn("waiting", command["status"])
        summaries = [p["summary"] for p in ctx.proposals]
        self.assertEqual(
            summaries,
            [
                "Edit calc.py (+1 −1)",
                "Create test_calc.py (+1 −0)",
                "Rewrite calc.py (+1 −6)",
                "Run in " + self.root.resolve().name + ": python -m unittest",
            ],
        )
        self.assertEqual([p["method"] for p in ctx.proposals], ["code.change"] * 3 + ["code.run"])
        self.assertEqual(ctx.proposals[-1]["payload"]["timeout"], CG.MAX_RUN_TIMEOUT)
        self.assertTrue(ctx.proposals[0]["diff"].startswith("--- a/calc.py"))
        # Nothing on disk changed: every change waits for the owner.
        self.assertEqual((self.root / "calc.py").read_text(), CALC)
        self.assertFalse((self.root / "test_calc.py").exists())

    def test_the_folder_and_command_output_reach_the_model(self):
        notes = A.code_notes(CG.Folder(self.root))
        self.assertIn("Coding folder: " + str(self.root.resolve()), notes)
        self.assertIn("Run the tests before you finish.", notes)
        ran = {
            "id": "p1",
            "method": "code.run",
            "status": "applied",
            "summary": "Run in sample: python -m unittest",
            "run": {"exit": 1, "output": "FAILED (failures=1)", "seconds": 0.4, "timed_out": False},
        }
        text = A.proposal_notes([ran])
        self.assertIn("exit code 1 after 0.4s", text)
        self.assertIn("FAILED (failures=1)", text)


class CodingWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.fake = FakeModel()
        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        workspace(self.s)
        self.s.settings({"aiUrl": self.fake.url, "aiLauncher": str(self.root / "no-launcher")})
        self.project = sample_project()
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.probe_after_answer = False
        self.w.show()
        self.settle()

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        self.fake.close()
        QThreadPool.globalInstance().waitForDone()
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

    def test_coding_space_edits_runs_and_undoes(self):
        from PySide6.QtWidgets import QLabel, QTabBar

        self.w.navigate("Assistant")
        self.settle()
        bar = self.w.findChild(QTabBar, "assistantSpaces")
        self.assertEqual(bar.tabText(bar.currentIndex()), "Assistant")
        self.w.switch_space(True)
        self.settle()
        self.assertEqual(A.mode_of(self.w.current_chat()), "code")
        # Without a folder nothing is sent.
        self.w.send_assistant("Fix add()")
        self.assertEqual(self.w.current_chat()["items"], [])
        self.w.set_code_folder(str(self.project))
        self.wait(lambda: self.w.findChild(QLabel, "codingFolder") is not None)
        self.assertIn(str(self.project.resolve()), self.w.findChild(QLabel, "codingFolder").text())

        self.fake.script = [
            {"tool_calls": [("read_code", {"path": "calc.py"})]},
            {
                "tool_calls": [
                    ("edit_file", {"path": "calc.py", "old_text": "a - b", "new_text": "a + b"}),
                    ("run_shell", {"command": "echo checked"}),
                ]
            },
            {"content": "Fixed the sign; apply the edit and the check."},
        ]
        self.w.send_assistant("Fix add()")
        self.wait(lambda: self.w.assistant_job is None)
        sent = self.fake.requests[0]
        self.assertIn("Coding folder:", sent["messages"][0]["content"])
        self.assertIn("edit_file", [t["function"]["name"] for t in sent["tools"]])
        chat = self.w.current_chat()
        edit, command = chat["proposals"]
        self.assertEqual((edit["method"], command["method"]), ("code.change", "code.run"))

        # Apply all writes the edit; the command waits for its own Apply.
        self.w.apply_all_proposals()
        self.settle()
        self.assertEqual(edit["status"], "applied")
        self.assertEqual(command["status"], "pending")
        self.assertIn("a + b", (self.project / "calc.py").read_text())
        self.w.apply_proposal(command["id"])
        self.wait(lambda: self.w.current_chat()["proposals"][-1]["status"] != "running")
        ran = self.w.current_chat()["proposals"][-1]
        self.assertEqual(ran["status"], "applied")
        self.assertEqual(ran["run"]["exit"], 0)
        self.assertIn("checked", ran["run"]["output"])
        self.assertIn("checked", A.proposal_notes(A.shown_proposals(self.w.current_chat())))

        self.w.undo_proposal(edit["id"])
        self.settle()
        self.assertEqual((self.project / "calc.py").read_text(), CALC)
        self.assertEqual(self.w.current_chat()["proposals"][0]["status"], "undone")

        # The everyday space is one click away, and the coding conversation is kept.
        self.w.switch_space(False)
        self.settle()
        self.assertEqual(A.mode_of(self.w.current_chat()), "general")
        self.assertEqual([c["mode"] for c in self.s.chats()], ["code"])
        self.w.switch_space(True)
        self.settle()
        self.assertEqual(self.w.current_chat()["code_folder"], str(self.project.resolve()))


if __name__ == "__main__":
    unittest.main()
