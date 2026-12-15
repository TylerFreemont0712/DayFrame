"""Fitting translated text into its document (D-139), with Office stubbed and made-up files."""

import io
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from dayframe.integrations import exact, officefit
from dayframe.translate.fit import measure as M
from dayframe.translate.fit.model import Container, Limits, font_scale, overlaps


def frame(need, lines, autosize=0, size=20, margins=(7.2, 3.6, 7.2, 3.6), wrap=-1):
    return {"autosize": autosize, "wrap": wrap, "lines": lines, "margins": list(margins), "need": list(need),
            "size": size, "spacing": 1}  # fmt: skip


# What PowerPoint answered for a made-up slide, as officefit.run returns it.
SLIDE = {
    "size": [720, 540],
    "count": 1,
    "slides": [
        {
            "number": 1,
            "shapes": [
                {"id": 2, "kind": "empty", "rect": [36, 21.6, 648, 90]},
                {"id": 3, "kind": "text", "rect": [36, 144, 216, 57.6], "frame": frame((202.4, 120), 5)},
                {"id": 4, "kind": "text", "rect": [360, 144, 216, 57.6], "frame": frame((197.3, 72), 3, autosize=2)},
                {"id": 5, "kind": "text", "rect": [36, 288, 216, 36], "frame": frame((201, 64.8), 3, autosize=1, size=18)},
                {"id": 7, "kind": "other", "rect": [36, 340, 216, 100]},
                {"id": 6, "kind": "table", "rect": [360, 400, 216, 165.6], "cells": [frame((50, 129.6), 6, size=18)]},
                {"id": 8, "kind": "text", "rect": [400, 40, 200, 40], "frame": frame((100, 21.6), 1, size=18)},
            ],
        }
    ],
}  # fmt: skip


def seg(sid, **locator):
    return {"id": sid, "locator": locator}


class ModelTests(unittest.TestCase):
    def test_font_scale_and_overlaps(self):
        self.assertEqual(font_scale(50, 40), 1.0)
        self.assertAlmostEqual(font_scale(50, 72), (50 / 72) ** 0.5)
        self.assertAlmostEqual(font_scale(50, 100, wrapped=False), 0.5)
        self.assertTrue(overlaps((0, 0, 10, 10), (5, 5, 10, 10)))
        self.assertFalse(overlaps((0, 0, 10, 10), (9, 9, 10, 10)))  # touching corners do not count
        limits = Limits.from_dict({"font_floor": 0.9, "kinds": ["font", "wording", "nonsense"], "other": 1})
        self.assertEqual(limits.kinds, ("font", "wording"))
        self.assertEqual(limits.floor(20), 18)
        self.assertEqual(limits.floor(8.5), 8.0)
        self.assertEqual(Limits.from_dict(limits.to_dict()), limits)
        c = Container("S1.sh3", "pptx", "box", {"slide": 1}, [1], rect=(1, 2, 3, 4), room=(5, 6))
        self.assertEqual(Container.from_dict(json.loads(json.dumps(c.to_dict()))), c)


class PowerPointTests(unittest.TestCase):
    def setUp(self):
        self.segments = [
            seg(1, slide=1, shape=3, para=1), seg(2, slide=1, shape=3, para=2), seg(3, slide=1, shape=4, para=1),
            seg(4, slide=1, shape=5, para=1), seg(5, slide=1, shape=6, row=1, col=1, para=1),
            seg(6, slide=1, shape=8, para=1), seg(7, slide=1, notes=True, para=1),
        ]  # fmt: skip
        stored = {(1, 6): (360.0, 400.0, 216.0, 57.6)}
        self.found = {c.key: c for c in M.pptx_containers(SLIDE, self.segments, Limits(), stored)}

    def test_each_shape_with_lines_is_a_container(self):
        self.assertEqual(set(self.found), {"S1.sh3", "S1.sh4", "S1.sh5", "S1.sh6", "S1.sh8"})
        self.assertEqual(self.found["S1.sh3"].segments, [1, 2])

    def test_a_fixed_box_overflows(self):
        box = self.found["S1.sh3"]
        self.assertEqual((box.kind, box.problem, box.lines), ("box", "overflow", 5))
        self.assertAlmostEqual(box.room[1], 50.4)
        self.assertAlmostEqual(box.scale, (50.4 / 120) ** 0.5)
        self.assertIn("needs 120 pt and has 50.4 pt", box.note)

    def test_a_shrinking_box_below_the_floor(self):
        box = self.found["S1.sh4"]
        self.assertEqual((box.kind, box.problem), ("shrink", "shrink"))
        self.assertIn("shrink it to 84%", box.note)
        relaxed = M.pptx_containers(SLIDE, self.segments, Limits(font_floor=0.8))
        self.assertIsNone(next(c for c in relaxed if c.key == "S1.sh4").problem)

    def test_a_growing_box_stops_at_the_shape_below(self):
        box = self.found["S1.sh5"]
        self.assertEqual((box.kind, box.problem), ("grow", "covers"))
        self.assertIn("before the next shape", box.note)
        self.assertAlmostEqual(box.room[1], 340 - 4 - 288 - 7.2)

    def test_a_table_that_grows_off_the_slide(self):
        table = self.found["S1.sh6"]
        self.assertEqual((table.kind, table.problem, table.rect[3]), ("table", "off-slide", 57.6))
        self.assertEqual(table.need[1], 165.6)
        self.assertEqual(table.size, 18)

    def test_a_box_that_fits_has_no_problem(self):
        self.assertIsNone(self.found["S1.sh8"].problem)
        self.assertEqual(
            [c.key for c in M.problems(list(self.found.values()))], ["S1.sh3", "S1.sh4", "S1.sh5", "S1.sh6"]
        )

    def test_stored_rects_read_the_saved_geometry(self):
        from pptx import Presentation
        from pptx.util import Pt

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Pt(36), Pt(144), Pt(216), Pt(57.6))
        out = io.BytesIO()
        prs.save(out)
        self.assertEqual(M.stored_rects(out.getvalue())[(1, box.shape_id)], (36.0, 144.0, 216.0, 57.6))


