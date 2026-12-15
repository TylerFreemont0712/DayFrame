"""Receipts for 楽楽精算: rules, device-only storage, the page, copying and drag and drop."""

import sqlite3
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

from dayframe.core import domain as D
from dayframe.core import preferences as PREFS
from dayframe.core import receipts as RC
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub

BASE = Path("build/test-data")


def receipt(**fields):
    return {**D.DEFINITIONS["receipt"]["defaults"], "id": uuid.uuid4().hex, **fields}


class ReceiptRuleTests(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(RC.parse_amount("¥1,200"), 1200)
        self.assertEqual(RC.parse_amount(" 1,234.5円 "), 1234.5)
        self.assertIsNone(RC.parse_amount(""))
        for bad in ("abc", "-5", "nan"):
            with self.assertRaises(ValueError, msg=bad):
                RC.parse_amount(bad)
        self.assertEqual(RC.amount_text(13800), "¥13,800")
        self.assertEqual(RC.amount_text(0), "")
        self.assertEqual(RC.amount_text(12.5, symbol=False), "12.50")

    def test_copying(self):
        r = receipt(date="2026-12-03", amount=2480.0, payee="Taxi", invoice_number="T1234567890123")
        self.assertEqual(RC.copy_value(r, "date"), "2026/12/03")
        self.assertEqual(RC.copy_value(r, "date", "-"), "2026-12-03")
        self.assertEqual(RC.copy_value(r, "amount"), "2480")
        self.assertEqual(RC.copy_value(receipt(), "amount"), "")
        self.assertEqual(RC.copy_all(r, ["amount", "payee", "category", "date"]), "2480\tTaxi\t\t2026/12/03")
        self.assertTrue(RC.valid_copy_order(["payee", "date"]))
        for bad in ([], ["date", "date"], ["password"], "date"):
            self.assertFalse(RC.valid_copy_order(bad), bad)

    def test_months_and_filters(self):
        items = [
            receipt(date="2026-11-27", amount=13800, created_at=1),
            receipt(date="2026-12-01", amount=1200, created_at=2),
            receipt(date="2026-12-03", amount=2480, created_at=3, state="submitted"),
            receipt(date="", amount=500, created_at=4),
            receipt(date="2026-12-02", amount=9, archived=1),
        ]
        groups = RC.by_month(RC.visible(items, "all"))
        self.assertEqual(
            [(m, len(rs), total) for m, rs, total in groups],
            [
                ("2026-12", 2, 3680),
                ("2026-11", 1, 13800),
                ("", 1, 500),
            ],
        )
        self.assertEqual(groups[0][1][0]["date"], "2026-12-03")
        self.assertEqual(RC.month_name("2026-12"), "December 2026")
        self.assertEqual(RC.month_name(""), "No date")
        self.assertEqual(len(RC.visible(items)), 3)
        self.assertEqual(len(RC.visible(items, "submitted")), 1)

    def test_invoice_numbers_and_preferences(self):
        self.assertEqual(RC.check_invoice_number(" t1234567890123 "), "T1234567890123")
        for bad in ("T123", "X1234567890123", "T12345678901234", "T１２３４５６７８９０１２３"):
            with self.assertRaises(ValueError, msg=bad):
                RC.check_invoice_number(bad)
        PREFS.validate(
            {
                "receiptsEnabled": True,
                "rakurakuUrl": "https://example.invalid/company/",
                "receiptCategories": ["Travel", "Meals"],
                "receiptCopyOrder": ["amount", "date"],
                "receiptDateSeparator": "-",
            }
        )
        for bad in (
            {"receiptsEnabled": "yes"},
            {"rakurakuUrl": "http://example.invalid"},
            {"rakurakuUrl": "https://a b"},
            {"receiptCategories": ["Travel", "Travel"]},
            {"receiptCategories": [" padded"]},
            {"receiptCopyOrder": []},
            {"receiptDateSeparator": "."},
        ):
            with self.assertRaises(ValueError, msg=bad):
                PREFS.validate(bad)


class ReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")

    def tearDown(self):
        self.s.close()

    def add(self, *names):
        return self.s.command(
            "receipt.add_many", {"files": [{"name": n, "content": n.encode()} for n in names]}
        )

    def outbox(self):
        return self.s.db.execute("SELECT count(*) FROM outbox").fetchone()[0]

    def test_receipts_and_their_files_never_queue_for_sync(self):
        before = self.outbox()
        first, second = self.add("taxi.pdf", "lunch.jpg")
        self.assertEqual((first["state"], first["device_only"]), ("to_submit", 1))
        files = [f for f in self.s.list("file") if f["owner_kind"] == "receipt"]
        self.assertEqual(sorted(f["name"] for f in files), ["lunch.jpg", "taxi.pdf"])
        self.assertTrue(all(f["device_only"] and f["role"] == "receipt" for f in files))
        self.s.command(
            "receipt.save",
            {"id": first["id"], "amount": 2480, "payee": "Taxi", "invoice_number": "T1234567890123"},
        )
        self.assertEqual(self.outbox(), before)
        self.assertEqual(len(self.s.snapshot()["receipt"]), 2)
        self.assertEqual(self.s.workspace_counts()["receipt"], 2)

    def test_rules(self):
        (r,) = self.add("a.pdf")
        project = self.s.command("project.save", {"name": "Trip"})
        self.s.command("receipt.save", {"id": r["id"], "link_kind": "project", "link_id": project["id"]})
        for bad in (
            {"device_only": 0},
            {"state": "paid"},
            {"invoice_number": "T12"},
            {"link_kind": "ticket", "link_id": "missing"},
            {"link_kind": "", "link_id": project["id"]},
            {"link_kind": "file", "link_id": project["id"]},
            {"submitted_on": "2026/12/03"},
            {"amount": -1},
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.s.command("receipt.save", {"id": r["id"], **bad})
        with self.assertRaisesRegex(ValueError, "device only"):
            self.s.command(
                "file.add", {"owner_kind": "receipt", "owner_id": r["id"], "name": "x.pdf", "content": b"x"}
            )
        with self.assertRaisesRegex(ValueError, "never arrive"):
            self.s._save("receipt", {"id": "from-hub"}, queue=False)
        # A failing file leaves no receipt behind.
        with self.assertRaises(ValueError):
            self.s.command(
                "receipt.add_many",
                {"files": [{"name": "ok.pdf", "content": b"1"}, {"name": "", "content": b"2"}]},
            )
        self.assertEqual(len(self.s.list("receipt")), 1)

    def test_v7_migration_adds_receipts_and_clear_workspace_removes_them(self):
        self.add("a.pdf")
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            db.execute("DROP TABLE receipts")
            db.execute("DELETE FROM schema_migrations WHERE version>7")
        self.s = Store(root)
        self.assertTrue(self.s.restore_session())
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.assertEqual(self.s.list("receipt"), [])
        self.add("b.pdf")
        self.s.command("workspace.clear")
        self.assertEqual(self.s.list("receipt"), [])


class ReceiptHubTests(unittest.TestCase):
    def test_hub_refuses_a_receipt(self):
        root = BASE / uuid.uuid4().hex
        hub = Hub(root / "hub", port=0, setup_token="token").start()
        store = Store(root / "a")
        try:
            store.register("owner", "pw")
            sync = Sync(store, False)
            sync.publish({"url": f"http://127.0.0.1:{hub.port}", "password": "pw", "setupToken": "token"})
            (r,) = store.command("receipt.add_many", {"files": [{"name": "r.pdf", "content": b"private"}]})
            self.assertTrue(sync.run()["connected"])
            rows = hub.db.execute("SELECT kind,data FROM entities").fetchall()
            self.assertFalse([row for row in rows if row["kind"] in ("receipt", "file", "file_part")])
            with self.assertRaisesRegex(ValueError, "Device-only"):
                hub.handle(
                    "/push",
                    {
                        "operations": [
                            {
                                "id": str(uuid.uuid4()),
                                "kind": "receipt",
                                "entity_id": r["id"],
                                "base": {},
                                "patch": {"payee": "Taxi"},
                            }
                        ]
                    },
                    {"Authorization": "Bearer " + sync.token},
                )
        finally:
            store.close()
            hub.close()


class ReceiptsPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.s.command("demo.load")
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.settle()
        self.outside = self.root / "outside"
        self.outside.mkdir(parents=True)

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        QThreadPool.globalInstance().waitForDone()
        self.w.close()
        self.w.deleteLater()
        self.w = None
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self):
        from PySide6.QtCore import QThreadPool

        for _ in range(5):
            QThreadPool.globalInstance().waitForDone()
            self.app.processEvents()

    def enable(self, **settings):
        self.w.execute("settings.save", {"receiptsEnabled": True, **settings}, refresh=False)
        self.w.build_shell()
        self.w.refresh()
        self.w.navigate("Receipts")
        self.settle()

    def make(self, name, content=None):
        path = self.outside / name
        path.write_bytes(content if content is not None else name.encode())
        return str(path)

    def receipts(self):
        return [r for r in self.s.list("receipt") if not r["archived"]]

    def test_page_is_off_until_turned_on(self):
        self.assertNotIn("Receipts", self.w.nav)
        self.enable()
        self.assertIn("Receipts", self.w.nav)
        self.assertEqual(self.w.page, "Receipts")
        self.w.execute("settings.save", {"receiptsEnabled": False}, refresh=False)
        self.w.build_shell()
        self.w.refresh()
        self.assertEqual(self.w.page, "Today")

    def test_add_edit_copy_and_submit(self):
        from PySide6.QtGui import QGuiApplication

        self.enable(receiptCopyOrder=["amount", "date", "payee"])
        self.w.add_receipts([self.make("taxi.pdf"), self.make("hotel.pdf")])
        self.settle()
        self.assertEqual(len(self.receipts()), 2)
        self.assertIn(self.w.receipt_id, {r["id"] for r in self.receipts()})
        editor = self.w.receipt_editor
        editor.editors["date"].setText("2026/12/03")
        editor.editors["amount"].setText("¥2,480")
        editor.editors["payee"].setText("Nihon Kotsu")
        editor.editors["invoice_number"].setText("t1234567890123")
        self.assertTrue(self.w.has_draft())
        self.w.copy_receipt_field(editor, "amount")
        self.assertEqual(QGuiApplication.clipboard().text(), "2480")
        self.w.copy_receipt_all()
        self.assertEqual(QGuiApplication.clipboard().text(), "2480\t2026/12/03\tNihon Kotsu")
        receipt_id = self.w.receipt_id
        self.assertTrue(self.w.save_receipt())
        self.settle()
        saved = self.s.read("receipt", receipt_id)
        self.assertEqual(
            (saved["date"], saved["amount"], saved["payee"], saved["invoice_number"]),
            ("2026-12-03", 2480, "Nihon Kotsu", "T1234567890123"),
        )
        self.assertFalse(self.w.has_draft())
        self.w.set_receipt_state([receipt_id], "submitted")
        saved = self.s.read("receipt", receipt_id)
        self.assertEqual(saved["state"], "submitted")
        self.assertEqual(saved["submitted_on"], D.day_key(self.w.data["settings"]["timezone"]))
        # Submitted receipts leave the default "To submit" list.
        self.settle()
        self.assertNotEqual(self.w.receipt_id, receipt_id)
        self.w.undo()
        self.assertEqual(self.s.read("receipt", receipt_id)["state"], "to_submit")
        self.assertEqual(self.s.read("receipt", receipt_id)["submitted_on"], "")

    def test_invalid_details_are_reported_and_unsaved_edits_are_protected(self):
        from PySide6.QtWidgets import QMessageBox
        from dayframe.ui.window import receipts as page

        self.enable()
        self.w.add_receipts([self.make("a.pdf"), self.make("b.pdf")])
        self.settle()
        first = self.w.receipt_id
        other = next(r["id"] for r in self.receipts() if r["id"] != first)
        self.w.receipt_editor.editors["invoice_number"].setText("T12")
        with patch.object(page, "error") as shown:
            self.assertFalse(self.w.save_receipt())
        self.assertIn("13 digits", str(shown.call_args[0][1]))
        self.w.receipt_editor.editors["invoice_number"].setText("")
        self.w.receipt_editor.editors["payee"].setText("Kept")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            self.w.select_receipt(other)
        self.assertEqual(self.w.receipt_id, first)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Save):
            self.w.select_receipt(other)
        self.settle()
        self.assertEqual(self.w.receipt_id, other)
        self.assertEqual(self.s.read("receipt", first)["payee"], "Kept")

    def test_duplicates_are_offered_as_already_stored(self):
        self.enable()
        self.w.add_receipts([self.make("a.pdf", b"same")])
        self.settle()
        again = self.make("copy-of-a.pdf", b"same")
        for choice, expected in ((None, 1), ("skip", 1), ("add", 2)):
            with patch.object(self.w, "ask_duplicates", return_value=choice) as asked:
                self.w.add_receipts([again])
                self.settle()
            self.assertEqual(asked.call_args[0][0], ["copy-of-a.pdf"])
            self.assertEqual(len(self.receipts()), expected, choice)

    def test_drag_out_drop_in_remove_and_open(self):
        from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
        from PySide6.QtGui import QDropEvent
        from dayframe.ui.views import receipts as views
        from dayframe.ui.window import receipts as page

        self.enable()
        data = QMimeData()
        data.setUrls(
            [
                QUrl.fromLocalFile(self.make("scan.pdf", b"%PDF scan")),
                QUrl.fromLocalFile(self.make("photo.jpg")),
            ]
        )
        self.w.receipt_list.dropEvent(
            QDropEvent(QPointF(5, 5), Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier)
        )
        self.settle()
        self.assertEqual(len(self.receipts()), 2)
        listing = self.w.receipt_list
        listing.selectAll()
        with patch.object(views, "QDrag") as drag:
            drag.return_value = MagicMock()
            listing.startDrag(Qt.CopyAction)
        urls = drag.return_value.setMimeData.call_args[0][0].urls()
        contents = sorted(Path(u.toLocalFile()).read_bytes() for u in urls)
        self.assertEqual(contents, [b"%PDF scan", b"photo.jpg"])
        ids = [r["id"] for r in self.receipts()]
        with patch.object(page, "confirm", return_value=True):
            self.w.remove_receipts(ids)
        self.assertEqual(self.receipts(), [])
        self.w.undo()
        self.assertEqual(len(self.receipts()), 2)
        with patch.object(page.QDesktopServices, "openUrl") as opened:
            self.w.open_rakuraku()
            opened.assert_not_called()
            self.assertEqual((self.w.page, self.w.settings_section), ("Settings", "integrations"))
            self.w.execute(
                "settings.save", {"rakurakuUrl": "https://example.invalid/rakuraku/"}, refresh=False
            )
            self.w.open_rakuraku()
            self.assertEqual(opened.call_args[0][0].toString(), "https://example.invalid/rakuraku/")

    def test_settings_panel(self):
        from PySide6.QtCore import Qt

        self.w.settings_section = "integrations"
        self.w.navigate("Settings")
        panel = self.w.settings_panel
        panel.fields["receiptsEnabled"].setChecked(True)
        panel.fields["rakurakuUrl"].setText("https://example.invalid/rk/")
        panel.fields["receiptCategories"].setPlainText("Travel\n\nMeals\nTravel")
        order = panel.receipt_copy_order
        for i in range(order.count()):
            order.item(i).setCheckState(
                Qt.Checked if order.item(i).data(Qt.UserRole) in ("payee", "amount") else Qt.Unchecked
            )
        panel.apply_receipts()
        saved = self.s.settings()
        self.assertEqual(
            (
                saved["receiptsEnabled"],
                saved["rakurakuUrl"],
                saved["receiptCategories"],
                saved["receiptCopyOrder"],
            ),
            (True, "https://example.invalid/rk/", ["Travel", "Meals"], ["amount", "payee"]),
        )
        self.assertIn("Receipts", self.w.nav)


if __name__ == "__main__":
    unittest.main()
