"""The editor's preview of where a line lands (D-135): sketches, the painted view, Exact preview."""

import io
import os
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dayframe.data.store import Store
from dayframe.integrations import exact as EX
from dayframe.translate import preview as PV
from dayframe.translate.workbench import Workbench

BASE = Path("build/test-data")


def made_up_deck(long_box=False):
    from pptx import Presentation
    from pptx.util import Inches, Pt

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "港町の朝"
    slide.placeholders[1].text = "船が出る。\n市場は賑やかだ。"
    box = slide.shapes.add_textbox(Inches(6.2), Inches(5.6), Inches(2.6), Inches(0.5))
    box.text_frame.text = "ミナ「起きて！」"
    box.text_frame.paragraphs[0].runs[0].font.size = Pt(18)
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def made_up_guide():
    from docx import Document

    doc = Document()
    doc.add_heading("港町の案内", 1)
    doc.add_paragraph("朝の市場は今日も賑やかだ。")
    table = doc.add_table(1, 2)
    table.cell(0, 0).text = "項目"
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def made_up_sheet():
    import openpyxl

    book = openpyxl.Workbook()
    sheet = book.active
    sheet["A1"], sheet["B1"], sheet["A2"], sheet["B2"] = "キー", "原文", "msg_01", "港町の朝が来た。"
    sheet.column_dimensions["B"].width = 16
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


SUBTITLES = (
    "1\n00:00:01,000 --> 00:00:02,500\n港町の朝が来た。\n\n2\n00:00:04,000 --> 00:00:06,000\n船が出る。\n"
)


class BreakingTests(unittest.TestCase):
    def test_lines_break_like_a_game_or_subtitle_renderer(self):
        self.assertEqual(PV.wrap("あいうえおかきくけ、こ", 18), ["あいうえおかきく", "け、こ"])
        self.assertEqual(PV.wrap("あいうえおか「きくけこ", 14), ["あいうえおか", "「きくけこ"])
        self.assertEqual(
            PV.wrap("The ship slowly leaves the harbour.", 16), ["The ship slowly", "leaves the", "harbour."]
        )
        self.assertEqual(PV.wrap("Supercalifragilistic", 8), ["Supercal", "ifragili", "stic"])
        self.assertEqual(PV.wrap("一行目\n二行目", 20), ["一行目", "二行目"])
        self.assertEqual(PV.width("港a"), 3)


class SketchTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.wb = Workbench(self.root / "t.db", "human:tester")
        self.addCleanup(self.wb.close)
        self.project = self.wb.create_project("Demo", direction="ja>en")["id"]

    def line(self, data, name, key=None):
        doc = self.wb.import_bytes(self.project, data, name)["document"]["id"]
        rows = self.wb.rows(self.project, document_id=doc)
        row = next(r for r in rows if key is None or r["key"] == key)
        bundle = self.wb.bundle(row["id"], neighbours=2)
        version = self.wb.latest_version(doc)
        segment = {**bundle["segment"], "context_class": bundle["context"]["class"]}
        around = (
            [n["source"] for n in bundle["neighbours"] if n["offset"] < 0],
            [n["source"] for n in bundle["neighbours"] if n["offset"] > 0],
        )
        return version["content"], dict(version["profile"]), segment, around

    def test_a_slide_shows_its_shapes_with_the_line_in_its_own(self):
        content, profile, segment, _ = self.line(made_up_deck(), "deck.pptx", "S1.sh4.p1")
        others = {"S1.sh2.p1": "Morning in the port town"}
        found = PV.sketch(content, profile, segment, 'Mina: "Wake up!"', others=others)
        self.assertEqual((found["kind"], found["label"]), ("slide", "Slide 1 of 1"))
        current = [b for b in found["boxes"] if b["current"]]
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["lines"], ['Mina: "Wake up!"'])
        self.assertEqual((current[0]["size"], current[0]["fit"], current[0]["wrap"]), (18.0, "grow", False))
        title = next(b for b in found["boxes"] if b["role"] == "title")
        self.assertEqual(title["lines"], ["Morning in the port town"])
        body = next(b for b in found["boxes"] if b["role"] == "body")
        self.assertEqual((body["lines"], body["fit"]), (["船が出る。", "市場は賑やかだ。"], "shrink"))

    def test_a_word_paragraph_sits_in_its_column_with_the_lines_around(self):
        content, profile, segment, around = self.line(made_up_guide(), "guide.docx", "P2")
        found = PV.sketch(content, profile, segment, "The market is lively.", around=around)
        self.assertEqual(found["kind"], "page")
        self.assertTrue(found["label"].startswith("Page column, 15.2 cm"))
        self.assertEqual((found["before"], found["after"]), (["港町の案内"], ["項目"]))
        content, profile, segment, around = self.line(made_up_guide(), "guide2.docx", "T1R1C1P1")
        cell = PV.sketch(content, profile, segment, "Item", around=around)
        self.assertTrue(cell["label"].startswith("Table cell"))
        self.assertLess(cell["width_pt"], found["width_pt"])

    def test_an_excel_line_shows_its_row_and_column_widths(self):
        content, profile, segment, _ = self.line(made_up_sheet(), "lines.xlsx")
        found = PV.sketch(content, profile, segment, "Morning has come.")
        self.assertEqual(found["kind"], "cell")
        self.assertEqual(
            [c["text"] for c in found["columns"]], ["msg_01", "港町の朝が来た。", "Morning has come."]
        )
        self.assertEqual(found["columns"][-1]["width"], 16)
        self.assertIn("new column", found["notes"][0])

    def test_subtitles_count_lines_and_reading_speed(self):
        content, profile, segment, _ = self.line(SUBTITLES.encode("utf-8"), "ep1.srt", "cue1")
        fine = PV.sketch(content, profile, segment, "Morning in the port.")
        self.assertEqual(
            (fine["kind"], fine["over"], fine["lines"]), ("subtitle", False, ["Morning in the port."])
        )
        self.assertEqual(fine["label"], "Cue 1 · 0:01.0 → 0:02.5 (1.5 s)")
        fast = PV.sketch(
            content, profile, segment, "Morning has come to the old port town, and the market is awake."
        )
        self.assertTrue(fast["over"])
        self.assertIn("characters a second", " ".join(fast["notes"]))
        self.assertEqual(len(fast["lines"]), 2)
        many = PV.sketch(content, profile, segment, "One\nTwo\nThree")
        self.assertIn("3 lines", many["notes"][0])

    def test_a_game_text_box_breaks_lines_and_counts_the_limit(self):
        csv = "key,ja,max_length\nk1,港町の朝が来た。,24\n".encode("utf-8")
        content, profile, segment, _ = self.line(csv, "ui.csv")
        box = {"columns": 16, "lines": 2}
        fits = PV.sketch(content, profile, segment, "Morning has come", box=box)
        self.assertEqual((fits["kind"], fits["over"], fits["lines"]), ("box", False, ["Morning has come"]))
        long = PV.sketch(
            content, profile, segment, "Morning has finally come to the port town of Riera.", box=box
        )
        self.assertTrue(long["over"])
        self.assertEqual(long["notes"], ["4 lines; the box holds 2.", "51 of 24 chars."])
        limit_only = PV.sketch(content, profile, segment, "Morning")
        self.assertEqual((limit_only["kind"], limit_only["label"]), ("box", "Length limit · 7 of 24"))

    def test_other_files_and_unreadable_ones_get_the_plain_sketch(self):
        found = PV.sketch(None, {"format": "txt"}, {"locator": {}}, "Hello")
        self.assertEqual(found["kind"], "text")
        broken = PV.sketch(
            b"not a deck", {"format": "pptx"}, {"locator": {"slide": 1, "shape": 2, "para": 1}}, "Hi"
        )
        self.assertEqual(broken["kind"], "text")


class ViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def view(self, sketch):
        from dayframe.ui.views.sketch import SketchView

        view = SketchView()
        view.resize(480, 300)
        view.set_sketch(sketch)
        self.addCleanup(view.deleteLater)
        return view

    def test_text_running_off_a_slide_or_out_of_a_cell_is_marked(self):
        emu = 12700
        shape = {
            "x": 300 * emu, "y": 380 * emu, "w": 180 * emu, "h": 36 * emu, "role": "other", "current": True,
            "lines": ["Hi"], "size": 18.0, "fit": "grow", "wrap": False, "inset": PV.SLIDE_INSET,
        }  # fmt: skip
        slide = {
            "kind": "slide",
            "label": "",
            "notes": [],
            "over": False,
            "width": 720 * emu,
            "height": 540 * emu,
        }
        self.assertFalse(self.view({**slide, "boxes": [shape]}).over)
        long = {**shape, "lines": ["Wake up! The ship is leaving the harbour without us, Mina!"]}
        view = self.view({**slide, "boxes": [long]})
        self.assertTrue(view.over)
        self.assertEqual(view.notes, ["The text runs off the slide."])
        fixed = {**long, "fit": "none", "wrap": True}
        self.assertEqual(self.view({**slide, "boxes": [fixed]}).notes, ["The text runs out of its shape."])
        column = {"name": "B2", "width": 10, "text": "Hi", "current": True, "wrap": False, "size": 11.0}
        cell = {"kind": "cell", "label": "", "notes": [], "over": False, "height_pt": None}
        self.assertFalse(self.view({**cell, "columns": [column]}).over)
        wide = {**column, "text": "Morning has come to the port town"}
        self.assertTrue(self.view({**cell, "columns": [wide]}).over)
        self.assertFalse(self.view({**cell, "columns": [{**wide, "wrap": True}]}).over)

    def test_a_text_box_on_a_page_can_overflow(self):
        page = {
            "kind": "page", "label": "", "notes": [], "over": False, "width_pt": 120.0, "height_pt": 20.0,
            "size": 10.5, "role": "body", "text": "Short", "before": [], "after": [],
        }  # fmt: skip
        self.assertFalse(self.view(page).over)
        self.assertTrue(
            self.view({**page, "text": "A much longer sentence that needs several lines here."}).over
        )