class WordTests(unittest.TestCase):
    def document(self):
        import docx

        doc = docx.Document()
        doc.add_paragraph("港町の朝。")
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "剣"
        table.cell(0, 1).text = "炎の剣"
        out = io.BytesIO()
        doc.save(out)
        return out.getvalue()

    def test_marks_go_round_each_translated_paragraph(self):
        from dayframe.translate.formats import registry

        data = self.document()
        res = registry.extract_document(data, "page.docx", None, "ja")
        segments = [{"id": n, "locator": s.locator} for n, s in enumerate(res.segments, start=1)]
        marked, marks = M.mark_docx(data, res.profile, segments)
        self.assertEqual({m["container"] for m in marks.values()}, {"pages", "T1R1C1", "T1R1C2"})
        self.assertEqual(sorted(s for m in marks.values() for s in m["segments"]), [1, 2, 3])
        import zipfile

        xml = zipfile.ZipFile(io.BytesIO(marked)).read("word/document.xml").decode("utf-8")
        self.assertEqual(len(re.findall(r'<w:bookmarkStart w:id="9000\d+" w:name="dfK\d"/>', xml)), 3)
        self.assertEqual(xml.count("<w:bookmarkEnd"), 3)
        # The marked copy still reads as the same lines.
        again = registry.extract_document(marked, "page.docx", None, "ja")
        self.assertEqual([s.source for s in again.segments], [s.source for s in res.segments])
        # LocForge's first layout is only counted by pages.
        self.assertEqual(M.mark_docx(data, {"layout_version": 1}, segments), (data, {}))

    def test_text_boxes_fixed_rows_and_pages(self):
        marks = {
            "dfK1": {"key": "P1", "container": "pages", "segments": [1]},
            "dfK2": {"key": "TB1P1", "container": "TB1", "segments": [2]},
            "dfK3": {"key": "T1R1C2P1", "container": "T1R1C2", "segments": [3]},
            "dfK4": {"key": "T1R1C1P1", "container": "T1R1C1", "segments": [4]},
        }
        answer = {
            "pages": 3,
            "boxes": [{"name": "Box 1", "rect": [72, 200, 180, 40], "margins": [7.2, 3.6, 7.2, 3.6], "over": True,
                       "need": 61.7, "marks": ["dfK2"], "size": 10.5, "autosize": 0}],
            "marks": [
                {"name": "dfK1", "table": False, "lines": 1, "size": 10.5, "page": 1},
                {"name": "dfK2", "table": False, "lines": 3, "size": 10.5, "page": 1, "story": 5},
                {"name": "dfK3", "table": True, "rule": 2, "cell": [212.6, 18], "lines": 2, "size": 10.5, "spacing": 12},
                {"name": "dfK4", "table": True, "rule": 2, "cell": [100, 18], "lines": 1, "size": 10.5, "spacing": 12},
            ],
        }  # fmt: skip
        found = {c.key: c for c in M.docx_containers(answer, marks, Limits(), original_pages=2)}
        self.assertEqual(set(found), {"TB1", "T1R1C2", "T1R1C1"})  # pages only when they must be kept
        self.assertEqual((found["TB1"].problem, found["TB1"].segments), ("overflow", [2]))
        self.assertAlmostEqual(found["TB1"].need[1], 61.7 - 7.2)
        self.assertEqual(found["T1R1C2"].problem, "cut")
        self.assertIsNone(found["T1R1C1"].problem)
        kept = {c.key: c for c in M.docx_containers(answer, marks, Limits(keep_pages=True), original_pages=2)}
        self.assertEqual((kept["pages"].problem, kept["pages"].segments), ("pages", [1]))
        self.assertIn("3 pages; the original has 2", kept["pages"].note)


class ExcelTests(unittest.TestCase):
    def test_cells_by_the_writers_rule_and_their_problems(self):
        import openpyxl

        from dayframe.translate.formats import registry

        book = openpyxl.Workbook()
        book.active.title = "Lines"
        for row in (["key", "ja"], ["a", "炎の剣"], ["b", "港町の朝"], ["c", "船が出る"]):
            book.active.append(row)
        out = io.BytesIO()
        book.save(out)
        data = out.getvalue()
        res = registry.extract_document(data, "lines.xlsx", None, "ja")
        segments = [{"id": n, "locator": s.locator} for n, s in enumerate(res.segments, start=1)]
        cells = M.xlsx_cells(data, res.profile, segments)
        # No target column: the writer adds one after the last, column C.
        self.assertEqual(cells, {("Lines", 2, 3): [1], ("Lines", 3, 3): [2], ("Lines", 4, 3): [3]})
        answer = {"cells": [
            {"sheet": "Lines", "row": 2, "col": 3, "room": [84, 13.5], "wrap": False, "shrink": True, "one": 225.75,
             "wrapped": 40.5, "free": False, "size": 11, "chars": 13.38, "width": 84},
            {"sheet": "Lines", "row": 3, "col": 3, "room": [84, 13.5], "wrap": False, "shrink": False, "one": 207,
             "wrapped": 40.5, "free": True, "size": 11, "chars": 13.38, "width": 84},
            {"sheet": "Lines", "row": 4, "col": 3, "room": [84, 15], "wrap": True, "shrink": False, "one": 279.75,
             "wrapped": 54, "free": False, "size": 11, "chars": 13.38, "width": 84},
        ]}  # fmt: skip
        found = {c.key: c for c in M.xlsx_containers(answer, cells, Limits())}
        self.assertEqual(list(found), ["Lines!C2", "Lines!C3", "Lines!C4"])
        self.assertEqual(found["Lines!C2"].problem, "shrink")
        self.assertIn("shrink it to 37%", found["Lines!C2"].note)
        self.assertEqual(found["Lines!C3"].problem, "spills")
        self.assertEqual(found["Lines!C4"].problem, "cut")
        self.assertEqual([c.key for c in M.notices(list(found.values()))], ["Lines!C3"])
        strict = {c.key: c for c in M.xlsx_containers(answer, cells, Limits(spill_ok=False))}
        self.assertEqual(strict["Lines!C3"].problem, "cut")


class OfficeTests(unittest.TestCase):
    """officefit.run with PowerShell stubbed: the job it writes and the answer it reads back."""

    def fake(self, answers, seen):
        def run(script, app):
            values = dict(re.findall(r"^\$(\w+) = '(.*)'$", script, re.M))
            job = json.loads(Path(values["jobFile"]).read_text(encoding="utf-8"))
            seen.update(app=app, job=job, script=script)
            for entry in job:
                for picture in entry["pictures"]:
                    with open(picture["path"], "wb") as f:
                        f.write(b"PNG" + picture["path"][-5:].encode())
            with open(values["answerFile"], "w", encoding="utf-8") as f:
                f.write(json.dumps(answers if len(answers) > 1 else answers[0]))

        return run

    def test_powerpoint_job_and_answer(self):
        seen = {}
        with (
            mock.patch.object(officefit, "available", return_value=True),
            mock.patch.object(exact, "_run", self.fake([{"size": [720, 540], "slides": []}], seen)),
        ):
            answers = officefit.run("pptx", [{"data": b"deck", "slides": [2, 3], "pictures": [2]}])
        self.assertEqual(seen["app"], "PowerPoint")
        self.assertEqual(seen["job"][0]["slides"], [2, 3])
        self.assertEqual(seen["job"][0]["pictures"][0]["slide"], 2)
        self.assertIn("$mark = 'dfK'", seen["script"])
        self.assertEqual(answers[0]["size"], [720, 540])  # a one-item answer is read as a list
        self.assertTrue(answers[0]["pictures"][0].startswith(b"PNG"))

    def test_excel_job_names_its_cells(self):
        seen = {}
        with (
            mock.patch.object(officefit, "available", return_value=True),
            mock.patch.object(exact, "_run", self.fake([{"cells": []}, {"cells": []}], seen)),
        ):
            answers = officefit.run(
                "xlsx", [{"data": b"a", "cells": [("Lines", 2, 3)]}, {"data": b"b", "measure": False}]
            )
        self.assertEqual(seen["job"][0]["cells"], [{"sheet": "Lines", "row": 2, "col": 3}])
        self.assertEqual(len(answers), 2)

    def test_refused_without_office(self):
        with mock.patch.object(officefit, "available", return_value=False):
            with self.assertRaises(exact.ExactError):
                officefit.run("docx", [{"data": b"x"}])


