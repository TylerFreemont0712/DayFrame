"""The editor's Chips, Align and Box modes, the Scene view and character profiles (D-138).

All lines, names and files are made up; every database lives under build/test-data.
"""

import shutil

import unittest
import uuid
from pathlib import Path
from unittest import mock

from dayframe.data.store import Store
from dayframe.translate.preview import box_issues, box_lines, break_token, move_break, remove_breaks

BASE = Path("build/test-data").absolute()
SCRIPT = [
    ("ch1.s1.001", "ミナ", "おはよう、ゴロウ。", "Morning, Goro."),
    ("ch1.s1.002", "ゴロウ", "俺はもう港に行くぜ。", "I'm off to the harbor."),
    ("ch1.s1.003", "ミナ", "ミナは剣を買った。", "Mina bought a sword."),
    ("ch1.s1.004", "ゴロウ", "剣が折れた。", "The sword broke."),
    ("ch1.s1.005", "ミナ", "ミナは炎の剣を{0}本拾った。", ""),
    ("ch1.s2.001", "", "港に朝日が昇る。", ""),
]


class BoxTextTests(unittest.TestCase):
    def test_lines_breaks_and_issues(self):
        text = "The harbor wakes before the sun."
        spans = box_lines(text, 16)
        self.assertEqual([text[a:b] for a, b, _h in spans], ["The harbor wakes", "before the sun."])
        self.assertEqual([h for _a, _b, h in spans], [False, False])
        moved = move_break(text, spans, 0, text.index("wakes"))
        self.assertEqual(moved, "The harbor\nwakes before the sun.")
        spans = box_lines(moved, 16)
        self.assertEqual([moved[a:b] for a, b, _h in spans], ["The harbor", "wakes before the", "sun."])
        self.assertEqual([h for _a, _b, h in spans], [True, False, False])
        self.assertEqual(
            move_break(moved, spans, 0, moved.index("before")), "The harbor wakes\nbefore the sun."
        )
        self.assertEqual(remove_breaks(moved), text)
        self.assertEqual(remove_breaks("港町の\n朝"), "港町の朝")
        japanese = "港町の朝は早い。「おはよう」と声がする。"
        spans = box_lines(japanese, 16)
        self.assertEqual(
            [japanese[a:b] for a, b, _h in spans], ["港町の朝は早い。", "「おはよう」と声", "がする。"]
        )
        self.assertEqual([i["kind"] for i in box_issues(japanese, spans, 16, 2)], ["lines"])
        forced = "港町の朝は早い\n。"
        self.assertEqual([i["kind"] for i in box_issues(forced, box_lines(forced, 16), 16, 0)], ["kinsoku"])
        self.assertEqual(
            [i["kind"] for i in box_issues("abcdefghij", box_lines("abcdefghij", 0), 6, 0)], ["over"]
        )
        self.assertEqual(
            (break_token("a\\nb"), break_token("x<BR>y"), break_token("plain")), ("\\n", "<br>", "\n")
        )
        written = "First line\\nSecond line"
        self.assertEqual(
            [written[a:b] for a, b, _h in box_lines(written, 40, "\\n")], ["First line", "Second line"]
        )


class BriefTests(unittest.TestCase):
    def test_the_local_ai_reads_the_speakers_profile_and_saved_phrases(self):
        from dayframe.integrations.drafts import line_brief

        bundle = {
            "segment": {"id": 7, "source": "俺が行く。", "max_length": None},
            "context": {"speaker": "ゴロウ", "class": "dialogue"},
            "neighbours": [], "glossary": [], "tm": [], "placeholders": [],
            "phrases": [{"source": "行く", "target": "head out", "count": 3}],
            "profile": {
                "name": "ゴロウ", "first_person": "俺", "register": "rough", "pronouns": "he/him",
                "addresses": None, "voice": "Gruff.", "samples": ["Let's go.", "Leave it.", "Move.", "Now."],
            },
        }  # fmt: skip
        brief = line_brief(bundle)
        self.assertEqual(brief["phrases"], [{"source": "行く", "target": "head out"}])
        self.assertEqual(
            brief["speaker_profile"],
            {
                "first_person": "俺", "register": "rough", "pronouns": "he/him", "voice": "Gruff.",
                "sample_lines": ["Let's go.", "Leave it.", "Move."],
            },
        )  # fmt: skip
        del bundle["profile"], bundle["phrases"]
        self.assertNotIn("speaker_profile", line_brief(bundle))


class GuiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def settle(self, rounds=4):
        for _ in range(rounds):
            self.app.processEvents()


class ViewTests(GuiCase):
    def test_chips_move_replace_and_phrase_alternatives(self):
        from dayframe.ui.views.chips import ChipsView

        source = [
            {"text": "炎の剣", "start": 0, "end": 3, "kind": "word"},
            {"text": "を", "start": 3, "end": 4, "kind": "word"},
        ]
        target = [
            {"text": "Took", "start": 0, "end": 4, "kind": "word"},
            {"text": "the", "start": 5, "end": 8, "kind": "word"},
            {"text": "Fire", "start": 9, "end": 13, "kind": "word"},
            {"text": "Sword", "start": 14, "end": 19, "kind": "word"},
            {"text": ".", "start": 19, "end": 20, "kind": "punct"},
        ]
        view = ChipsView()
        view.resize(400, 100)
        seen = []
        view.changed.connect(seen.append)
        view.set_line(source, target, [[0, 3, 9, 19, "term"]], "en")
        self.assertEqual(view.linked_targets(3), [2, 3])
        view.move(1, 4)
        self.assertEqual(seen[-1], "Took Fire Sword the.")
        view.set_line(source, target, [[0, 3, 9, 19, "term"]], "en")
        view.alternatives = lambda _i: [
            {"text": "Flame Sword", "why": "glossary, preferred", "usage": "preferred", "count": 0},
            {"text": "Fire Sword", "why": "glossary, forbidden", "usage": "forbidden", "count": 0},
        ]
        menu = view.chip_menu(2)
        actions = [a for a in menu.actions() if a.text().startswith(("★", "✗"))]
        self.assertEqual([a.isEnabled() for a in actions], [True, False])
        actions[0].trigger()
        self.assertEqual(seen[-1], "Took the Flame Sword.")
        view.set_line(source, target, [], "en")
        view.replace(0, "Grabbed")
        self.assertEqual(seen[-1], "Grabbed the Fire Sword.")
        view.delete(1)
        self.assertEqual(seen[-1], "Grabbed Fire Sword.")

    def test_align_links_replace_overlaps_and_unlink(self):
        from dayframe.ui.views.align import AlignView

        source = [{"text": t, "start": i, "end": i + 1, "kind": "word"} for i, t in enumerate("剣を拾")]
        target = [
            {"text": "Picked", "start": 0, "end": 6, "kind": "word"},
            {"text": "up", "start": 7, "end": 9, "kind": "word"},
            {"text": "swords", "start": 10, "end": 16, "kind": "word"},
        ]
        view = AlignView()
        changed = []
        view.linksChanged.connect(lambda links: changed.append([list(k) for k in links]))
        view.set_line(source, target, [[0, 1, 10, 16, "dice"]])
        view.link((2, 2), (0, 1))
        self.assertEqual(changed[-1], [[0, 1, 10, 16, "dice"], [2, 3, 0, 9, "owner"]])
        view.link((0, 0), (1, 1))  # overlaps both earlier links on one side or the other
        self.assertEqual(changed[-1], [[0, 1, 7, 9, "owner"]])
        view.unlink("target", 1)
        self.assertEqual(changed[-1], [])
        self.assertGreater(view.width(), 100)

    def test_box_editor_marks_and_moves_breaks(self):
        from dayframe.ui.views.box_editor import BoxEditor

        editor = BoxEditor()
        changed = []
        editor.changed.connect(changed.append)
        editor.set_text("The harbor wakes before the sun.", 16, 1)
        self.assertEqual([i["kind"] for i in editor.issues], ["lines"])
        self.assertEqual(editor.marker_at(editor.marker_rect(0).center()), 0)
        editor.move_break(0, len("The harbor "))
        self.assertEqual(changed[-1], "The harbor\nwakes before the sun.")
        editor.set_text(changed[-1], 16, 3)
        self.assertEqual(editor.issues, [])
        editor.remove_break(0)
        self.assertEqual(changed[-1], "The harbor wakes before the sun.")


