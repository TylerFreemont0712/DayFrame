"""crash.log: where DayFrame was when its window stopped responding."""

import faulthandler
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from dayframe import app as entry

BASE = Path(__file__).resolve().parents[1] / "build" / "test-data"


class CrashLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.was_enabled = faulthandler.is_enabled()

    def tearDown(self):
        faulthandler.cancel_dump_traceback_later()
        faulthandler.disable()
        if self.was_enabled:
            faulthandler.enable()

    def watch(self):
        watch = entry.watch_for_hangs(self.app, self.root)
        self.assertIsNotNone(watch)
        self.addCleanup(watch[0].close)
        self.addCleanup(watch[1].stop)
        return watch

    def test_a_window_that_stops_responding_leaves_where_it_was(self):
        with patch.object(entry, "HANG_SECONDS", 1):
            self.watch()
            # No events are handled while this sleeps, as in a window stuck in a loop.
            time.sleep(1.8)
        text = (self.root / "crash.log").read_text(encoding="utf-8")
        self.assertIn("=== DayFrame %s started" % entry.__version__, text)
        self.assertIn("Timeout (0:00:01)!", text)
        self.assertIn("test_crash_log.py", text)
        self.assertIn("test_a_window_that_stops_responding_leaves_where_it_was", text)

    def test_a_responsive_window_writes_nothing_and_a_long_log_starts_over(self):
        (self.root / "crash.log").write_text("x" * (entry.CRASH_LOG_BYTES + 1), encoding="utf-8")
        with patch.object(entry, "HANG_SECONDS", 1), patch.object(entry, "BEAT_MS", 200):
            self.watch()
            deadline = time.monotonic() + 1.8
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.05)
        self.assertTrue((self.root / "crash.old.log").exists())
        text = (self.root / "crash.log").read_text(encoding="utf-8")
        self.assertNotIn("Timeout", text)
        self.assertLess(len(text), 200)


if __name__ == "__main__":
    unittest.main()
