"""Files attached to tickets and events: adding, opening, copying out, renaming and removing.

The bytes live in the database (Store._add_file). Opening, dragging out and Show in folder use
a copy in the profile's files folder (Store.file_copy); edits to that copy are not saved back.

A ticket's references (D-107) are kept apart from its files: a file or folder on disk by path
(never copied, opened where it is), a note in the vault or a web link, in the ticket's refs.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QToolButton

from ...core import domain as D
from ..code_dialogs import confirm
from ..theme import icon
from ..widgets import ask_text, button, error, label, panel, row

# Opening one of these runs it, so DayFrame asks first.
RUNNABLE = {
    "appx", "bat", "cmd", "com", "cpl", "exe", "hta", "jar", "js", "jse", "lnk", "msc", "msi",
    "msix", "pif", "ps1", "py", "pyw", "reg", "scr", "sh", "vbe", "vbs", "wsf", "wsh",
}  # fmt: skip


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def reference_title(ref):
    """What a reference is called in the list: its own title, else the file, folder or note
    name, else the web address without its scheme."""
    if ref.get("title"):
        return ref["title"]
    target = ref["target"]
    if ref["kind"] == "url":
        parts = urlsplit(target)
        return (parts.netloc + parts.path).rstrip("/") or target
    name = Path(target).name or target
    return name[:-3] if ref["kind"] == "note" and name.lower().endswith(".md") else name


def reference_glyph(ref):
    if ref["kind"] == "url":
        return "globe"
    if ref["kind"] == "note":
        return "book"
    return "folder-open" if Path(ref["target"]).is_dir() else "file"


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
            error(
                self,
                f"These files are larger than the {D.MAX_FILE_BYTES // (1024 * 1024)} MB limit:\n"
                + "\n".join(too_large),
            )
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

    # References (D-107) -----------------------------------------------------------------------

    def ticket_references_panel(self, side, t):
        box, bl = panel("References")
        refs = list(t.get("refs") or [])
        if not refs:
            hint = label("Files and folders on disk, notes and web links this ticket needs.", "muted")
            hint.setWordWrap(True)
            bl.addWidget(hint)
        for index, ref in enumerate(refs):
            link = button(
                reference_title(ref), lambda _=False, r=ref: self.open_reference(r), reference_glyph(ref)
            )
            link.setObjectName("rowTitle")
            missing = ref["kind"] == "path" and not Path(ref["target"]).exists()
            link.setToolTip(ref["target"] + ("\nNot found on this device." if missing else ""))
            link.setAccessibleName("Reference " + reference_title(ref))
            if missing:
                link.setEnabled(False)
            remove = QToolButton()
            remove.setIcon(icon("times"))
            remove.setAutoRaise(True)
            remove.setToolTip("Remove this reference (Ctrl+Z restores it)")
            remove.setAccessibleName("Remove reference " + reference_title(ref))
            remove.clicked.connect(
                lambda _=False, i=index: QTimer.singleShot(0, lambda: self.remove_reference(t, i))
            )
            bl.addWidget(row(link, None, remove))
        add = button("Add", None, "link")
        menu = QMenu(add)
        menu.addAction(
            icon("file"),
            "File on disk…",
            lambda: QTimer.singleShot(0, lambda: self.pick_reference(t, "file")),
        )
        menu.addAction(
            icon("folder-open"),
            "Folder on disk…",
            lambda: QTimer.singleShot(0, lambda: self.pick_reference(t, "folder")),
        )
        menu.addAction(
            icon("brain"), "Note…", lambda: QTimer.singleShot(0, lambda: self.pick_reference(t, "note"))
        )
        menu.addAction(
            icon("globe"), "Web link…", lambda: QTimer.singleShot(0, lambda: self.pick_reference(t, "url"))
        )
        add.setMenu(menu)
        add.setToolTip("Link a file or folder where it is (not copied), a note or a web link")
        bl.addWidget(row(add, None))
        side.addWidget(box)

    def pick_reference(self, t, kind):
        """Ask for a file, folder, note or web address and add it to the ticket's references."""
        if kind == "file":
            paths, _ = QFileDialog.getOpenFileNames(self, "Link files to " + t["title"])
            refs = [{"kind": "path", "target": str(Path(p)), "title": ""} for p in paths]
        elif kind == "folder":
            folder = QFileDialog.getExistingDirectory(self, "Link a folder to " + t["title"])
            refs = [{"kind": "path", "target": str(Path(folder)), "title": ""}] if folder else []
        elif kind == "note":
            brain = self.brain()
            own = D.note_id("ticket", t["id"])
            notes = sorted(
                (
                    h
                    for h in brain.headers.values()
                    if h["id"] != own and h["type"] not in ("weekly", "monthly")
                ),
                key=lambda h: (h["type"] not in ("note", "reference", "person"), -h["updated"]),
            )
            titles = list(dict.fromkeys(h["title"] for h in notes))
            title, ok = QInputDialog.getItem(
                self, "Link a note", "Note in Knowledge (your own notes first)", titles, 0, True
            )
            note_id = brain.resolve(title) if ok and title.strip() else None
            if ok and title.strip() and note_id is None:
                self.toast.setText("There is no note called " + title.strip())
            refs = (
                [{"kind": "note", "target": note_id, "title": brain.headers[note_id]["title"]}]
                if note_id
                else []
            )
        else:
            address = ask_text(self, "Link a web page", "Address, starting with https://")
            if address and "://" not in address:
                address = "https://" + address
            refs = [{"kind": "url", "target": address, "title": ""}] if address else []
        if refs:
            self.add_references(t, refs)

    def add_references(self, t, refs):
        """Add references to a ticket (those it already has are skipped); Ctrl+Z takes them off."""
        before = list((self.find_ticket(t["id"]) or t).get("refs") or [])
        known = {(r["kind"], r["target"]) for r in before}
        added = [r for r in refs if (r["kind"], r["target"]) not in known]
        if not added:
            self.toast.setText("Already linked")
            return False
        if self.execute("ticket.save", {"id": t["id"], "refs": before + added}):
            self.toast.setText("Linked " + plural(len(added), "reference") + " · Ctrl+Z to undo")
            self.undo_action = lambda: self.execute("ticket.save", {"id": t["id"], "refs": before})
            return True
        return False

    def remove_reference(self, t, index):
        before = list((self.find_ticket(t["id"]) or t).get("refs") or [])
        if not 0 <= index < len(before):
            return
        name = reference_title(before[index])
        if self.execute("ticket.save", {"id": t["id"], "refs": before[:index] + before[index + 1 :]}):
            self.toast.setText("Removed " + name + " · Ctrl+Z to undo")
            self.undo_action = lambda: self.execute("ticket.save", {"id": t["id"], "refs": before})

    def open_reference(self, ref):
        """Open a reference where it is: a file or folder on disk, a note on the Knowledge page,
        or a web page in the browser."""
        target = ref["target"]
        if ref["kind"] == "note":
            self.open_note(target)
            return
        if ref["kind"] == "url":
            QDesktopServices.openUrl(QUrl(target))
            return
        path = Path(target)
        if not path.exists():
            self.toast.setText("Not found on this device: " + target)
            return
        if (
            path.is_file()
            and path.suffix.lower().lstrip(".") in RUNNABLE
            and not confirm(
                self,
                "Open file",
                path.name + " is a program or script. Opening it runs it on this computer.",
                action="Run it",
                warning="Only continue if you trust where this file came from.",
            )
        ):
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