WORD_BOX = (
    '<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
    ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    ' xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    ' xmlns:v="urn:schemas-microsoft-com:vml"><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
    '<wp:anchor><wp:extent cx="2286000" cy="508000"/><a:graphic><a:graphicData><wps:wsp><wps:spPr><a:xfrm>'
    '<a:off x="0" y="0"/><a:ext cx="2286000" cy="508000"/></a:xfrm></wps:spPr><wps:txbx><w:txbxContent><w:p>'
    "<w:r><w:t>炎の剣を拾った。</w:t></w:r></w:p></w:txbxContent></wps:txbx>"
    '<wps:bodyPr lIns="91440" tIns="45720" rIns="91440" bIns="45720"/></wps:wsp></a:graphicData></a:graphic>'
    '</wp:anchor></w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape style="width:180pt;height:40pt">'
    '<v:textbox inset="7.2pt,3.6pt,7.2pt,3.6pt"><w:txbxContent><w:p><w:r><w:t>炎の剣を拾った。</w:t></w:r></w:p>'
    "</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>"
)


def word_with_box_and_row():
    """A made-up Word document: a paragraph, a text box and a table row fixed at 18 pt."""
    import docx
    from docx.shared import Pt
    from lxml import etree

    doc = docx.Document()
    doc.add_paragraph("港町の朝。")
    holder = doc.add_paragraph()
    holder._p.append(etree.fromstring(WORD_BOX))
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].height = Pt(18)
    from docx.enum.table import WD_ROW_HEIGHT_RULE

    table.rows[0].height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
    table.cell(0, 0).text = "剣"
    table.cell(0, 1).text = "炎の剣"
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


class LayoutTests(unittest.TestCase):
    def test_slide_shapes_and_tables(self):
        from pptx import Presentation
        from pptx.util import Pt

        from dayframe.translate.fit.layout import Change, apply

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Pt(36), Pt(144), Pt(216), Pt(57.6))
        box.text_frame.text = "Mina picked up the Flame Sword."
        box.text_frame.paragraphs[0].runs[0].font.size = Pt(20)
        table = slide.shapes.add_table(1, 2, Pt(360), Pt(288), Pt(216), Pt(40))
        table.table.cell(0, 1).text = "A blade that burns."
        out = io.BytesIO()
        prs.save(out)
        where = {"slide": 1, "shape": box.shape_id}
        tw = {"slide": 1, "shape": table.shape_id}
        data = apply("pptx", out.getvalue(), [
            Change("S1", "pptx", "box", where, {"rect": [36, 130, 300, 110]}),
            Change("S1", "pptx", "spacing", where, {"margins": [3.6, 1.8, 3.6, 1.8], "line_spacing": 0.9}),
            Change("S1", "pptx", "font", where, {"scale": 0.85, "base": 18}),
            Change("S2", "pptx", "font", tw, {"scale": 0.8, "base": 18}),
            Change("S2", "pptx", "wording", tw, {"target": "ignored"}, segment_id=1),
        ])  # fmt: skip
        shapes = {s.shape_id: s for s in Presentation(io.BytesIO(data)).slides[0].shapes}
        done = shapes[box.shape_id]
        self.assertEqual((done.left.pt, done.top.pt, done.width.pt, done.height.pt), (36, 130, 300, 110))
        self.assertEqual(done.text_frame.margin_left.pt, 3.6)
        self.assertEqual(done.text_frame.margin_bottom.pt, 1.8)
        self.assertAlmostEqual(done.text_frame.paragraphs[0].line_spacing, 0.9)
        self.assertEqual(done.text_frame.paragraphs[0].runs[0].font.size.pt, 17)  # 20 x 0.85
        cell = shapes[table.shape_id].table.cell(0, 1)
        self.assertEqual(cell.text_frame.paragraphs[0].runs[0].font.size.pt, 14.5)  # inherited 18 x 0.8
        self.assertEqual(apply("pptx", b"untouched", []), b"untouched")

    def test_word_text_box_and_fixed_row(self):
        import zipfile

        from dayframe.translate.fit.layout import Change, apply
        from dayframe.translate.formats import registry

        data = word_with_box_and_row()
        keys = [s.key for s in registry.extract_document(data, "page.docx", None, "ja").segments]
        self.assertIn("TB1P1", keys)
        self.assertIn("T1R1C2P1", keys)
        out = apply("docx", data, [
            Change("TB1", "docx", "box", {"box": "TB1"}, {"height": 66}),
            Change("TB1", "docx", "spacing", {"box": "TB1"}, {"margins": [3.6, 1.8, 3.6, 1.8], "line_spacing": 0.9}),
            Change("TB1", "docx", "font", {"box": "TB1"}, {"scale": 0.85, "base": 10.5}),
            Change("T1R1C2", "docx", "box", {"cell": "T1R1C2"}, {"rule": "atLeast"}),
        ])  # fmt: skip
        xml = zipfile.ZipFile(io.BytesIO(out)).read("word/document.xml").decode("utf-8")
        self.assertIn('cy="838200"', xml)  # 66 pt, in the anchor's extent and the shape's
        self.assertEqual(xml.count('cy="838200"'), 2)
        self.assertIn('lIns="45720"', xml)
        self.assertIn("height:66pt", xml)
        self.assertIn('inset="3.6pt,1.8pt,3.6pt,1.8pt"', xml)
        self.assertIn('<w:spacing w:line="216" w:lineRule="auto"/>', xml)
        # Off the page's line grid, where the schema puts it: before the spacing.
        self.assertRegex(xml, r'<w:snapToGrid w:val="0"/><w:spacing w:line="216"')
        self.assertIn('<w:sz w:val="18"/>', xml)  # 10.5 x 0.85 = 8.9, kept as 9 pt
        self.assertIn('w:hRule="atLeast"', xml)
        # The text is still read as the same lines.
        again = [s.key for s in registry.extract_document(out, "page.docx", None, "ja").segments]
        self.assertEqual(again, keys)

    def test_excel_cells(self):
        import openpyxl

        from dayframe.translate.fit.layout import Change, apply

        book = openpyxl.Workbook()
        book.active.title = "Lines"
        book.active.append(["key", "ja", "en"])
        book.active.append(["a", "炎の剣", "Flame Sword of the Ancient Volcano King"])
        out = io.BytesIO()
        book.save(out)
        where = {"sheet": "Lines", "row": 2, "col": 3}
        data = apply("xlsx", out.getvalue(), [
            Change("Lines!C2", "xlsx", "box", where, {"width": 38, "height": 30, "wrap": True}),
            Change("Lines!C2", "xlsx", "font", where, {"scale": 0.9, "base": 11}),
        ])  # fmt: skip
        sheet = openpyxl.load_workbook(io.BytesIO(data))["Lines"]
        self.assertEqual(sheet.column_dimensions["C"].width, 38)
        self.assertEqual(sheet.row_dimensions[2].height, 30)
        self.assertTrue(sheet["C2"].alignment.wrap_text)
        self.assertFalse(sheet["C2"].alignment.shrink_to_fit)
        self.assertEqual(sheet["C2"].font.size, 10)  # 11 x 0.9 = 9.9, kept as 10


