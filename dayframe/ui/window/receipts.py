"""Receipts page (D-091): keep receipts for 楽楽精算 and get them into its web page by hand.

Receipts and their files are device-only (D-090): no outbox rows, never on the hub. DayFrame
never signs in to, fills in or reads 楽楽精算. It opens the company's address in the browser,
puts text on the clipboard and offers the original files for drag and drop.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QMessageBox, QSplitter

from ...core import domain as D
from ...core import receipts as RC
from ..code_dialogs import confirm
from ..views.files import FileList
from ..views.receipts import ReceiptEditor, ReceiptList
from ..widgets import button, combo, error, fit_combo_width, label, panel, row, scroll

FILTERS = (
    ("to_submit", "To submit"),
    ("submitted", "Submitted"),
    ("reimbursed", "Reimbursed"),
    ("all", "All"),
)
POLICY = (
    "Kept on this device only. DayFrame never signs in to or fills in 楽楽精算: copy the details "
    "and drag the files into it yourself."
)


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


class ReceiptsPage:
    receipt_id = None
    receipt_filter = "to_submit"
    receipt_editor = None

    def find_receipt(self, receipt_id):
        return next((r for r in (self.data or {}).get("receipt", []) if r["id"] == receipt_id), None)

    # Page ------------------------------------------------------------------------------------

    def show_receipts(self):
        settings = self.data["settings"]
        receipts = RC.visible(self.data.get("receipt", []), self.receipt_filter)
        shown = {r["id"] for r in receipts}
        if self.receipt_id not in shown:
            self.receipt_id = receipts[0]["id"] if receipts else None
        status = combo(list(FILTERS), self.receipt_filter)
        status.setAccessibleName("Show receipts")
        status.currentIndexChanged.connect(lambda: self.filter_receipts(status.currentData()))
        open_site = button("Open 楽楽精算", self.open_rakuraku, "external-link-alt")
        open_site.setToolTip(
            settings["rakurakuUrl"] or "Set your company's 楽楽精算 address in Settings > Integrations."
        )
        policy = label(POLICY, "muted")
        policy.setWordWrap(True)
        fit_combo_width(status)
        self.work_layout.addWidget(
            row(
                label("Show", "muted"),
                status,
                None,
                button("Add receipts…", self.pick_receipts, "plus", True),
                open_site,
            )
        )
        self.work_layout.addWidget(policy)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.receipt_list = ReceiptList(self, receipts)
        self.receipt_list.setMinimumWidth(360)
        split.addWidget(self.receipt_list)
        split.addWidget(self.receipt_panel(self.find_receipt(self.receipt_id)))
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        self.work_layout.addWidget(split, 1)

    def receipt_panel(self, receipt):
        self.receipt_editor = None
        box, bl = panel("Receipt")
        box.setMinimumWidth(330)
        if not receipt:
            hint = label(
                "Drop receipt files (PDF, photos) on the list, or choose Add receipts. Each file becomes "
                "a receipt you can fill in, copy from and drag into 楽楽精算.",
                "muted",
            )
            hint.setWordWrap(True)
            bl.addWidget(hint)
            bl.addStretch()
            return box
        editor = ReceiptEditor(self, receipt)
        self.receipt_editor = editor
        bl.addWidget(editor)
        bl.addWidget(label("Files", "section"))
        files = FileList(self, "receipt", receipt["id"], lambda: True)
        bl.addWidget(files)
        bl.addWidget(
            row(
                button("Add files…", lambda: self.pick_files("receipt", receipt["id"], True), "paperclip"),
                None,
            )
        )
        copy_all = button("Copy all", self.copy_receipt_all, "copy")
        names = [RC.COPY_NAMES[k] for k in self.data["settings"]["receiptCopyOrder"] if k in RC.COPY_NAMES]
        copy_all.setToolTip(
            "Copies " + ", ".join(names) + " separated by tabs. Change the order in Settings > Integrations."
        )
        submitted = button(
            "Mark submitted", lambda: self.set_receipt_state([receipt["id"]], "submitted"), "check"
        )
        submitted.setVisible(receipt["state"] == "to_submit")
        bl.addWidget(row(copy_all, submitted, None))
        bl.addWidget(
            row(
                button("Remove", lambda: self.remove_receipts([receipt["id"]]), "trash-alt"),
                None,
                button("Save receipt", self.save_receipt, "save", True),
            )
        )
        bl.addStretch()
        self.draft_reader = editor.dirty
        self.draft_save = self.save_receipt
        return scroll(box)

    def filter_receipts(self, state):
        if state != self.receipt_filter and self.leave_editor():
            self.receipt_filter = state
        self.refresh_page()

    def select_receipt(self, receipt_id):
        if receipt_id == self.receipt_id:
            return
        if self.leave_editor():
            self.receipt_id = receipt_id
        self.refresh_page()

    # Adding ----------------------------------------------------------------------------------

    def pick_receipts(self):
        from PySide6.QtWidgets import QFileDialog

        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add receipts", "", "Receipts (*.pdf *.jpg *.jpeg *.png *.heic *.tif *.tiff);;All files (*)"
        )
        if paths:
            self.add_receipts(paths)

    def ask_duplicates(self, names):
        """ "add", "skip" or None (cancel) for files already stored as receipts."""
        box = QMessageBox(self)
        box.setWindowTitle("Already stored")
        box.setText(
            plural(len(names), "file")
            + " already stored as a receipt:\n\n"
            + "\n".join(names[:10])
            + ("\n…" if len(names) > 10 else "")
        )
        add = box.addButton("Add again", QMessageBox.AcceptRole)
        skip = box.addButton("Skip them", QMessageBox.RejectRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(skip)
        box.exec()
        return "add" if box.clickedButton() is add else "skip" if box.clickedButton() is skip else None

    def add_receipts(self, paths):
        """Each file becomes a receipt. Files are read off the GUI thread and saved together."""
        files = [Path(p) for p in paths if Path(p).is_file()]
        if not files:
            self.toast.setText("Folders cannot be added. Add the receipt files inside them.")
            return
        too_large = [p.name for p in files if p.stat().st_size > D.MAX_FILE_BYTES]
        if too_large:
            error(
                self,
                f"These files are larger than the {D.MAX_FILE_BYTES // (1024 * 1024)} MB limit:\n"
                + "\n".join(too_large),
            )
            return
        self.toast.setText("Reading " + plural(len(files), "receipt") + "…")

        def read():
            return [(path.name, path.read_bytes()) for path in files]

        self.run_async(read, self.store_receipts)

    def store_receipts(self, items):
        active = {r["id"] for r in self.data.get("receipt", []) if not r["archived"]}
        stored = {
            f["sha256"]: f
            for f in self.data.get("file", [])
            if f["owner_kind"] == "receipt" and not f["archived"] and f["owner_id"] in active
        }
        duplicates = [name for name, content in items if hashlib.sha256(content).hexdigest() in stored]
        if duplicates:
            choice = self.ask_duplicates(duplicates)
            if choice is None:
                self.toast.setText("No receipts added")
                return
            if choice == "skip":
                items = [(n, c) for n, c in items if hashlib.sha256(c).hexdigest() not in stored]
                if not items:
                    self.toast.setText("Nothing new to add")
                    return

        def save():
            return self.store.command(
                "receipt.add_many", {"files": [{"name": n, "content": c} for n, c in items]}
            )

        def done(receipts):
            ids = [r["id"] for r in receipts]
            if self.receipt_filter not in ("to_submit", "all"):
                self.receipt_filter = "to_submit"
            if self.page == "Receipts" and self.leave_editor():
                self.receipt_id = ids[0]
            self.data = self.store.snapshot()
            self.refresh_page()
            self.tick()
            self.undo_action = lambda: self.save_receipts(ids, {"archived": 1}, "Receipts removed")
            self.toast.setText("Added " + plural(len(ids), "receipt") + " · Ctrl+Z to undo")

        self.run_async(save, done)

    # Changing --------------------------------------------------------------------------------

    def save_receipts(self, ids, changes, message):
        if self.execute("receipt.save_many", {"receipts": [{"id": i, **changes} for i in ids]}):
            self.toast.setText(message)
            return True
        return False

    def save_receipt(self):
        editor = self.receipt_editor
        if not editor:
            return True
        try:
            changes = editor.payload()
        except ValueError as exc:
            error(self, exc)
            return False
        receipt_id = editor.receipt["id"]
        self.draft_reader = None
        self.draft_save = None
        if changes and not self.execute("receipt.save", {"id": receipt_id, **changes}):
            return False
        if not changes:
            self.refresh_page()
        self.toast.setText("Receipt saved")
        return True

    def set_receipt_state(self, ids, state):
        if not self.leave_editor():
            return
        today = D.day_key(self.data["settings"]["timezone"])
        before = {i: (self.find_receipt(i) or {}) for i in ids}
        items = []
        for i in ids:
            item = {"id": i, "state": state}
            if state == "submitted" and not before[i].get("submitted_on"):
                item["submitted_on"] = today
            items.append(item)
        if self.execute("receipt.save_many", {"receipts": items}):
            self.toast.setText(
                plural(len(ids), "receipt") + " marked " + RC.STATE_NAMES[state].lower() + " · Ctrl+Z to undo"
            )
            self.undo_action = lambda: self.execute(
                "receipt.save_many",
                {
                    "receipts": [
                        {
                            "id": i,
                            "state": r.get("state", "to_submit"),
                            "submitted_on": r.get("submitted_on", ""),
                        }
                        for i, r in before.items()
                    ]
                },
            )

    def remove_receipts(self, ids):
        receipts = [self.find_receipt(i) for i in ids if self.find_receipt(i)]
        if not receipts:
            return
        text = (
            RC.describe(receipts[0]) if len(receipts) == 1 else plural(len(receipts), "receipt")
        ) + " will leave the list."
        if not confirm(self, "Remove receipts", text + " Ctrl+Z restores it.", action="Remove"):
            return
        self.draft_reader = None
        self.draft_save = None
        if self.save_receipts(
            ids, {"archived": 1}, "Removed " + plural(len(ids), "receipt") + " · Ctrl+Z to undo"
        ):
            self.undo_action = lambda: self.save_receipts(ids, {"archived": 0}, "Receipts restored")

    # Getting a receipt into 楽楽精算 ----------------------------------------------------------

    def copy_text(self, text, what):
        QGuiApplication.clipboard().setText(text)
        self.toast.setText(("Copied " + what) if text else "Nothing to copy: " + what + " is empty")

    def copy_receipt_field(self, editor, key):
        separator = self.data["settings"]["receiptDateSeparator"]
        self.copy_text(editor.copy_value(key, separator), RC.COPY_NAMES[key].lower())

    def copy_receipt_all(self):
        editor = self.receipt_editor
        if not editor:
            return
        settings = self.data["settings"]
        keys = settings["receiptCopyOrder"]
        values = [editor.copy_value(key, settings["receiptDateSeparator"]) for key in keys]
        self.copy_text(
            "\t".join(values), "the receipt details (" + ", ".join(RC.COPY_NAMES[k] for k in keys) + ")"
        )

    def open_rakuraku(self):
        url = self.data["settings"]["rakurakuUrl"]
        if not url:
            self.toast.setText("Set your company's 楽楽精算 address in Settings > Integrations first.")
            self.settings_section = "integrations"
            self.navigate("Settings")
            return
        QDesktopServices.openUrl(QUrl(url))
        self.toast.setText("Opened 楽楽精算 in your browser. Sign in there as usual.")
