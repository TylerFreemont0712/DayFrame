"""The translation engine's pure layers (D-130): text tools, file readers and writers.

All text here is made up. No database, no Qt.
"""

import io
import json
import unittest

from dayframe.translate.errors import PlaceholderError, ValidationError
from dayframe.translate.formats import ocr_engine, ocrfmt
from dayframe.translate.formats.base import FormatProfile, detect_format, encode_like
from dayframe.translate.formats.registry import extract_document, planned_reader, render_document
from dayframe.translate.text.encoding import decode_bytes
from dayframe.translate.text.length import check_length
from dayframe.translate.text.normalize import match_form
from dayframe.translate.text.placeholders import protect, restore, verify
from dayframe.translate.text.segment import split_sentences


def targets(result, by_key):
    return [(s.locator, by_key[s.key]) for s in result.segments if s.key in by_key]


class TextTests(unittest.TestCase):
    def test_placeholders_are_protected_restored_and_checked(self):
        source = "{name}は<b>%d</b>個の宝石を手に入れた。\\n"
        guarded = protect(source)
        self.assertEqual(len(guarded.placeholders), 5)
        self.assertNotIn("{name}", guarded.text)
        self.assertEqual(restore(guarded.text, guarded.placeholders), source)
        with self.assertRaises(PlaceholderError):
            restore(guarded.text + chr(0xF8FF), guarded.placeholders)
        issues = verify(source, "{name} found <b>%d</b> gems.")
        self.assertEqual([(i.kind, i.placeholder) for i in issues], [("missing", "\\n")])
        self.assertEqual(verify(source, "{name} found <b>%d</b> gems.\\n"), [])

    def test_match_forms_fold_width_case_and_kana(self):
        self.assertEqual(match_form("ＡＢＣ　ポーション", "ja"), match_form("ABC ポーション", "ja"))
        self.assertEqual(match_form("Flame  Sword", "en"), match_form("flame sword", "en"))

    def test_encodings_and_lengths(self):
        result = decode_bytes("勇者は剣を抜いた。宿屋で休んだ。".encode("shift_jis"))
        self.assertEqual(result.text, "勇者は剣を抜いた。宿屋で休んだ。")
        self.assertIn(result.encoding.replace("-", "_").lower(), ("shift_jis", "cp932"))
        self.assertTrue(check_length("ポーション", 10, "width").ok)
        over = check_length("ポーション", 8, "width")
        self.assertFalse(over.ok)
        self.assertEqual(over.over_by, 2)
        spans = split_sentences("朝だ。起きて！船が出る？", "ja")
        self.assertEqual([s.text for s in spans], ["朝だ。", "起きて！", "船が出る？"])