class FitWorkbenchCase(unittest.TestCase):
    """A workbench with a one-slide deck whose one line is approved."""

    def setUp(self):
        import shutil
        import uuid

        from pptx import Presentation
        from pptx.util import Pt

        from dayframe.translate.workbench import Workbench, ai_actor

        self.root = Path("build/test-data").absolute() / ("fit-" + uuid.uuid4().hex[:8])
        self.addCleanup(shutil.rmtree, self.root, True)
        self.wb = Workbench(self.root / "translation.db", "human:tester")
        self.addCleanup(self.wb.close)
        self.ai = self.wb.acting_as(ai_actor("local"))
        self.pid = self.wb.create_project("Harbor Tale", direction="ja>en")["id"]
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Pt(36), Pt(144), Pt(216), Pt(57.6))
        box.text_frame.text = "炎の剣を拾った。"
        self.shape = box.shape_id
        out = io.BytesIO()
        prs.save(out)
        self.doc = self.wb.import_bytes(self.pid, out.getvalue(), "deck.pptx")["document"]["id"]
        self.line = self.wb.rows(self.pid, document_id=self.doc)[0]
        self.wb.approve(
            self.line["id"], base_revision=self.line["revision"], target="Mina picked up the Flame Sword."
        )

    def changes(self):
        from dayframe.translate.fit.layout import Change

        where = {"slide": 1, "shape": self.shape}
        return [
            Change("S1.sh%d" % self.shape, "pptx", "box", where, {"rect": [36, 130, 300, 110]}, note="Taller box"),
            Change("S1.sh%d" % self.shape, "pptx", "font", where, {"scale": 0.9, "base": 18}, note="Font 18 → 16 pt"),
            Change("S1.sh%d" % self.shape, "pptx", "wording", where, {"target": "Mina took the Flame Sword."},
                   note="Shortened to fit", segment_id=self.line["id"]),
        ]  # fmt: skip

    def shape_rect(self, data):
        from pptx import Presentation

        shape = next(s for s in Presentation(io.BytesIO(data)).slides[0].shapes if s.shape_id == self.shape)
        return (shape.top.pt, shape.height.pt)


class WorkbenchFitTests(FitWorkbenchCase):
    def test_a_run_waits_for_the_owner(self):
        from dayframe.translate.errors import ValidationError

        self.assertEqual(self.wb.fit_format(self.doc), "pptx")
        run = self.ai.start_fit_run(self.doc)
        result = self.ai.add_fit_changes(run["id"], self.changes(), {"S1.sh%d" % self.shape: {"slide": 1}})
        self.assertEqual([c["kind"] for c in result["added"]], ["box", "font", "wording"])
        self.assertEqual(result["refused"], [])
        self.ai.finish_fit_run(run["id"], "done", {"left": []})
        self.assertEqual(self.wb.fit_run(self.doc)["status"], "done")
        with self.assertRaises(ValidationError):
            self.ai.accept_fit([c["id"] for c in result["added"]])
        # Pending changes show in the review copy, not in the export.
        review, fmt, _profile = self.wb.fit_bytes(self.doc, statuses=("accepted", "pending"))
        self.assertEqual((fmt, self.shape_rect(review)), ("pptx", (130, 110)))
        exported, _name = self.wb.export_bytes(self.doc)
        self.assertEqual(self.shape_rect(exported), (144, 57.6))
        box, font, wording = (c["id"] for c in result["added"])
        self.assertEqual(self.wb.accept_fit([box, wording]), [box, wording])
        self.assertEqual(
            self.wb.rows(self.pid, document_id=self.doc)[0]["target"], "Mina took the Flame Sword."
        )
        self.wb.undo_fit([font])
        exported, _name = self.wb.export_bytes(self.doc)
        self.assertEqual(self.shape_rect(exported), (130, 110))
        self.assertEqual([c["status"] for c in self.wb.fit_changes(self.doc, ("accepted", "undone"))],
                         ["accepted", "undone", "accepted"])  # fmt: skip
        with self.assertRaises(ValidationError):
            self.wb.undo_fit([wording])
        self.wb.undo_fit([box])  # an accepted layout change can leave the export again
        self.assertEqual(self.shape_rect(self.wb.export_bytes(self.doc)[0]), (144, 57.6))

    def test_a_new_run_supersedes_what_waits(self):
        first = self.ai.start_fit_run(self.doc)
        added = self.ai.add_fit_changes(first["id"], self.changes())["added"]
        self.ai.start_fit_run(self.doc)
        self.assertEqual(self.wb.fit_changes(self.doc), [])
        self.assertEqual(self.wb.get_proposal(added[2]["proposal_id"])["status"], "superseded")

    def test_wording_the_checks_refuse_is_left_out(self):
        from dayframe.translate.fit.layout import Change

        run = self.ai.start_fit_run(self.doc)
        bad = Change("S1", "pptx", "wording", {"slide": 1, "shape": self.shape}, {"target": " "},
                     segment_id=self.line["id"])  # fmt: skip
        result = self.ai.add_fit_changes(run["id"], [bad])
        self.assertEqual(result["added"], [])
        self.assertIn("empty", result["refused"][0][1])

    def test_limits_per_project_and_deletion(self):
        from dayframe.translate.errors import ValidationError

        self.assertEqual(self.wb.fit_limits(self.pid).font_floor, 0.85)
        self.wb.set_fit_limits(self.pid, {"font_floor": 0.9, "kinds": ["wording", "font"]})
        limits = self.wb.fit_limits(self.pid)
        self.assertEqual((limits.font_floor, limits.kinds), (0.9, ("font", "wording")))
        with self.assertRaises(ValidationError):
            self.wb.set_fit_limits(self.pid, {"font_floor": 0.2})
        run = self.ai.start_fit_run(self.doc)
        self.ai.add_fit_changes(run["id"], self.changes())
        gone = self.wb.delete_document(self.doc)
        self.assertEqual(gone["counts"]["fit changes"], 3)
        self.assertEqual(gone["counts"]["fit runs"], 1)


