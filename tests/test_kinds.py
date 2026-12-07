"""The kinds registry and the details form built from it."""

import unittest

from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPlainTextEdit

from dayframe.core import kinds as K
from dayframe.core import planning
from dayframe.ui.details_form import DetailsForm

APP = QApplication.instance() or QApplication([])

SAMPLE = K.Kind(
    "sample",
    "Sample",
    fields=(
        K.Field("person", "Person"),
        K.Field("notes", "Notes", "long_text"),
        K.Field("born", "Birth year", "year"),
        K.Field("day", "Day", "date"),
        K.Field("at", "Time", "time"),
        K.Field("seats", "Seats", "number"),
        K.Field("cost", "Cost", "money"),
        K.Field("link", "Link", "url"),
        K.Field("mode", "Mode", "choice", choices=(("train", "Train"), ("plane", "Plane"))),
        K.Field("steps", "Steps", "checklist"),
        K.Field("guests", "Guests", "people"),
    ),
    describe=lambda record, today: "With " + record["details"]["person"],
)


class KindTests(unittest.TestCase):
    def test_every_event_type_has_a_kind_and_unknown_types_fall_back(self):
        self.assertEqual(set(K.EVENT_KINDS), {key for key, _, _ in planning.EVENT_TYPES})
        self.assertEqual(K.event_kind("birthday").name, "Birthday")
        self.assertEqual(K.event_kind("from-a-newer-device").key, "event")
        self.assertEqual(K.ticket_kind("translation").key, "translation")
        self.assertEqual(K.ticket_kind("from-a-newer-device").key, "task")

    def test_clean_details_checks_known_fields_and_keeps_unknown_keys(self):
        details = {
            "person": "  Mum ",
            "born": 1965,
            "day": "2026-12-12",
            "at": "08:10",
            "cost": 1200,
            "link": "https://example.invalid/meet",
            "mode": "train",
            "steps": [{"text": "Pack", "done": True}],
            "guests": ["A", " B "],
            "notes": "",
            "future_key": {"kept": True},
        }
        cleaned = K.clean_details(SAMPLE, details)
        self.assertEqual(cleaned["person"], "Mum")
        self.assertEqual(cleaned["guests"], ["A", "B"])
        self.assertNotIn("notes", cleaned)
        self.assertEqual(cleaned["future_key"], {"kept": True})
        for key, bad in (
            ("born", 1700),
            ("born", "1965"),
            ("day", "12/12/2026"),
            ("at", "8:10"),
            ("cost", -1),
            ("seats", float("nan")),
            ("link", "ftp://x"),
            ("mode", "boat"),
            ("steps", [{"text": "", "done": False}]),
            ("guests", ["x" * 101]),
            ("person", "x" * 501),
        ):
            with self.assertRaises(ValueError, msg=(key, bad)) as caught:
                K.clean_details(SAMPLE, {key: bad})
            self.assertIn(SAMPLE.field(key).label, str(caught.exception))

    def test_summary_tolerates_unexpected_details(self):
        self.assertEqual(K.summary(SAMPLE, {"details": {"person": "Mum"}}, "2026-12-03"), "With Mum")
        self.assertEqual(K.summary(SAMPLE, {"details": {}}, "2026-12-03"), "")
        self.assertEqual(K.summary(K.event_kind("event"), {"details": {}}, "2026-12-03"), "")

    def test_unknown_field_type_is_refused(self):
        with self.assertRaises(ValueError):
            K.Field("x", "X", "colour")


class DetailsFormTests(unittest.TestCase):
    def test_form_round_trips_values_and_keeps_unknown_keys(self):
        original = {
            "person": "Mum",
            "born": 1965,
            "mode": "plane",
            "steps": [{"text": "Pack", "done": True}],
            "guests": ["A", "B"],
            "future_key": 3,
        }
        form = DetailsForm(SAMPLE, original)
        self.assertEqual(len(form.editors), len(SAMPLE.fields))
        self.assertEqual(form.values(), original)
        form.editors["cost"].setText("1,500")
        form.editors["day"].setText("2026-12-20")
        form.editors["steps"].setPlainText("Pack\nBuy tickets")
        form.editors["mode"].setCurrentIndex(0)
        form.editors["person"].setText("")
        values = form.values()
        self.assertEqual(values["cost"], 1500)
        self.assertEqual(values["day"], "2026-12-20")
        self.assertEqual(
            values["steps"], [{"text": "Pack", "done": True}, {"text": "Buy tickets", "done": False}]
        )
        self.assertNotIn("mode", values)
        self.assertNotIn("person", values)
        self.assertEqual(values["future_key"], 3)

    def test_invalid_values_name_the_field(self):
        form = DetailsForm(SAMPLE)
        form.editors["at"].setText("25:00")
        with self.assertRaisesRegex(ValueError, "Time"):
            form.values()

    def test_editor_types(self):
        form = DetailsForm(SAMPLE)
        self.assertIsInstance(form.editors["notes"], QPlainTextEdit)
        self.assertIsInstance(form.editors["mode"], QComboBox)
        self.assertIsInstance(form.editors["person"], QLineEdit)
        self.assertEqual(form.editors["born"].accessibleName(), "Birth year")
        seen = []
        form.changed.connect(lambda: seen.append(1))
        form.editors["person"].setText("x")
        self.assertTrue(seen)


if __name__ == "__main__":
    unittest.main()
