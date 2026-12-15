"""The list of files attached to a ticket or event: drop files in, drag them out, open them.

The list reads `window.data["file"]` and calls window methods (FilesMixin in
ui/window/files.py) for every action, so all writes go through `window.execute`.
"""

from __future__ import annotations

from PySide6.QtCore import QMimeData, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDrag, QPainter
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem, QMenu

from ...core import domain as D
from ..theme import icon

ROLE_NAMES = {
    "source": "Source",
    "reference": "Reference",
    "glossary": "Glossary",
    "output": "Output",
    "delivered": "Delivered",
    "receipt": "Receipt",
    "other": "Other",
}
GLYPHS = (
    (("pdf",), "file-pdf"),
    (("doc", "docx", "docm", "dotx", "odt", "rtf"), "file-word"),
    (("xls", "xlsx", "xlsm", "csv", "tsv", "ods"), "file-excel"),
    (("ppt", "pptx", "pptm", "odp"), "file-powerpoint"),
    (("png", "jpg", "jpeg", "gif", "bmp", "webp", "tif", "tiff", "svg", "heic"), "file-image"),
    (("zip", "7z", "rar", "gz", "tar"), "file-archive"),
    (("mp3", "wav", "m4a", "flac", "ogg"), "file-audio"),
    (("mp4", "mov", "mkv", "avi", "webm"), "file-video"),
    (
        ("py", "js", "ts", "json", "xml", "html", "htm", "css", "po", "xliff", "xlf", "yaml", "yml"),
        "file-code",
    ),
    (("txt", "md", "srt", "vtt", "log"), "file-alt"),
)


def file_glyph(name):
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return next((glyph for extensions, glyph in GLYPHS if extension in extensions), "file")


def file_size(size):
    size = int(size)
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if size >= step:
            return "%.1f %s" % (size / step, unit)
    return "%d bytes" % size


def owner_files(snapshot, owner_kind, owner_id):
    return sorted(
        (
            f
            for f in snapshot.get("file", [])
            if f["owner_kind"] == owner_kind and f["owner_id"] == owner_id and not f["archived"]
        ),
        key=lambda f: (-f["created_at"], f["name"].casefold()),
    )


class FileList(QListWidget):
    """Files of one owner. Drop files from the desktop to attach them; drag items out to copy them."""

    def __init__(self, window, owner_kind, owner_id, device_only=lambda: False):
        super().__init__()
        self.window = window
        self.owner_kind = owner_kind
        self.owner_id = owner_id
        self.device_only = device_only
        self.setAccessibleName("Files")
        self.setIconSize(QSize(16, 16))
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)
        self.itemActivated.connect(lambda item: window.open_file(item.data(Qt.UserRole)))
        for f in owner_files(window.data, owner_kind, owner_id):
            text = f["name"] + "\n" + file_size(f["size"]) + "  ·  " + ROLE_NAMES.get(f["role"], "Other")
            item = QListWidgetItem(icon(file_glyph(f["name"])), text)
            item.setData(Qt.UserRole, f["id"])
            tip = [
                f["name"],
                file_size(f["size"]) + " · " + f["media_type"],
                "Double-click to open; drag out to copy.",
            ]
            if f["device_only"]:
                item.setIcon(icon("lock"))
                tip.insert(1, "Kept on this device only: never synced.")
            item.setToolTip("\n".join(tip))
            self.addItem(item)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        if self.count():
            self.setFixedHeight(min(self.count(), 6) * self.sizeHintForRow(0) + 8)
        else:
            self.setFixedHeight(48)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.count():
            painter = QPainter(self.viewport())
            painter.setPen(self.palette().placeholderText().color())
            painter.drawText(self.viewport().rect(), Qt.AlignCenter, "Drop files here")

    def selected_ids(self):
        return [item.data(Qt.UserRole) for item in self.selectedItems()]

    # Dragging out: the operating system copies the files, as from Explorer. --------------------

    def startDrag(self, actions):
        paths = self.window.file_paths(self.selected_ids())
        if not paths:
            return
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.setPixmap(icon(file_glyph(paths[0].name)).pixmap(24, 24))
        drag.exec(Qt.CopyAction)

    # Dropping in -----------------------------------------------------------------------------

    def local_paths(self, event):
        if event.source() is self or not event.mimeData().hasUrls():
            return []
        return [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and u.toLocalFile()]

    def dragEnterEvent(self, event):
        if self.local_paths(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self.local_paths(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = self.local_paths(event)
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        device_only = self.device_only()
        # Leave the drop handler before any dialog opens or the page is rebuilt.
        QTimer.singleShot(
            0, lambda: self.window.add_files(self.owner_kind, self.owner_id, paths, device_only)
        )

    # Actions ---------------------------------------------------------------------------------

    def menu(self, pos):
        item = self.itemAt(pos)
        if not item:
            return
        if not item.isSelected():
            self.setCurrentItem(item)
        ids = self.selected_ids()
        first = ids[0]
        window = self.window
        m = QMenu(self)
        choices = {
            m.addAction(icon("external-link-alt"), "Open"): lambda: window.open_file(first),
            m.addAction(icon("save"), "Save a copy as…"): lambda: window.save_file_as(first),
            m.addAction(icon("folder-open"), "Show in folder"): lambda: window.show_file_in_folder(first),
        }
        m.addSeparator()
        choices[m.addAction(icon("pen"), "Rename…")] = lambda: window.rename_file(first)
        roles = m.addMenu("Role")
        for role in D.FILE_ROLES:
            choices[roles.addAction(ROLE_NAMES[role])] = lambda r=role: window.set_file_role(ids, r)
        m.addSeparator()
        choices[m.addAction(icon("trash-alt"), "Remove")] = lambda: window.remove_files(ids)
        chosen = m.exec(self.viewport().mapToGlobal(pos))
        if chosen in choices:
            # Most actions rebuild the page, which deletes this list; run them after the menu closes.
            QTimer.singleShot(0, choices[chosen])
