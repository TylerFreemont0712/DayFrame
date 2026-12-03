"""Files attached to tickets and events: adding, opening, copying out, renaming and removing.

The bytes live in the database (Store._add_file). Opening, dragging out and Show in folder use
a copy in the profile's files folder (Store.file_copy); edits to that copy are not saved back.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog

from ...core import domain as D
from ..code_dialogs import confirm
from ..widgets import ask_text, error

# Opening one of these runs it, so DayFrame asks first.
RUNNABLE = {
    "appx", "bat", "cmd", "com", "cpl", "exe", "hta", "jar", "js", "jse", "lnk", "msc", "msi",
    "msix", "pif", "ps1", "py", "pyw", "reg", "scr", "sh", "vbe", "vbs", "wsf", "wsh",
}  # fmt: skip


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


class FilesMixin:
    files_device_only = False

    def find_file(self, file_id):
        return next((f for f in (self.data or {}).get("file", []) if f["id"] == file_id), None)

    # Adding -----------------------------------------------------------------------------------

    def pick_files(self, owner_kind, owner_id, device_only=False):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add files", "", "All files (*)")
        if paths:
            self.add_files(owner_kind, owner_id, paths, device_only)

    def add_files(self, owner_kind, owner_id, paths, device_only=False, role="other"):
        """Read and store files off the GUI thread. One drop is saved together or not at all."""
        if owner_kind == "receipt":
            device_only = True
        paths = [Path(p) for p in paths]
        files = [p for p in paths if p.is_file()]
        skipped = len(paths) - len(files)
        if not files:
            self.toast.setText("Folders cannot be attached. Add the files inside them instead.")
            return
        too_large = [p.name for p in files if p.stat().st_size > D.MAX_FILE_BYTES]
        if too_large:
            error(self, "These files are larger than the 50 MB limit:\n" + "\n".join(too_large))
            return
        self.toast.setText("Adding " + plural(len(files), "file") + "…")

        def work():
            items = [
                {
                    "content": path.read_bytes(),
                    "name": path.name,
                    "owner_kind": owner_kind,
                    "owner_id": owner_id,
                    "role": role,
                    "device_only": bool(device_only),
                }
                for path in files
            ]
            return self.store.command("file.add_many", {"files": items})

        def done(records):
            ids = [r["id"] for r in records]
            self.data = self.store.snapshot()
            self.refresh_page()
            self.tick()
            self.undo_action = lambda: self.save_files(ids, {"archived": 1}, "Files removed")
            message = "Added " + plural(len(ids), "file")
            if device_only:
                message += " (this device only)"
            if skipped:
                message += "; skipped " + plural(skipped, "folder")
            self.toast.setText(message + " · Ctrl+Z to undo")

        self.run_async(work, done)

    # Copies for opening and dragging out --------------------------------------------------------

    def file_paths(self, ids):
        """Local copies of stored files, or [] after showing why one could not be made."""
        try:
            return [self.store.file_copy(file_id) for file_id in ids]
        except Exception as exc:
            error(self, exc)
            return []

    def open_file(self, file_id):
        record = self.find_file(file_id)
        if not record:
            return
        extension = record["name"].rsplit(".", 1)[-1].lower() if "." in record["name"] else ""
        if extension in RUNNABLE and not confirm(
            self,
            "Open file",
            record["name"] + " is a program or script. Opening it runs it on this computer.",
            action="Run it",
            warning="Only continue if you trust where this file came from.",
        ):
            return
        paths = self.file_paths([file_id])
        if paths:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths[0])))
            self.toast.setText("Opened a copy. Changes to it are not saved to DayFrame.")

    def show_file_in_folder(self, file_id):
        paths = self.file_paths([file_id])
        if not paths:
            return
        if sys.platform == "win32":
            # The name is DayFrame's own safe file name, so it never contains a quote.
            subprocess.Popen('explorer /select,"' + str(paths[0]) + '"')
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths[0].parent)))

    def save_file_as(self, file_id):
        record = self.find_file(file_id)
        if not record:
            return
        target, _ = QFileDialog.getSaveFileName(self, "Save a copy", record["name"])
        if not target:
            return
        try:
            Path(target).write_bytes(self.store.read_file(file_id))
        except Exception as exc:
            error(self, exc)
            return
        self.toast.setText("Saved a copy of " + record["name"])

    # Changing ---------------------------------------------------------------------------------

    def save_files(self, ids, changes, message):
        """Apply the same change to several files in one transaction."""
        if self.execute("file.save_many", {"files": [{"id": i, **changes} for i in ids]}):
            self.toast.setText(message)
            return True
        return False

    def rename_file(self, file_id):
        record = self.find_file(file_id)
        if not record:
            return
        name = ask_text(self, "Rename file", "New name for " + record["name"], record["name"])
        if not name or name == record["name"]:
            return
        old_extension = Path(record["name"]).suffix
        if old_extension and not Path(name).suffix:
            name += old_extension
        old_name = record["name"]
        if self.save_files([file_id], {"name": D.safe_file_name(name)}, "File renamed · Ctrl+Z to undo"):
            self.undo_action = lambda: self.save_files([file_id], {"name": old_name}, "Name restored")

    def set_file_role(self, ids, role):
        before = {i: (self.find_file(i) or {}).get("role", "other") for i in ids}
        if self.save_files(ids, {"role": role}, "Role changed · Ctrl+Z to undo"):
            self.undo_action = lambda: self.execute(
                "file.save_many", {"files": [{"id": i, "role": r} for i, r in before.items()]}
            )

    def remove_files(self, ids):
        names = [(self.find_file(i) or {}).get("name", "") for i in ids]
        text = (names[0] if len(ids) == 1 else plural(len(ids), "file")) + " will leave this list."
        if not confirm(self, "Remove files", text + " Ctrl+Z restores it.", action="Remove"):
            return
        if self.save_files(ids, {"archived": 1}, "Removed " + plural(len(ids), "file") + " · Ctrl+Z to undo"):
            self.undo_action = lambda: self.save_files(ids, {"archived": 0}, "Files restored")

    def toggle_files_device_only(self, checked):
        self.files_device_only = bool(checked)