class FormatTests(unittest.TestCase):
    def test_detect_format_and_encode_like(self):
        self.assertEqual(detect_format("a.XLSX", None), "xlsx")
        self.assertEqual(detect_format("a.tsv", None), "csv")
        self.assertEqual(detect_format("a.bin", FormatProfile(format="json")), "json")
        with self.assertRaises(ValidationError):
            detect_format("a.bin", None)
        with self.assertRaises(ValidationError):
            detect_format("old.xls", None)
        out = encode_like("x".encode("utf-16"), "炎", "utf-16")
        self.assertEqual(out.decode("utf-16"), "炎")

    def test_csv_round_trip_keeps_untouched_bytes(self):
        data = 'key,ja,en\nm.start,はじめる,\nm.quit,"やめる, 本当に",Quit\n'.encode("utf-8")
        result = extract_document(data, "menu.csv", None, "ja")
        self.assertEqual([(s.key, s.source, s.target) for s in result.segments],
                         [("m.start", "はじめる", None), ("m.quit", "やめる, 本当に", "Quit")])  # fmt: skip
        self.assertEqual(render_document(data, result.profile, []), data)
        out = render_document(data, result.profile, targets(result, {"m.start": "Start"})).decode("utf-8")
        self.assertIn("m.start,はじめる,Start", out)
        self.assertIn('"やめる, 本当に",Quit', out)

    def test_json_and_text(self):
        data = json.dumps({"ui": {"ok": "決定", "back": "戻る"}}, ensure_ascii=False).encode("utf-8")
        result = extract_document(data, "ui.json", None, "ja")
        self.assertEqual(sorted(s.source for s in result.segments), ["戻る", "決定"])
        out = json.loads(
            render_document(data, result.profile, [(s.locator, s.source + "!") for s in result.segments])
        )
        self.assertEqual(out["ui"]["ok"], "決定!")
        text = "一行目\n\n二行目\n".encode("utf-8")
        result = extract_document(text, "lines.txt", None, "ja")
        self.assertEqual([s.source for s in result.segments], ["一行目", "二行目"])
        out = render_document(text, result.profile, [(s.locator, "line") for s in result.segments])
        self.assertEqual(out.decode("utf-8"), "line\n\nline\n")

    def test_subtitles_and_po(self):
        srt = "1\n00:00:01,000 --> 00:00:02,000\nおはよう\n\n2\n00:00:03,000 --> 00:00:04,500\nまたね\n".encode()
        result = extract_document(srt, "ep1.srt", None, "ja")
        self.assertEqual([s.source for s in result.segments], ["おはよう", "またね"])
        out = render_document(srt, result.profile, [(result.segments[1].locator, "See you")]).decode()
        self.assertIn("00:00:03,000 --> 00:00:04,500\nSee you", out)
        self.assertIn("おはよう", out)
        po = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "保存"\nmsgstr ""\n'.encode()
        result = extract_document(po, "app.po", None, "ja")
        self.assertEqual([s.source for s in result.segments], ["保存"])
        self.assertIn(
            'msgstr "Save"',
            render_document(po, result.profile, [(result.segments[0].locator, "Save")]).decode(),
        )

    def test_xlsx_round_trip(self):
        import openpyxl

        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Items"
        sheet.append(["ID", "Japanese", "English", "Max"])
        sheet.append(["I1", "炎の剣", None, 12])
        sheet.append(["I2", "氷の盾", "Ice Shield", 12])
        book.create_sheet("Notes").append(["memo"])
        buf = io.BytesIO()
        book.save(buf)
        data = buf.getvalue()
        result = extract_document(data, "items.xlsx", None, "ja")
        self.assertEqual([(s.key, s.source, s.target, s.sheet) for s in result.segments],
                         [("I1", "炎の剣", None, "Items"), ("I2", "氷の盾", "Ice Shield", "Items")])  # fmt: skip
        self.assertEqual(result.segments[0].max_length, 12)
        out = openpyxl.load_workbook(
            io.BytesIO(render_document(data, result.profile, targets(result, {"I1": "Flame Sword"})))
        )
        self.assertEqual(out["Items"]["C2"].value, "Flame Sword")
        self.assertEqual(out["Items"]["C3"].value, "Ice Shield")
        self.assertEqual(out["Notes"]["A1"].value, "memo")

    def test_docx_round_trip(self):
        import docx

        document = docx.Document()
        document.add_paragraph("こんにちは世界")
        document.add_paragraph("")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "名前"
        table.cell(0, 1).text = "ABC"
        buf = io.BytesIO()
        document.save(buf)
        data = buf.getvalue()
        result = extract_document(data, "doc.docx", None, "ja")
        self.assertEqual([s.source for s in result.segments], ["こんにちは世界", "名前"])
        texts = ["Hello world", "Name"]
        out = docx.Document(io.BytesIO(render_document(data, result.profile, [(s.locator, t) for s, t in zip(result.segments, texts)])))  # fmt: skip
        self.assertEqual(out.paragraphs[0].text, "Hello world")
        self.assertEqual(out.tables[0].cell(0, 0).text, "Name")
        self.assertEqual(out.tables[0].cell(0, 1).text, "ABC")

    def test_pptx_round_trip(self):
        from pptx import Presentation
        from pptx.util import Inches

        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = "会議の議題"
        box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1))
        box.text_frame.text = "予算を確認する。"
        buf = io.BytesIO()
        deck.save(buf)
        data = buf.getvalue()
        result = extract_document(data, "deck.pptx", None, "ja")
        self.assertEqual([s.source for s in result.segments], ["会議の議題", "予算を確認する。"])
        texts = ["Meeting agenda", "Check the budget."]
        out = Presentation(io.BytesIO(render_document(data, result.profile, [(s.locator, t) for s, t in zip(result.segments, texts)])))  # fmt: skip
        found = [shape.text_frame.text for shape in out.slides[0].shapes if shape.has_text_frame]
        self.assertEqual(sorted(found), sorted(texts))


class OcrTests(unittest.TestCase):
    def tearDown(self):
        ocr_engine.configure(None)
        ocrfmt.set_second_reader(None)

    def test_the_ocr_folder_is_configurable_and_never_downloaded(self):
        self.assertEqual(str(ocr_engine.home()), ocr_engine.DEFAULT_HOME)
        ocr_engine.configure("build/test-data/no-ocr-here")
        self.assertFalse(ocr_engine.ready())
        with self.assertRaisesRegex(ValidationError, "Settings > Integrations"):
            ocr_engine.require()
        self.assertFalse(hasattr(ocr_engine, "setup"))
        self.assertEqual(planned_reader(b"\x89PNG", "scan.png", None), "ocr")
        self.assertEqual(planned_reader(b"a,b\n", "x.csv", None), "builtin")

    def test_the_second_reader_is_pluggable_and_never_fails_an_import(self):
        self.assertFalse(ocrfmt.crosscheck_available())
        ocrfmt.set_second_reader(lambda png: "港町の朝", "Windows OCR")
        self.assertTrue(ocrfmt.crosscheck_available())
        self.assertEqual(ocrfmt.second_reader_name(), "Windows OCR")
        self.assertEqual(ocrfmt._second_reading(b""), "港町の朝")
        self.assertGreater(ocrfmt.agreement("港町の朝", "港町の朝だ"), 90)
        self.assertLess(ocrfmt.agreement("全然違う文章", "港町の朝"), 55)

        def broken(png):
            raise OSError("engine gone")

        ocrfmt.set_second_reader(broken, "Windows OCR")
        self.assertIsNone(ocrfmt._second_reading(b""))


if __name__ == "__main__":
    unittest.main()
