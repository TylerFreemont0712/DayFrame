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


if __name__ == "__main__":
    unittest.main()