class ExactTests(unittest.TestCase):
    def test_office_is_asked_for_the_right_page(self):
        scripts = []

        def run(script, app):
            scripts.append((script, app))
            folder = script.split("$source = '")[1].split("'")[0].rsplit("\\", 1)[0]
            Path(folder, "line.png").write_bytes(b"\x89PNG picture")

        with (
            mock.patch.object(EX, "available", lambda fmt: fmt in EX.FORMATS),
            mock.patch.object(EX, "_run", run),
        ):
            self.assertEqual(EX.picture(b"deck", "pptx", {"slide": 3}), b"\x89PNG picture")
            EX.picture(b"doc", "docx", {"p": 2}, "Price ^ 100 'quoted'\nsecond line")
            EX.picture(b"book", "xlsx", {"sheet": "Lines", "row": 4, "col": None, "source_col": 1})
        (deck, app), (doc, _), (book, _) = scripts
        self.assertEqual(app, "PowerPoint")
        self.assertIn("$slideNumber = 3\n", deck)
        self.assertIn("$needleFile = '", doc)
        self.assertIn("$sheetName = 'Lines'\n$row = 5\n$column = 3\n", book)
        self.assertFalse(EX.available("csv"))

    def test_word_reads_the_text_to_find_from_a_file(self):
        captured = {}

        def run(script, app):
            needle = script.split("$needleFile = '")[1].split("'")[0]
            captured["needle"] = Path(needle).read_text(encoding="utf-8")
            Path(needle).with_name("line.png").write_bytes(b"png")

        with mock.patch.object(EX, "available", lambda fmt: True), mock.patch.object(EX, "_run", run):
            EX.picture(b"doc", "docx", {"p": 1}, "\nPrice ^ 100 'quoted'\nsecond")
        self.assertEqual(captured["needle"], "Price ^^ 100 'quoted'")


class EditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.resize(1280, 800)
        self.w.show()
        self.settle()

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        QThreadPool.globalInstance().waitForDone()
        self.w.draft_reader = None
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self, rounds=6):
        for _ in range(rounds):
            self.app.processEvents()

    def wait(self, condition, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            time.sleep(0.02)
        self.fail("timed out")

    def test_the_line_panel_previews_the_slide_as_the_text_is_typed(self):
        self.w.navigate("Translate")
        wb = self.w.workbench()
        project = wb.create_project("Demo", direction="ja>en")["id"]
        doc = wb.import_bytes(project, made_up_deck(), "deck.pptx")["document"]["id"]
        line = next(r for r in wb.rows(project, document_id=doc) if r["key"] == "S1.sh4.p1")
        self.w.open_document(doc)
        self.settle()
        self.w.select_segment(line["id"])
        self.settle(10)
        state = self.w.__dict__["_preview"]
        self.assertEqual(state["title"].text(), "Slide 1 of 1")
        self.w.line_editor.setPlainText('Mina: "Up!"')
        self.wait(lambda: state["text"] == 'Mina: "Up!"')
        self.assertFalse(state["view"].over)
        self.w.line_editor.setPlainText('Mina: "Wake up! The ship is leaving the harbour without us!"')
        self.wait(lambda: state["view"].over)
        self.assertIn("runs off the slide", state["notes"].text())
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QImage

        picture = QImage(40, 30, QImage.Format_RGB32)
        picture.fill(0xFFFFFF)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QBuffer.WriteOnly)
        picture.save(buffer, "PNG")
        asked = []

        def draw(content, fmt, locator, needle):
            asked.append((fmt, locator, needle, b"Wake up!" in content or "zip"))
            return bytes(data)

        from dayframe.ui.window import translate_preview

        with (
            mock.patch.object(translate_preview.EX, "available", lambda fmt: True),
            mock.patch.object(translate_preview.EX, "picture", draw),
        ):
            state["button"].click()
            self.wait(lambda: not state.get("busy"))
        self.assertEqual(asked[0][0], "pptx")
        self.assertEqual(asked[0][2], 'Mina: "Wake up! The ship is leaving the harbour without us!"')
        self.assertFalse(state["picture"].pixmap().isNull())
        self.assertTrue(state["caption"].text().startswith("Drawn by PowerPoint"))
        self.w.line_editor.setPlainText('Mina: "Up!"')
        self.wait(lambda: state["text"] == 'Mina: "Up!"')
        self.assertTrue(state["caption"].text().startswith("Drawn before your last change"))
        self.w.draft_reader = None


if __name__ == "__main__":
    unittest.main()
