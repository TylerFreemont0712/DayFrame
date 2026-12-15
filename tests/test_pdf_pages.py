"""Scanned PDFs (D-115): which pages are pictures, pictures of pages, OCR of them and how the
assistant reads such a PDF. The PDFs are made here: a text PDF written by hand, and a scanned
copy made of pictures of its pages."""

import io
import sys
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage

from dayframe.data.store import Store
from dayframe.integrations import assistant as A
from dayframe.integrations import filetext as F
from dayframe.integrations import ocr as OCR
from dayframe.integrations import pdfpages as PP

BASE = Path("build/test-data")
NOW = int(datetime(2026, 12, 7, 14, 0, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp() * 1000)
PAGES = (["Quarterly checklist", "Invoice number 4821"], ["Delivery schedule", "Second week of March"])


def text_pdf(pages=PAGES):
    """A PDF with real text in Helvetica, one page per list of lines."""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        None,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    kids = []
    for lines in pages:
        stream = "BT /F1 28 Tf 72 720 Td " + " ".join("(%s) Tj 0 -40 Td" % line for line in lines) + " ET"
        objects.append("<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
            "/Contents %d 0 R >>" % len(objects)
        )
        kids.append("%d 0 R" % len(objects))
    objects[1] = "<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join(kids), len(kids))
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(("%d 0 obj\n%s\nendobj\n" % (number, body)).encode("latin-1"))
    start = out.tell()
    out.write(("xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)).encode())
    for offset in offsets:
        out.write(("%010d 00000 n \n" % offset).encode())
    out.write(
        ("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)).encode()
    )
    return out.getvalue()


def jpeg(png):
    image = QImage.fromData(png)
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "JPEG", 90)
    return bytes(buffer.data())


def scanned_pdf(source, keep_text=()):
    """A copy of source whose pages are pictures, except the page numbers in keep_text."""
    import pypdfium2 as pdfium

    original = pdfium.PdfDocument(source)
    copy = pdfium.PdfDocument.new()
    for number in range(1, len(original) + 1):
        if number in keep_text:
            copy.import_pages(original, [number - 1])
            continue
        page = copy.new_page(595, 842)
        picture = pdfium.PdfImage.new(copy)
        picture.load_jpeg(io.BytesIO(jpeg(PP.render(source, number, 1800, 200))), inline=False)
        picture.set_matrix(pdfium.PdfMatrix().scale(595, 842))
        page.insert_obj(picture)
        page.gen_content()
    out = io.BytesIO()
    copy.save(out)
    return out.getvalue()


class FakeOcr:
    def __init__(self, engine="Test OCR"):
        self.name = engine
        self.pictures = 0

    def engine(self):
        return self.name

    def read(self, pictures):
        self.pictures += len(pictures)
        return ["Text the OCR found on picture %d" % (n + 1) for n in range(len(pictures))]


class Files:
    """The window's TicketFiles over a Store, with pictures as the PNGs pdfpages draws."""

    def __init__(self, store):
        self.store = store

    def read(self, kind, record_id):
        return self.store.read_file(record_id)

    def page_picture(self, kind, record_id, number):
        return PP.render(self.read(kind, record_id), number), "image/png"


@unittest.skipUnless(PP.available(), "pypdfium2 is not installed")
class PageTests(unittest.TestCase):
    def test_scanned_pages_are_found_and_drawn(self):
        source = text_pdf()
        self.assertEqual(
            F.pdf_pages(source),
            ["Quarterly checklist\nInvoice number 4821", "Delivery schedule\nSecond week of March"],
        )
        self.assertEqual(PP.scanned(F.pdf_pages(source)), [])
        scan = scanned_pdf(source)
        self.assertEqual(F.pdf_pages(scan), ["", ""])
        self.assertEqual(PP.scanned(F.pdf_pages(scan)), [1, 2])
        with self.assertRaisesRegex(F.Unreadable, "scanned PDF"):
            F.extract("scan.pdf", scan)
        self.assertEqual(PP.page_count(scan), 2)
        picture = QImage.fromData(PP.render(scan, 2))
        self.assertEqual(
            (picture.height(), picture.width()), (PP.MODEL_SIDE, round(PP.MODEL_SIDE * 595 / 842))
        )
        with self.assertRaisesRegex(F.Unreadable, "has 2 pages"):
            PP.render(scan, 3)
        with self.assertRaises(F.Unreadable):
            PP.render(b"not a pdf", 1)

    def test_png_encoding_keeps_grey_colour_and_rgbx_pictures(self):
        for channels, pixel in ((1, b"\x80"), (3, b"\x10\x80\xf0"), (4, b"\x10\x80\xf0\x00")):
            width, height = 3, 2
            stride = width * channels + 2  # rows padded, as PDFium may pad them
            buffer = b"".join(pixel * width + b"\x00\x00" for _ in range(height))
            image = QImage.fromData(PP.encode_png(buffer, width, height, stride, channels))
            self.assertEqual((image.width(), image.height()), (3, 2))
            colour = image.pixelColor(2, 1)
            expected = (0x80, 0x80, 0x80) if channels == 1 else (0x10, 0x80, 0xF0)
            self.assertEqual((colour.red(), colour.green(), colour.blue()), expected)
            self.assertEqual(colour.alpha(), 255)

    @unittest.skipUnless(sys.platform == "win32" or OCR.tesseract(), "no OCR engine on this platform")
    def test_ocr_reads_a_picture_of_a_page(self):
        reader = OCR.Reader()
        if not reader.engine():
            self.skipTest("no OCR engine on this computer")
        (text,) = reader.read([PP.render(text_pdf(), 1, PP.OCR_SIDE, 300)])
        # OCR may misread a letter or two (Quarteriy), so look for the clearer words.
        self.assertIn("checklist", text.casefold())
        self.assertIn("4821", text)
        self.assertEqual(OCR.tidy("会 議 の 議事録  Invoice   4821\n\n"), "会議の議事録 Invoice 4821")


@unittest.skipUnless(PP.available(), "pypdfium2 is not installed")
class AssistantTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        project = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.ticket = self.s.command("ticket.save", {"project_id": project["id"], "title": "Checklist"})
        self.key = "WRK-" + self.ticket["id"][:6].upper()
        # Page 1 keeps its text; page 2 is a scanned picture.
        self.mixed = scanned_pdf(text_pdf(), keep_text=(1,))
        self.s.command(
            "file.add", {"owner_id": self.ticket["id"], "name": "mixed.pdf", "content": self.mixed}
        )
        self.s.command(
            "file.add",
            {"owner_id": self.ticket["id"], "name": "scan.pdf", "content": scanned_pdf(text_pdf())},
        )

    def tearDown(self):
        self.s.close()

    def read(self, name, **context):
        ctx = A.Context(self.s.snapshot(), NOW, files=Files(self.s), **context)
        return ctx, A.run_tool(ctx, "read_file", {"ticket": self.key, "file": name})

    def test_ocr_fills_in_scanned_pages(self):
        ocr = FakeOcr()
        _, out = self.read("mixed.pdf", ocr=ocr)
        self.assertIn("--- Page 1 ---\nQuarterly checklist", out["text"])
        self.assertIn("--- Page 2 (read by OCR) ---\nText the OCR found on picture 1", out["text"])
        self.assertEqual(
            out["pages_note"], "Page 2 is scanned; Test OCR read it, so names and numbers may be misread."
        )
        self.assertEqual(ocr.pictures, 1)
        _, out = self.read("scan.pdf", ocr=ocr, vision=True)
        self.assertIn("Pages 1–2 are scanned", out["pages_note"])
        self.assertIn("view_image (page)", out["pages_note"])

    def test_without_ocr_a_model_with_vision_looks_at_the_pages(self):
        ctx, out = self.read("mixed.pdf", vision=True)
        self.assertIn("Quarterly checklist", out["text"])
        self.assertNotIn("Page 2", out["text"])
        self.assertIn("Page 2 is scanned with no text: look at it with view_image", out["pages_note"])
        shown = A.run_tool(ctx, "view_image", {"ticket": self.key, "image": "mixed.pdf", "page": 2})
        self.assertEqual(shown["image"], "mixed.pdf · page 2")
        self.assertTrue(ctx.images[0]["url"].startswith("data:image/png;base64,"))
        late = A.run_tool(ctx, "view_image", {"ticket": self.key, "image": "mixed.pdf", "page": 9})
        self.assertEqual(late["error"], "This PDF has 2 pages.")

    def test_without_ocr_or_vision_the_owner_is_told_what_would_read_it(self):
        _, out = self.read("mixed.pdf", ocr=FakeOcr(engine=""))
        self.assertIn("Reading scanned pages needs OCR", out["pages_note"])
        _, out = self.read("scan.pdf")
        self.assertIn("Pages 1–2 are scanned with no text", out["error"])
        self.assertIn("mmproj", out["error"])

    def test_scanned_pdfs_on_the_web_are_read_by_ocr(self):
        from dayframe.integrations import web as WEB

        scan = scanned_pdf(text_pdf())

        class Web:
            def fetch(self, url):
                return WEB.page({"url": url, "type": "application/pdf", "body": scan, "cut": False})

        ctx = A.Context(self.s.snapshot(), NOW, web=Web(), ocr=FakeOcr(), vision=True)
        out = A.run_tool(ctx, "read_web_page", {"url": "https://example.com/files/scan.pdf"})
        self.assertIn("--- Page 2 (read by OCR) ---", out["text"])
        self.assertEqual(
            out["pages_note"],
            "Pages 1–2 are scanned; Test OCR read them, so names and numbers may be misread.",
        )


if __name__ == "__main__":
    unittest.main()