if __name__ == "__main__":
    unittest.main()


def box(
    key,
    kind="box",
    rect=(36, 144, 216, 57.6),
    need=(202, 120),
    room=None,
    size=20.0,
    problem="overflow",
    **extra,
):
    room = room or (rect[2] - 14.4, rect[3] - 7.2)
    place = {"slide": [720, 540], "others": [], "top": True}
    place.update(extra)
    return Container(key, "pptx", kind, {"slide": 1, "shape": 3}, [1], rect, room, need, size, 5,
                     (7.2, 3.6, 7.2, 3.6), 1.0, True, problem, "", 1.0, place)  # fmt: skip


class LadderTests(unittest.TestCase):
    def setUp(self):
        from dayframe.translate.fit import ladder

        self.ladder = ladder

    def test_steps_go_in_order_and_stop_once_it_fits(self):
        # Free space below: tighter spacing, then a taller box, and no font change.
        step = self.ladder.plan([box("S1.sh3")], Limits(), {})
        self.assertEqual([c.kind for c in step.changes], ["spacing", "box"])
        spacing, grown = step.changes
        self.assertEqual(spacing.values["margins"], [3.6, 1.8, 3.6, 1.8])
        self.assertEqual(spacing.values["line_spacing"], 0.9)
        x, y, w, h = grown.values["rect"]
        self.assertEqual((x, y, w), (36, 144, 216))
        self.assertGreater(h, 108)
        self.assertEqual(step.wording, [])

    def test_a_box_keeps_clear_of_its_neighbours_and_the_slide_edge(self):
        # Shapes right above, below and to the right: it grows and widens up to the gap, then the
        # font goes down.
        crowded = box("S1.sh3", others=[(36, 60, 216, 70), (36, 210, 216, 100), (300, 100, 200, 200)])
        step = self.ladder.plan([crowded], Limits(), {})
        kinds = [c.kind for c in step.changes]
        self.assertEqual(kinds, ["spacing", "box", "font"])
        x, y, w, h = step.changes[1].values["rect"]
        self.assertLessEqual(y + h, 210 - 4 + 0.01)
        self.assertLessEqual(x + w, 300 - 4 + 0.01)
        self.assertGreaterEqual(y, 130 + 4 - 0.01)
        font = step.changes[2].values
        self.assertGreaterEqual(font["scale"], 0.85 - 1e-9)
        self.assertEqual(font["base"], 20.0)
        # The next round has only wording left, and asks for the share of the text that fits.
        tried = {"S1.sh3": {"spacing", "box", "font"}}
        again = box("S1.sh3", rect=(x, y, w, h), need=(w - 7.2, h * 1.5), room=(w - 7.2, h - 3.6), size=17.0)
        step = self.ladder.plan([again], Limits(), tried)
        self.assertEqual(step.changes, [])
        (request,) = step.wording
        self.assertEqual(request["segments"], [1])
        self.assertAlmostEqual(request["share"], round((h - 3.6) / (h * 1.5) * 0.95, 3))

    def test_limits_and_earlier_runs_hold_the_floors(self):
        only_layout = Limits(kinds=("spacing", "box", "font"))
        boxed = box("S1.sh3", top=False)  # inside a group: not moved
        step = self.ladder.plan([boxed], only_layout, {})
        self.assertEqual([c.kind for c in step.changes], ["spacing", "font"])
        self.assertEqual(step.wording, [])
        # An earlier accepted change took it to 17 of 20 pt already: no lower than the floor of 20.
        prior = {"S1.sh3": {"scale": 0.85, "spacing": True}}
        step = self.ladder.plan([box("S1.sh3", top=False, size=17.0)], only_layout, {}, prior)
        self.assertEqual(step.changes, [])

    def test_word_and_excel_steps(self):
        row = Container("T1R1C2", "docx", "row", {"cell": "T1R1C2"}, [5], None, (200, 18), (200, 36), 10.5,
                        problem="cut", spacing=12)  # fmt: skip
        step = self.ladder.plan([row], Limits(), {})
        self.assertEqual([(c.kind, c.values) for c in step.changes], [("box", {"rule": "atLeast"})])
        textbox = Container("TB1", "docx", "textbox", {"box": "TB1"}, [2], (0, 0, 180, 40), (165.6, 32.8),
                            (165.6, 72.5), 10.5, margins=(7.2, 3.6, 7.2, 3.6), problem="overflow")  # fmt: skip
        step = self.ladder.plan([textbox], Limits(), {})
        grown = next(c for c in step.changes if c.kind == "box")
        self.assertEqual(grown.values["height"], 64.0)  # at most 1.6 times its height
        # A cut Excel cell widens when its line is not far too long, else it wraps.
        cell = Container("Items!C2", "xlsx", "cell", {"sheet": "Items", "row": 2, "col": 3}, [6], None, (180, 15),
                         (226, 15), 11, problem="cut", wrap=False,
                         extra={"one": 226, "wrapped": 30, "chars": 30, "width": 180})  # fmt: skip
        (wider,) = self.ladder.plan([cell], Limits(), {}).changes
        self.assertEqual(wider.values, {"width": 39.2})  # 46 pt more, at 6 pt a character
        cell.extra["one"] = 900
        (wrapped,) = self.ladder.plan([cell], Limits(), {}).changes
        self.assertEqual(wrapped.values, {"wrap": True, "height": 32})

    def test_merge_and_prior(self):
        from dayframe.translate.fit.layout import Change

        a = Change("S1.sh3", "pptx", "font", {}, {"scale": 0.9})
        b = Change("S1.sh3", "pptx", "font", {}, {"scale": 0.95})
        c = Change("S1.sh3", "pptx", "spacing", {}, {"line_spacing": 0.9})
        self.assertEqual(self.ladder.merge([a, c, b]), [b, c])
        prior = self.ladder.prior_of([a, b, c])
        self.assertAlmostEqual(prior["S1.sh3"]["scale"], 0.855)
        self.assertTrue(prior["S1.sh3"]["spacing"])


