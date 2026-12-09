"""Text from the files kept on tickets, for the Assistant: Word, Excel, PowerPoint and
OpenDocument files, PDFs, text in the usual encodings, and why a file cannot be read."""

import io
import unittest
import zipfile

from dayframe.integrations import filetext as F

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
P = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


def zipped(parts):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def pdf(lines):
    """A one-page PDF that shows lines of Helvetica text."""
    stream = "BT /F1 12 Tf 14 TL 20 180 Td " + " ".join("(%s) '" % line for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        "<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (number, body)).encode("latin-1")
    start = len(out)
    out += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)).encode()
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += (
        "trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    ).encode()
    return out


class FileTextTests(unittest.TestCase):
    def test_word_files_keep_paragraphs_tabs_and_footnotes(self):
        document = (
            "<w:document %s><w:body><w:p><w:r><w:t>Style guide</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Term</w:t></w:r><w:r><w:tab/><w:t>用語 &amp; notes</w:t></w:r></w:p>"
            "</w:body></w:document>" % W
        )
        notes = "<w:footnotes %s><w:footnote><w:p><w:r><w:t>See page 2.</w:t></w:r></w:p></w:footnote></w:footnotes>"
        data = zipped({"word/document.xml": document, "word/footnotes.xml": notes % W})
        self.assertEqual(F.extract("guide.docx", data), "Style guide\nTerm\t用語 & notes\n\nSee page 2.")

    def test_spreadsheets_read_as_named_sheets_of_tab_separated_rows(self):
        workbook = (
            '<workbook %s %s><sheets><sheet name="Plan" sheetId="1" r:id="rId1"/>'
            '<sheet name="Checks" sheetId="2" r:id="rId2"/></sheets></workbook>' % (S, R)
        )
        rels = (
            '<Relationships %s><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/></Relationships>' % P
        )
        shared = "<sst %s><si><t>Task</t></si><si><t>Hours</t></si><si><r><t>Dra</t></r><r><t>ft</t></r></si></sst>"
        sheet1 = (
            '<worksheet %s><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>3.5</v></c>'
            '<c r="D2" t="inlineStr"><is><t>late</t></is></c></row></sheetData></worksheet>' % S
        )
        sheet2 = (
            '<worksheet %s><sheetData><row r="1"><c r="A1" t="b"><v>1</v></c></row></sheetData></worksheet>'
            % S
        )
        data = zipped(
            {
                "xl/workbook.xml": workbook,
                "xl/_rels/workbook.xml.rels": rels,
                "xl/sharedStrings.xml": shared % S,
                "xl/worksheets/sheet1.xml": sheet1,
                "xl/worksheets/sheet2.xml": sheet2,
            }
        )
        self.assertEqual(
            F.extract("plan.xlsx", data),
            "--- Sheet 1: Plan ---\nTask\tHours\nDraft\t3.5\t\tlate\n\n--- Sheet 2: Checks ---\nTRUE",
        )

    def test_slides_come_in_order_with_their_notes(self):
        def slide(text):
            return "<p:sld %s><a:p><a:r><a:t>%s</a:t></a:r></a:p></p:sld>" % (A, text)

        data = zipped(
            {
                "ppt/slides/slide10.xml": slide("Ten"),
                "ppt/slides/slide2.xml": slide("Two"),
                "ppt/slides/slide1.xml": slide("One"),
                "ppt/notesSlides/notesSlide2.xml": slide("Say two"),
            }
        )
        self.assertEqual(
            F.extract("deck.pptx", data),
            "--- Slide 1 ---\nOne\n\n--- Slide 2 ---\nTwo\nNotes: Say two\n\n--- Slide 3 ---\nTen",
        )

    def test_opendocument_text(self):
        content = (
            '<office:document-content xmlns:office="o" xmlns:text="t"><text:h>Title</text:h>'
            "<text:p>Body<text:tab/>text</text:p></office:document-content>"
        )
        self.assertEqual(F.extract("memo.odt", zipped({"content.xml": content})), "Title\nBody\ttext")

    def test_pdfs_read_page_by_page(self):
        text = F.extract("brief.pdf", pdf(["Delivery on Friday", "Glossary attached"]))
        self.assertTrue(text.startswith("--- Page 1 ---"), text)
        self.assertIn("Delivery on Friday", text)
        self.assertIn("Glossary attached", text)

    def test_text_in_the_usual_encodings_and_markup(self):
        self.assertEqual(F.extract("memo.txt", "会議メモ\r\n次回".encode("cp932")), "会議メモ\n次回")
        self.assertEqual(F.extract("memo.txt", "﻿UTF-8 with BOM".encode("utf-8")), "UTF-8 with BOM")
        self.assertEqual(F.extract("memo.md", "# Notes\n\n\n\n- one".encode("utf-16")), "# Notes\n\n- one")
        page = b"<html><style>p{}</style><script>x()</script><p>Hello &amp; welcome</p></html>"
        self.assertEqual(F.extract("page.html", page), "Hello & welcome")
        self.assertEqual(F.extract("notes", b"plain", "text/plain"), "plain")

    def test_kinds_and_why_a_file_cannot_be_read(self):
        self.assertEqual(F.kind_of("Screen.PNG"), "image")
        self.assertEqual(F.kind_of("scan", "image/jpeg"), "image")
        self.assertEqual(F.kind_of("logo.svg", "image/svg+xml"), "")
        self.assertEqual(F.kind_of("a.pdf"), "pdf")
        self.assertEqual(F.kind_of("a.xlsx"), "office")
        self.assertEqual(F.kind_of("a.srt"), "text")
        self.assertEqual(F.kind_of("setup.exe"), "")
        self.assertEqual(F.image_type("photo.JPG"), "image/jpeg")
        for name, data, reason in (
            ("shot.png", b"\x89PNG", "is an image"),
            ("setup.exe", b"MZ", "cannot read .exe files"),
            ("empty.txt", b"  \n ", "No text was found"),
            ("broken.docx", b"not a zip", "could not be opened"),
            ("broken.pdf", b"%PDF-1.4 nothing", "could not be read"),
            ("scan.pdf", pdf([]), "scanned PDF"),
        ):
            with self.assertRaises(F.Unreadable, msg=name) as raised:
                F.extract(name, data)
            self.assertIn(reason, str(raised.exception), name)


if __name__ == "__main__":
    unittest.main()