class PageTests(GuiCase):
    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.errors = []
        for where in ("translate", "translate_editor", "translate_modes", "translate_library"):
            patcher = mock.patch(
                "dayframe.ui.window.%s.error" % where, lambda parent, exc: self.errors.append(str(exc))
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = BASE / ("modes-" + uuid.uuid4().hex[:8])
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.resize(1280, 800)
        self.w.show()
        self.w.navigate("Translate")
        self.settle()
        self.wb = self.w.workbench()
        self.pid = self.wb.create_project("Harbor Tale", direction="ja>en")["id"]
        glossary = self.wb.default_glossary(self.pid)
        self.wb.add_concept(
            glossary["id"],
            [
                {"lang": "ja", "text": "炎の剣"},
                {"lang": "en", "text": "Flame Sword"},
                {"lang": "en", "text": "Fire Sword", "usage": "forbidden"},
            ],
        )
        data = "key,speaker,ja,en\n" + "".join("%s,%s,%s,\n" % row[:3] for row in SCRIPT)
        self.doc = self.wb.import_bytes(self.pid, data.encode("utf-8"), "script.csv")["document"]["id"]
        for key, _who, _ja, en in SCRIPT:
            if en:
                line = self.line(key)
                self.wb.approve(line["id"], base_revision=line["revision"], target=en)

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        QThreadPool.globalInstance().waitForDone()
        self.w.draft_reader = None
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def line(self, key):
        return next(r for r in self.wb.rows(self.pid) if r["key"] == key)

    def open_line(self, key, text=None):
        self.w.draft_reader = None
        self.w.open_document(self.doc)
        self.settle()
        self.w.select_segment(self.line(key)["id"])
        self.settle()
        if text is not None:
            self.w.line_editor.setPlainText(text)
            self.settle()

    def follow(self):
        """What the check timer does after typing: checks, preview and the open mode."""
        self.w.update_mode(self.w.line_editor.toPlainText())
        self.settle()

    def test_chips_align_and_box_write_into_the_one_editor(self):
        from PySide6.QtWidgets import QPushButton

        from dayframe.ui.views.align import AlignView
        from dayframe.ui.views.box_editor import BoxEditor
        from dayframe.ui.views.chips import ChipsView

        self.open_line("ch1.s1.005", "Mina picked up {0} Fire Swords.")
        modes = {
            b.accessibleName(): b
            for b in self.w.findChildren(QPushButton)
            if b.accessibleName().endswith(" mode")
        }
        self.assertEqual(set(modes), {"Text mode", "Chips mode", "Align mode", "Box mode"})
        modes["Chips mode"].click()
        self.settle()
        chips = self.w.findChildren(ChipsView)[0]
        self.assertEqual(chips.texts, ["Mina", "picked", "up", "{0}", "Fire", "Swords", "."])
        swords = chips.texts.index("Fire")
        self.assertEqual(chips.linked_targets(swords), [swords, swords + 1])  # Fire Swords: a form not to use
        choices = chips.alternatives(swords)
        self.assertEqual(choices[0]["text"], "Flame Sword")
        self.assertIn(("Fire Sword", "forbidden"), [(c["text"], c["usage"]) for c in choices])
        chips.replace_span(chips.linked_targets(swords), "Flame Swords")
        self.assertEqual(self.w.line_editor.toPlainText(), "Mina picked up {0} Flame Swords.")
        self.w.line_editor.undo()
        self.assertEqual(self.w.line_editor.toPlainText(), "Mina picked up {0} Fire Swords.")
        self.w.line_editor.redo()
        self.follow()
        # Align: link ミナ to Mina by hand and save; the phrase table learns it.
        self.w.set_translate_mode("align")
        self.settle()
        align = self.w.findChildren(AlignView)[0]
        how = {
            (self.line("ch1.s1.005")["source"][a:b], self.w.line_editor.toPlainText()[c:d]): h
            for a, b, c, d, h in align.links
        }
        self.assertEqual(how[("炎の剣", "Flame Swords")], "term")
        self.assertEqual(how[("{0}", "{0}")], "same")
        align.link((0, 0), (0, 0))
        save = next(b for b in self.w.findChildren(QPushButton) if b.text() == "Save alignment")
        save.click()
        self.settle()
        self.assertTrue(self.w.toast.text().startswith("Alignment saved"))
        table = {(p["source"], p["target"]) for p in self.wb.phrase_table(self.pid)}
        self.assertIn(("ミナ", "Mina"), table)
        self.assertIn(("炎の剣", "Flame Swords"), table)
        # Box: a narrow box breaks the line; moving the break writes it into the text.
        self.w.set_translate_mode("box")
        self.settle()
        box = self.w.findChildren(BoxEditor)[0]
        self.assertEqual(box.columns, 32)
        self.w.save_box_size(self.doc, 16, 2)
        self.w.update_mode(self.w.line_editor.toPlainText())
        self.assertEqual(self.w.box_size(self.doc), {"columns": 16, "lines": 2})
        box.set_text(self.w.line_editor.toPlainText(), 16, 2)
        self.assertEqual(len(box.spans), 3)
        self.assertEqual([i["kind"] for i in box.issues], ["lines"])
        box.move_break(0, len("Mina picked "))
        self.assertEqual(self.w.line_editor.toPlainText(), "Mina picked\nup {0} Flame Swords.")
        self.w.set_translate_mode("text")
        self.settle()
        self.assertFalse([b for b in self.w.findChildren(BoxEditor) if b.isVisible()])
        self.assertEqual(self.errors, [])

    def test_scene_view_and_character_profiles(self):
        from PySide6.QtWidgets import QComboBox, QDialog, QLabel, QLineEdit, QPlainTextEdit, QTreeWidget

        from dayframe.ui.views.script import ScriptView
        from dayframe.ui.window import translate_modes

        self.open_line("ch1.s1.002")
        self.w.set_translate_view("scene")
        self.settle()
        script = self.w.scene_script
        self.assertIsInstance(script, ScriptView)
        self.assertEqual(len(script.rows), 5)
        script.rows[2].choose(script.rows[2].line_id)
        self.settle()
        self.assertEqual(self.w.translate_segment, self.line("ch1.s1.003")["id"])
        self.w.select_segment(self.line("ch1.s2.001")["id"])
        self.settle()
        self.assertEqual(len(self.w.scene_script.rows), 1)

        def fill(dialog):
            for widget in dialog.findChildren(QLineEdit) + dialog.findChildren(QPlainTextEdit):
                name = widget.accessibleName()
                if name == "Voice":
                    widget.setPlainText("Gruff, short sentences.")
                elif name == "Sample lines":
                    widget.setPlainText("Let's go.\n\nLeave it to me.")
            for widget in dialog.findChildren(QComboBox):
                if widget.accessibleName() == "Calls themself":
                    widget.setCurrentText("俺")
            return QDialog.Accepted

        with mock.patch.object(translate_modes.FormDialog, "exec", fill):
            self.w.open_profile(self.pid, name="ゴロウ")
        profile = self.wb.profile_for(self.pid, "ゴロウ")
        self.assertEqual(
            (profile["first_person"], profile["voice"], profile["samples"]),
            ("俺", "Gruff, short sentences.", ["Let's go.", "Leave it to me."]),
        )
        self.w.translate_view = "lines"
        self.open_line("ch1.s1.004")
        notes = [w for w in self.w.findChildren(QLabel) if w.accessibleName() == "Speaker profile"]
        self.assertEqual(notes[0].text(), "ゴロウ · 俺. Gruff, short sentences.")
        self.w.translate_term_view = "characters"
        self.w.set_translate_tab("Termbase")
        self.settle()
        listing = next(t for t in self.w.findChildren(QTreeWidget) if t.accessibleName() == "Characters")
        names = {
            listing.topLevelItem(i).text(0): listing.topLevelItem(i).text(5)
            for i in range(listing.topLevelItemCount())
        }
        self.assertEqual(names, {"ミナ": "Not described yet", "ゴロウ": "Gruff, short sentences."})
        with mock.patch.object(translate_modes, "confirm", lambda *a, **k: True):
            item = next(
                listing.topLevelItem(i)
                for i in range(listing.topLevelItemCount())
                if listing.topLevelItem(i).text(0) == "ゴロウ"
            )
            self.w.delete_character(item)
        self.assertIsNone(self.wb.profile_for(self.pid, "ゴロウ"))
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