class RoomTests(unittest.TestCase):
    def test_slide_shapes(self):
        from pptx import Presentation
        from pptx.enum.text import MSO_AUTO_SIZE
        from pptx.util import Pt

        from dayframe.translate.fit.room import Rooms

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        fixed = slide.shapes.add_textbox(Pt(36), Pt(144), Pt(216), Pt(57.6))
        fixed.text_frame.auto_size = MSO_AUTO_SIZE.NONE
        fixed.text_frame.text = "炎の剣を拾った。"
        fixed.text_frame.paragraphs[0].runs[0].font.size = Pt(20)
        fixed.text_frame.add_paragraph().text = "笑った。"
        grows = slide.shapes.add_textbox(Pt(36), Pt(300), Pt(400), Pt(30))
        grows.text_frame.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
        grows.text_frame.text = "港町の朝。"
        out = io.BytesIO()
        prs.save(out)
        rooms = Rooms(out.getvalue(), {"format": "pptx"}, "en")
        here = {"locator": {"slide": 1, "shape": fixed.shape_id, "para": 1}}
        # 216 pt less 0.1 inch each side, at 20 pt and half an em a letter; 57.6 pt less the
        # insets, at 24 pt a line.
        self.assertEqual(rooms.get(here), {"characters_per_line": 20, "lines": 2, "shared_with": 1})
        room = rooms.get({"locator": {"slide": 1, "shape": grows.shape_id, "para": 1}})
        self.assertNotIn("lines", room)
        self.assertIn("grows", room["note"])
        self.assertEqual(Rooms(out.getvalue(), {"format": "pptx"}, "ja").get(here)["characters_per_line"], 10)
        self.assertIsNone(rooms.get({"locator": {"slide": 1, "shape": fixed.shape_id, "notes": True}}))
        self.assertIsNone(rooms.get({"locator": {"slide": 1, "shape": 99}}))

    def test_word_text_box_and_excel_cell(self):
        import openpyxl
        from openpyxl.styles import Alignment

        from dayframe.translate.fit.room import Rooms
        from dayframe.translate.formats import registry

        data = word_with_box_and_row()
        found = registry.extract_document(data, "page.docx", None, "ja")
        segments = {s.key: s for s in found.segments}
        rooms = Rooms(data, found.profile, "en")
        box = rooms.get({"locator": segments["TB1P1"].locator})
        self.assertEqual(box["note"], "a text box")
        self.assertGreaterEqual(box["lines"], 1)
        self.assertIsNone(rooms.get({"locator": segments["T1R1C2P1"].locator}))  # a cell grows
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Items"
        sheet.append(["ID", "Japanese", "English"])
        sheet.append(["a1", "炎の剣", None])
        sheet.column_dimensions["C"].width = 30
        sheet["C2"].alignment = Alignment(wrap_text=True)
        sheet.row_dimensions[2].height = 45
        out = io.BytesIO()
        book.save(out)
        found = registry.extract_document(out.getvalue(), "sheet.xlsx", None, "ja")
        rooms = Rooms(out.getvalue(), found.profile, "en")
        self.assertEqual(
            rooms.get({"locator": found.segments[0].locator}), {"characters_per_line": 30, "lines": 3}
        )


class FakePowerPoint:
    """Measures a deck the way PowerPoint would, roughly: half an em per character, lines 1.2
    times the font size. Enough for the run's loop; pictures are a few bytes."""

    def __init__(self):
        self.calls = []

    def run(self, fmt, files):
        import math

        from pptx import Presentation

        self.calls.append([dict(f, data=len(f["data"])) for f in files])
        answers = []
        for job in files:
            prs = Presentation(io.BytesIO(job["data"]))
            answer = {
                "size": [prs.slide_width.pt, prs.slide_height.pt],
                "count": len(prs.slides),
                "slides": [],
            }
            answer["pictures"] = [b"PNG-%d" % n for n in job.get("pictures") or ()]
            for number, slide in enumerate(prs.slides, start=1):
                shapes = []
                for shape in slide.shapes:
                    rect = [shape.left.pt, shape.top.pt, shape.width.pt, shape.height.pt]
                    if not shape.has_text_frame or not shape.text_frame.text:
                        shapes.append({"id": shape.shape_id, "kind": "other", "rect": rect})
                        continue
                    tf = shape.text_frame
                    margins = [tf.margin_left.pt, tf.margin_top.pt, tf.margin_right.pt, tf.margin_bottom.pt]
                    para = tf.paragraphs[0]
                    size = para.runs[0].font.size.pt if para.runs and para.runs[0].font.size else 18.0
                    spacing = para.line_spacing if isinstance(para.line_spacing, float) else 1.0
                    width = rect[2] - margins[0] - margins[2]
                    per_line = max(1, int(width / (size * 0.5)))
                    lines = sum(max(1, math.ceil(len(p.text) / per_line)) for p in tf.paragraphs)
                    need = [width, round(lines * size * 1.2 * spacing, 2)]
                    shapes.append({"id": shape.shape_id, "kind": "text", "rect": rect, "frame": {
                        "autosize": 0, "wrap": -1, "lines": lines, "margins": margins, "need": need,
                        "size": size, "spacing": spacing}})  # fmt: skip
                answer["slides"].append({"number": number, "shapes": shapes})
            answers.append(answer)
        return answers


class StubModel:
    def __init__(self, options):
        self.options, self.asked = options, []

    def chat(self, messages, **kw):
        lines = json.loads(messages[-1]["content"])["lines"]
        self.asked.append(lines)
        return {
            "content": json.dumps(
                {"results": [{"id": line["id"], "options": self.options} for line in lines]}
            )
        }


