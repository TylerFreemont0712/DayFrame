"""The Ukiyo-e theme's painted art (ui/scenery.py) and how the window wears it."""

import socket
import unittest
import uuid
from datetime import date
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QThreadPool
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from dayframe.core.palettes import schemes
from dayframe.data.store import Store
from dayframe.ui import scenery
from dayframe.ui.theme import CURRENT, apply_theme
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

    def test_the_print_is_drawn_in_every_scheme(self):
        for key, _ in schemes("ukiyoe"):
            apply_theme({"theme": "ukiyoe", "themeColors": {"ukiyoe": key}})
            with self.subTest(scheme=key):
                image = QImage(640, 400, QImage.Format_ARGB32_Premultiplied)
                p = QPainter(image)
                p.setRenderHint(QPainter.Antialiasing)
                scenery.paint_scene(p, QRectF(0, 0, 640, 400))
                p.end()
                paper = QColor(CURRENT["bg"]).lightness()
                # The great wave fills the lower left; the sky to its right is clear paper.
                self.assertGreater(abs(lightness(image, 0, 300, 100, 390) - paper), 25)
                self.assertLess(abs(lightness(image, 270, 180, 300, 220) - paper), 20)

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
        # Choosing another theme rebuilds the shell without the print.
        self.assertTrue(self.w.execute("settings.save", {"theme": "graphite"}, refresh=False))
        apply_theme(self.w.data["settings"])
        self.w.build_shell()
        self.w.refresh()
        APP.processEvents()
        self.assertIsNone(self.w.scenery)
        self.assertEqual(len(self.rail_colors()), 1)


if __name__ == "__main__":
    unittest.main()
