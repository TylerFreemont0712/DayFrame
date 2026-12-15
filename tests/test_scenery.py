"""The Ukiyo-e theme's prints and printed chrome (ui/scenery.py) and how the window wears them."""

import socket
import tomllib
import unittest
import uuid
from datetime import date
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QThreadPool
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QWidget

from dayframe.core.palettes import schemes
from dayframe.data.store import Store
from dayframe.ui import scenery
from dayframe.ui.theme import apply_theme
from dayframe.ui.window import DayFrame

APP = QApplication.instance() or QApplication([])


def unused_url():
    """A loopback address where nothing listens."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return "http://127.0.0.1:%d/v1" % probe.getsockname()[1]


def lightness(image, left, top, right, bottom, step=4):
    """Average lightness (0 to 255) of a region of an image."""
    values = [
        image.pixelColor(x, y).lightness() for x in range(left, right, step) for y in range(top, bottom, step)
    ]
    return sum(values) / len(values)


class ArtTests(unittest.TestCase):
    def tearDown(self):
        apply_theme({"theme": "graphite"})

    def test_dates_and_numbers_in_kanji(self):
        self.assertEqual(
            [scenery.kanji_number(n) for n in (1, 10, 12, 20, 31)], ["一", "十", "十二", "二十", "三十一"]
        )
        self.assertEqual(scenery.kanji_date(date(2026, 12, 10)), "十二月十日（木）")
        self.assertEqual(scenery.kanji_date(date(2027, 1, 3)), "一月三日（日）")

    def test_every_scheme_hangs_a_bundled_print(self):
        folder = Path("dayframe/resources/prints")
        for key, _ in schemes("ukiyoe"):
            with self.subTest(scheme=key):
                name, _, (fx, fy) = scenery.PRINTS[key]
                self.assertTrue((folder / (name + ".jpg")).is_file())
                self.assertFalse(scenery.source(name).isNull())
                self.assertTrue(0 <= fx <= 1 and 0 <= fy <= 1)
        # Custom colors hang the night print on dark paper and the wave on light paper.
        self.assertEqual(scenery.print_for({"scheme": "custom", "dark": True}), scenery.PRINTS["yoru"])
        self.assertEqual(scenery.print_for({"scheme": "custom", "dark": False}), scenery.PRINTS["aizuri"])
        # The prints are packaged with the app.
        with open("pyproject.toml", "rb") as handle:
            data = tomllib.load(handle)["tool"]["setuptools"]["package-data"]["dayframe"]
        self.assertIn("resources/prints/*.jpg", data)
        self.assertIn("dayframe/resources/prints", Path("DayFrame.spec").read_text(encoding="utf-8"))

    def test_the_print_covers_the_page_area_in_every_scheme(self):
        for key, _ in schemes("ukiyoe"):
            apply_theme({"theme": "ukiyoe", "themeColors": {"ukiyoe": key}})
            # Wider and taller than the print itself, and on a scaled display.
            for width, height, ratio in ((640, 400, 1.0), (300, 900, 1.0), (500, 300, 1.5)):
                with self.subTest(scheme=key, size=(width, height, ratio)):
                    image = scenery.print_scene(width, height, ratio=ratio)
                    self.assertEqual(
                        (image.width(), image.height()), (round(width * ratio), round(height * ratio))
                    )
                    self.assertEqual(image.devicePixelRatio(), ratio)
                    # A picture, not plain paper.
                    colors = {
                        image.pixel(x, y)
                        for x in range(0, image.width(), 23)
                        for y in range(0, image.height(), 19)
                    }
                    self.assertGreater(len(colors), 40)

    def test_sumie_is_ink_and_yoru_is_night(self):
        apply_theme({"theme": "ukiyoe", "themeColors": {"ukiyoe": "sumie"}})
        ink = scenery.print_scene(320, 200)
        for x, y in ((20, 20), (160, 100), (300, 180)):
            color = ink.pixelColor(x, y)
            self.assertEqual(color.red(), color.green())
            self.assertEqual(color.green(), color.blue())
        apply_theme({"theme": "ukiyoe", "themeColors": {"ukiyoe": "yoru"}})
        night = lightness(scenery.print_scene(320, 200), 0, 0, 320, 200)
        apply_theme({"theme": "ukiyoe", "themeColors": {"ukiyoe": "aizuri"}})
        day = lightness(scenery.print_scene(320, 200), 0, 0, 320, 200)
        # Light text on the night palette needs a dark print under it.
        self.assertLess(night, 90)
        self.assertGreater(day, 150)

    def test_grounds_are_see_through_only_under_ukiyoe(self):
        def veiled():
            image = QImage(4, 4, QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            p = QPainter(image)
            scenery.veil(p, QRectF(0, 0, 4, 4))
            p.end()
            return image.pixelColor(1, 1).alpha()

        apply_theme({"theme": "graphite"})
        self.assertFalse(scenery.active())
        self.assertEqual(scenery.ground("bg").alpha(), 255)
        self.assertEqual(veiled(), 0)
        apply_theme({"theme": "ukiyoe"})
        self.assertTrue(scenery.active())
        self.assertLess(scenery.ground("bg").alpha(), 255)
        self.assertGreater(veiled(), 0)


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(Path("build/test-data") / uuid.uuid4().hex)
        self.s.register("ui", "made-up")
        self.s.load_examples()
        # The Assistant page checks the local AI: keep it on a closed port, with no launcher.
        folder = Path("build/test-data") / uuid.uuid4().hex
        self.s.settings({"theme": "ukiyoe", "aiUrl": unused_url(), "aiLauncher": str(folder / "no-launcher")})
        self.w = DayFrame(self.s)
        self.w.resize(1280, 800)
        self.w.show()
        APP.processEvents()

    def tearDown(self):
        # Let the page's background checks answer before the window goes.
        QThreadPool.globalInstance().waitForDone(10000)
        APP.processEvents()
        self.w.close()
        self.w.deleteLater()
        self.w = None
        APP.processEvents()
        self.s.close()
        apply_theme({"theme": "graphite"})

    def rail_colors(self):
        image = self.w.grab().toImage()
        return {image.pixel(x, y) for x in range(4, 44, 3) for y in range(420, 600, 3)}

    def test_the_window_wears_the_print_and_takes_it_off(self):
        self.assertIsNotNone(self.w.scenery)
        # Every page has a Japanese name for the masthead's title slip.
        self.assertLessEqual(set(self.w.nav), set(scenery.PAGE_NAMES))
        for page in list(self.w.nav):
            self.w.navigate(page)
            APP.processEvents()
            self.assertFalse(self.w.grab().isNull(), page)
        # The rail carries the wave pattern, not a flat color.
        self.assertGreater(len(self.rail_colors()), 3)
        # The print fills the page area: right of the rail, between the bands.
        stage = self.w.scenery.stage()
        outer = self.w.centralWidget()
        self.assertEqual(stage.left(), 48)
        self.assertEqual(stage.right(), outer.width() - 1)
        self.assertGreater(stage.top(), 20)
        self.assertLess(stage.bottom(), outer.height() - 20)
        # Choosing another theme rebuilds the shell without the print.
        self.assertTrue(self.w.execute("settings.save", {"theme": "graphite"}, refresh=False))
        apply_theme(self.w.data["settings"])
        self.w.build_shell()
        self.w.refresh()
        APP.processEvents()
        self.assertIsNone(self.w.scenery)
        self.assertEqual(len(self.rail_colors()), 1)

    def test_the_assistant_paper_is_as_wide_as_its_message_box(self):
        self.w.navigate("Assistant")
        APP.processEvents()
        transcript = self.w.findChild(QWidget, "assistantTranscript")
        composer = self.w.findChild(QFrame, "composer")
        scroll = self.w.findChild(QScrollArea, "assistantScroll")
        self.assertIsNotNone(transcript)
        self.assertIsNotNone(composer)
        # The paper column matches the message box; the scroll area around it stays see-through,
        # so the print shows at the sides.
        self.assertLessEqual(abs(transcript.width() - composer.width()), 2)
        self.assertLess(transcript.width(), scroll.viewport().width())


if __name__ == "__main__":
    unittest.main()