class FitRunTests(FitWorkbenchCase):
    def setUp(self):
        super().setUp()
        from dayframe.translate.workbench import ai_actor

        # A long line in a box with a shape right below it.
        self.wb.approve(
            self.line["id"], base_revision=self.wb.rows(self.pid, document_id=self.doc)[0]["revision"],
            target="Mina picked up the legendary Flame Sword from the ground and laughed out loud with joy.",
        )  # fmt: skip
        self.ai = self.wb.acting_as(ai_actor("stub"))
        self.office = FakePowerPoint()

    def fit(self, **kw):
        from dayframe.integrations import fitting

        return fitting.fit_document(
            self.ai, self.doc, office=self.office, pictures_dir=self.root / "pictures", **kw
        )

    def test_layout_steps_fix_it_and_wait_for_review(self):
        summary = self.fit(client=None)
        self.assertEqual([c["key"] for c in summary["before"]], ["S1.sh%d" % self.shape])
        self.assertEqual(summary["left"], [])
        rows = self.wb.fit_changes(self.doc)
        self.assertEqual([r["kind"] for r in rows], ["spacing", "box"])
        self.assertEqual(
            rows[0]["place"],
            {"group": "S00001", "label": "Slide 1", "slide": 1,
             "text": "Mina picked up the legendary Flame Sword from the ground and laughed…"},
        )  # fmt: skip
        self.assertTrue(all(r["actor"] == "ai:stub" for r in rows))
        run = self.wb.fit_run(self.doc)
        self.assertEqual(run["status"], "done")
        pictures = summary["pictures"]["S00001"]
        self.assertEqual(pictures["label"], "Slide 1")
        folder = self.root / "pictures" / str(run["id"])
        self.assertEqual((folder / pictures["before"]).read_bytes(), b"PNG-1")
        self.assertEqual((folder / pictures["after"]).read_bytes(), b"PNG-1")
        # The before picture is of the document without the run's changes, drawn in the same session.
        last = self.office.calls[-1]
        self.assertEqual(len(last), 2)
        self.assertEqual(last[1]["measure"], False)
        # Nothing reaches the export until the owner accepts.
        out, _name = self.wb.export_bytes(self.doc)
        self.assertEqual(self.shape_rect(out), (144.0, 57.6))
        self.wb.accept_fit([r["id"] for r in rows])
        out, _name = self.wb.export_bytes(self.doc)
        self.assertGreater(self.shape_rect(out)[1], 57.6)

    def test_shorter_wording_keeps_the_least_shortened_that_fits(self):
        self.wb.set_fit_limits(self.pid, {"kinds": ["wording"]})
        model = StubModel([
            "Mina picked up the legendary Flame Sword from the ground and laughed.",
            "Mina took the Flame Sword and laughed.",
            "Mina took it.",
        ])  # fmt: skip
        summary = self.fit(client=model)
        (brief,) = model.asked[0]
        self.assertEqual(brief["id"], self.line["id"])
        self.assertLess(brief["max_characters"], len(brief["translation"]))
        (row,) = self.wb.fit_changes(self.doc)
        self.assertEqual(row["kind"], "wording")
        self.assertEqual(row["change"]["values"]["target"], "Mina took the Flame Sword and laughed.")
        proposal = self.wb.list_proposals(self.pid, kind="translation")[0]
        self.assertEqual(proposal["id"], row["proposal_id"])
        self.assertEqual(proposal["author"], "ai:stub")
        self.assertEqual(summary["wording"], 1)
        self.assertEqual(summary["left"], [])
        self.wb.accept_fit([row["id"]])
        self.assertEqual(
            self.wb.rows(self.pid, document_id=self.doc)[0]["target"],
            "Mina took the Flame Sword and laughed.",
        )

    def test_without_the_ai_what_is_left_is_reported(self):
        self.wb.set_fit_limits(self.pid, {"kinds": ["wording"]})
        summary = self.fit(client=None)
        self.assertEqual(summary["no_ai"], 1)
        self.assertEqual([c["key"] for c in summary["left"]], ["S1.sh%d" % self.shape])
        self.assertEqual(self.wb.fit_changes(self.doc), [])

    def test_a_model_error_keeps_the_layout_changes(self):
        from dayframe.integrations import llm

        class Broken:
            def chat(self, messages, **kw):
                raise llm.LocalModelError("The local AI is not running.")

        self.wb.set_fit_limits(self.pid, {"kinds": ["spacing", "wording"]})
        summary = self.fit(client=Broken())
        self.assertEqual(summary["error"], "The local AI is not running.")
        self.assertEqual(summary["no_ai"], 1)
        self.assertEqual([r["kind"] for r in self.wb.fit_changes(self.doc)], ["spacing"])
        self.assertEqual(self.wb.fit_run(self.doc)["status"], "done")

    def test_a_stopped_run_keeps_what_it_found(self):
        summary = self.fit(client=None, cancelled=lambda: True)
        self.assertEqual(self.wb.fit_run(self.doc)["status"], "stopped")
        self.assertNotIn("pictures", summary)

    def test_a_draft_brief_has_the_room_of_its_shape(self):
        from dayframe.integrations import drafts

        bundle = self.wb.bundle(self.line["id"])
        room = drafts.RoomFinder(self.wb)(bundle["segment"])
        # A new text box grows with its text: 216 pt less its insets at 18 pt, and no line limit.
        self.assertEqual(room["characters_per_line"], 22)
        self.assertNotIn("lines", room)

    def test_shortening_sees_the_scene(self):
        self.wb.set_fit_limits(self.pid, {"kinds": ["wording"]})
        model = StubModel(["Mina took the Flame Sword and laughed."])
        self.fit(client=model)
        self.assertEqual(model.asked[0][0]["id"], self.line["id"])
        self.assertNotIn("before", model.asked[0][0])

    def test_a_waiting_draft_is_measured_and_comes_back_when_undone(self):
        self.wb.set_fit_limits(self.pid, {"kinds": ["wording"]})
        line = self.line["id"]
        revision = self.wb.rows(self.pid, document_id=self.doc)[0]["revision"]
        short = "Mina took the sword."
        draft = self.ai.submit_translation(
            line, "Mina picked up the legendary Flame Sword from the ground, laughing with joy for a long while.",
            base_revision=revision,
        )  # fmt: skip
        self.assertEqual(self.wb.fit_drafts(self.doc), {line: draft["payload"]["target"]})
        model = StubModel([short])
        summary = self.fit(client=model, use_drafts=True)
        self.assertEqual(summary["drafts"], 1)
        self.assertEqual(model.asked[0][0]["translation"], draft["payload"]["target"])
        (row,) = self.wb.fit_changes(self.doc)
        self.assertEqual(row["change"]["before"]["target"], draft["payload"]["target"])
        # The shorter wording replaced the draft in Proposals; undoing it brings the draft back.
        self.assertEqual(self.wb.get_proposal(draft["id"])["status"], "superseded")
        self.wb.undo_fit([row["id"]])
        self.assertEqual(self.wb.get_proposal(draft["id"])["status"], "pending")
        self.assertEqual(self.wb.get_proposal(row["proposal_id"])["status"], "rejected")

    def test_reply_options(self):
        from dayframe.integrations import fitting

        text = '<think>hm</think>```json\n{"results": [{"id": "4", "options": ["a", " ", "b", "c", "d"]}, {"id": "x"}]}\n```'
        self.assertEqual(fitting.reply_options(text), {4: ["a", "b", "c"]})
        self.assertEqual(
            fitting.reply_options('{"results": [{"id": 2, "options": "short"}]}'), {2: ["short"]}
        )
        self.assertEqual(fitting.reply_options("no"), {})


def png(width=60, height=40):
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QImage

    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor("#336699"))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


class AssistantFitTests(FitWorkbenchCase):
    """measure_layout and fit_layout as the Translation mode calls them on a job."""

    def setUp(self):
        super().setUp()
        from dayframe.data.store import Store
        from dayframe.integrations import assistant as A
        from dayframe.translate.workbench import Workbench, ai_actor

        self.A = A
        self.wb.approve(
            self.line["id"], base_revision=self.wb.rows(self.pid, document_id=self.doc)[0]["revision"],
            target="Mina picked up the legendary Flame Sword from the ground and laughed out loud with joy.",
        )  # fmt: skip
        self.s = Store(self.root / "profile")
        self.addCleanup(self.s.close)
        self.s.register("owner", "pw")
        project = self.s.command("project.save", {"name": "Translation", "project_key": "TR"})
        details = {"direction": "ja>en", "locforge_project_id": self.pid, "locforge_document": self.doc}
        ticket = {
            "project_id": project["id"],
            "title": "Deck",
            "ticket_type": "translation",
            "details": details,
        }
        job = self.s.command("ticket.capture", {"ticket": ticket})
        path, pictures = self.root / "translation.db", self.root / "pictures"

        class Access:
            def __init__(self):
                self.pictures = pictures

            def open(self):
                return Workbench(path, ai_actor("qwen3"), create=False)

        self.ctx = A.Context(self.s.snapshot(), translation=Access())
        self.key = self.ctx.key(self.ctx.ticket(job["id"]))
        office = FakePowerPoint()
        for name, value in (("run", office.run), ("available", lambda _fmt: True)):
            patcher = mock.patch.object(officefit, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_measure_then_fit_a_job_from_the_assistant(self):
        measured = self.A.run_tool(self.ctx, "measure_layout", {"job": self.key})
        self.assertEqual(measured["format"], "pptx")
        (problem,) = measured["problems"]
        self.assertEqual(problem["where"], "S1.sh%d" % self.shape)
        self.assertEqual(problem["lines"], [self.line["id"]])
        fitted = self.A.run_tool(self.ctx, "fit_layout", {"job": self.key})
        self.assertEqual(fitted["still_not_fitting"], [])
        self.assertGreater(fitted["changes"], 0)
        self.assertEqual(fitted["waits_in"], "Translate > Fit")
        rows = self.wb.fit_changes(self.doc)
        self.assertTrue(rows and all(r["status"] == "pending" for r in rows))
        # Accepting is the owner's: the AI's workbench refuses it.
        ai = self.wb.acting_as("ai:qwen3")
        with self.assertRaises(Exception):
            ai.accept_fit([rows[0]["id"]])


class PicturePowerPoint(FakePowerPoint):
    def run(self, fmt, files):
        answers = super().run(fmt, files)
        for answer in answers:
            answer["pictures"] = [png() for _ in answer["pictures"]]
        return answers


class FitPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import shutil
        import uuid

        from pptx import Presentation
        from pptx.util import Pt

        from dayframe.data.store import Store
        from dayframe.ui.window import DayFrame

        self.errors = []
        for where in ("translate", "translate_editor", "translate_fit"):
            patcher = mock.patch(
                "dayframe.ui.window.%s.error" % where, lambda parent, exc: self.errors.append(str(exc))
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = Path("build/test-data").absolute() / ("fit-page-" + uuid.uuid4().hex[:8])
        self.addCleanup(shutil.rmtree, self.root, True)
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.settle()
        wb = self.w.workbench()
        self.pid = wb.create_project("Harbor Tale", direction="ja>en")["id"]
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Pt(36), Pt(144), Pt(216), Pt(57.6))
        box.text_frame.text = "炎の剣を拾った。"
        out = io.BytesIO()
        prs.save(out)
        self.doc = wb.import_bytes(self.pid, out.getvalue(), "deck.pptx")["document"]["id"]
        line = wb.rows(self.pid, document_id=self.doc)[0]
        wb.approve(
            line["id"], base_revision=line["revision"],
            target="Mina picked up the legendary Flame Sword from the ground and laughed out loud with joy.",
        )  # fmt: skip
        wb.set_fit_limits(self.pid, {"kinds": ["spacing", "box", "font"]})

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
        import time

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                self.settle()
                return
            time.sleep(0.02)
        self.fail("timed out")

    def buttons(self, text):
        from PySide6.QtWidgets import QPushButton

        return [b for b in self.w.findChildren(QPushButton) if b.text() == text and b.isVisible()]

    def test_fit_review_accept_and_undo(self):
        from PySide6.QtWidgets import QDialog, QLabel, QTabBar

        from dayframe.ui.window import translate_fit

        office = PicturePowerPoint()
        with (
            mock.patch.object(officefit, "run", office.run),
            mock.patch.object(officefit, "available", lambda fmt: True),
            mock.patch.object(translate_fit.FitDialog, "exec", lambda _d: QDialog.Accepted),
        ):
            self.w.open_fit(self.doc)
            self.settle()
            self.assertEqual(self.w.translate_tab, "Fit")
            self.assertTrue(
                any(lab.text().startswith("Not fitted yet") for lab in self.w.findChildren(QLabel))
            )
            (start,) = self.buttons("Fit to layout")
            start.click()
            self.assertIsNotNone(self.w.fit_job)
            self.wait(lambda: self.w.fit_job is None)
        self.assertEqual(self.errors, [])
        self.assertEqual(self.w.toast.text(), "1 shape did not fit, 2 changes wait for you.")
        self.assertEqual(self.w.translate_tab_counts()["Fit"], 2)
        tabs = [t for t in self.w.findChildren(QTabBar, "translateTabs") if t.isVisible()]
        self.assertIn("Fit (2)", [tabs[-1].tabText(i) for i in range(tabs[-1].count())])
        pictures = [
            lab
            for lab in self.w.findChildren(QLabel)
            if lab.accessibleName() in ("Before picture", "After picture")
        ]
        self.assertEqual(len(pictures), 2)
        self.assertTrue(all(not p.pixmap().isNull() for p in pictures))
        changes = [w for w in self.w.findChildren(QWidget_()) if w.accessibleName() == "Fit change"]
        self.assertEqual(len(changes), 2)
        # The run's actor is the system when the AI does not take part; only the owner reviews.
        wb = self.w.workbench()
        self.assertEqual(wb.fit_run(self.doc)["actor"], "system:fit")
        (accept,) = self.buttons("Accept this slide")
        accept.click()
        self.settle()
        self.assertEqual(self.w.toast.text(), "Accepted 2 changes")
        self.assertEqual(wb.count_fit_pending(), 0)
        self.assertEqual(len(wb.fit_layout(self.doc)), 2)
        # An accepted layout change can be undone, after a question.
        with mock.patch.object(translate_fit, "confirm", lambda *_a: True):
            self.buttons("Undo")[0].click()
            self.settle()
        self.assertEqual(len(wb.fit_layout(self.doc)), 1)
        # The editor's Document menu and Ctrl+K lead here.
        self.w.open_document(self.doc)
        self.settle()
        self.w.fit_open_document()
        self.settle()
        self.assertEqual(self.w.translate_tab, "Fit")
        self.assertIn("Fit the open document to its layout", [e[0] for e in self.w.palette_entries()])

    def test_limits_dialog_saves_per_project(self):
        from PySide6.QtWidgets import QDialog

        from dayframe.ui.window import translate_fit

        def accept(dialog):
            dialog.kinds["wording"].setChecked(True)
            dialog.font_floor.setValue(80)
            dialog.keep_pages.setChecked(True)
            return QDialog.Accepted

        with mock.patch.object(translate_fit.LimitsDialog, "exec", accept):
            self.w.edit_fit_limits(self.pid)
        limits = self.w.workbench().fit_limits(self.pid)
        self.assertEqual(limits.kinds, ("spacing", "box", "font", "wording"))
        self.assertEqual(limits.font_floor, 0.8)
        self.assertTrue(limits.keep_pages)
        self.assertEqual(self.w.toast.text(), "Fit limits saved")


def QWidget_():
    from PySide6.QtWidgets import QWidget

    return QWidget
