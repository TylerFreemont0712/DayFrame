"""The Assistant's conversation list and find bar.

ConversationList is a popup under the header's conversation button with a search field, the
conversations grouped as Pinned, Today, Yesterday, Previous 7 days and Earlier (each with its
time and size on the device), and Open, Rename, Pin and Delete. FindBar is the Ctrl+F bar over
the transcript. The window does the work (open_chat, rename_assistant_chat, pin_assistant_chat,
delete_assistant_chat, find_in_chat); both are built by ui/window/assistant.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QVBoxLayout,
)

from ..theme import CURRENT, icon
from ..widgets import COUNT_ROLE, CountDelegate, button, label, row
from .thinking import size_text

GROUPS = ("Pinned", "Today", "Yesterday", "Previous 7 days", "Earlier")
# Folder groups are named with this prefix, so they never clash with the date groups.
FOLDER = "Folder · "


def group_of(chat, today):
    """The list group of a conversation, from its last change in the workspace's time zone."""
    if chat.get("pinned"):
        return "Pinned"
    day = chat["day"]
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    if day > today - timedelta(days=7):
        return "Previous 7 days"
    return "Earlier"


def grouped(chats, zone, now_ms, text=""):
    """[(group, [chat, ...])] for the list, newest first in each group, filtered by text.
    Pinned conversations come first, then each folder (by name), then the rest by date."""
    tz = ZoneInfo(zone)
    today = datetime.fromtimestamp(now_ms / 1000, tz).date()
    words = text.casefold().split()
    found = {name: [] for name in GROUPS}
    folders = {}
    for chat in chats:
        haystack = (chat["title"] + " " + chat.get("folder", "")).casefold()
        if words and not all(w in haystack for w in words):
            continue
        chat = {**chat, "day": datetime.fromtimestamp(chat["updated_at"] / 1000, tz).date()}
        if chat.get("folder") and not chat.get("pinned"):
            folders.setdefault(chat["folder"], []).append(chat)
        else:
            found[group_of(chat, today)].append(chat)
    groups = [("Pinned", found["Pinned"])] if found["Pinned"] else []
    groups += [(FOLDER + name, folders[name]) for name in sorted(folders, key=str.casefold)]
    return groups + [(name, found[name]) for name in GROUPS[1:] if found[name]]


def folders_of(chats):
    return sorted({c.get("folder", "") for c in chats if c.get("folder")}, key=str.casefold)


class ConversationList(QFrame):
    def __init__(self, window, chats, current_id, zone, now_ms):
        super().__init__(window, Qt.Popup)
        self.window, self.chats, self.current_id = window, chats, current_id
        self.zone, self.now_ms = zone, now_ms
        self.setObjectName("conversationList")
        self.setFrameShape(QFrame.StyledPanel)
        self.setAccessibleName("Conversations")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search conversations")
        self.search.setAccessibleName("Search conversations")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.fill)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("conversationItems")
        self.list.setAccessibleName("Conversations on this device")
        self.list.itemActivated.connect(lambda _: self.open())
        self.list.itemDoubleClicked.connect(lambda _: self.open())
        self.list.currentItemChanged.connect(lambda *_: self.update_buttons())
        layout.addWidget(self.list, 1)
        self.open_button = button("Open", self.open, "folder-open", True)
        self.rename_button = button("Rename…", self.rename, "pen")
        self.pin_button = button("Pin", self.pin, "thumbtack")
        self.delete_button = button("Delete", self.delete, "trash-alt")
        layout.addWidget(row(self.open_button, self.rename_button, self.pin_button, None, self.delete_button))
        self.note = label("", "muted")
        layout.addWidget(self.note)
        self.resize(460, 420)
        self.fill()
        self.search.setFocus()

    def fill(self, *_):
        self.list.clear()
        groups = grouped(self.chats, self.zone, self.now_ms, self.search.text())
        chosen = first = None
        for name, chats in groups:
            heading = QListWidgetItem(name)
            heading.setFlags(Qt.NoItemFlags)
            heading.setData(Qt.AccessibleTextRole, name + " conversations")
            self.list.addItem(heading)
            for chat in chats:
                when = datetime.fromtimestamp(chat["updated_at"] / 1000, ZoneInfo(self.zone))
                stamp = when.strftime("%H:%M") if name in ("Today", "Yesterday") else when.strftime("%b %d")
                item = QListWidgetItem(
                    "    %s   ·  %s  ·  %s" % (chat["title"], stamp, size_text(chat["size"]))
                )
                item.setData(Qt.UserRole, chat["id"])
                item.setToolTip(chat["title"])
                if chat.get("pinned"):
                    item.setIcon(icon("thumbtack"))
                elif chat.get("mode") == "code":
                    # Coding conversations stand out in the list (D-116).
                    item.setIcon(icon("code", CURRENT["code"]))
                self.list.addItem(item)
                if first is None:
                    first = item
                if chat["id"] == self.current_id:
                    chosen = item
        total = sum(c["size"] for c in self.chats)
        self.note.setText(
            "%d conversations · %s on this device" % (len(self.chats), size_text(total))
            if self.chats
            else "No conversations yet."
        )
        target = chosen if chosen is not None else first
        if target is not None:
            self.list.setCurrentItem(target)
        self.update_buttons()

    def chosen(self):
        item = self.list.currentItem()
        chat_id = item.data(Qt.UserRole) if item is not None else None
        return next((c for c in self.chats if c["id"] == chat_id), None)

    def update_buttons(self):
        chat = self.chosen()
        for made in (self.open_button, self.rename_button, self.pin_button, self.delete_button):
            made.setEnabled(chat is not None)
        self.pin_button.setText("Unpin" if chat and chat.get("pinned") else "Pin")

    def open(self):
        chat = self.chosen()
        if chat:
            self.close()
            self.window.open_chat(chat["id"])

    def rename(self):
        chat = self.chosen()
        if chat:
            self.close()
            self.window.rename_assistant_chat(chat["id"])

    def pin(self):
        chat = self.chosen()
        if chat:
            self.close()
            self.window.pin_assistant_chat(chat["id"], not chat.get("pinned"))

    def delete(self):
        chat = self.chosen()
        if chat:
            self.close()
            self.window.delete_assistant_chat(chat["id"])

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete and self.list.hasFocus():
            self.delete()
            return
        if event.key() in (Qt.Key_Down, Qt.Key_Up) and self.search.hasFocus():
            self.list.setFocus()
            self.list.keyPressEvent(event)
            return
        super().keyPressEvent(event)


class ChatSidebar(QFrame):
    """The Assistant's side pane: New chat, the conversation's mode, a search field and every
    conversation on this device, grouped as Pinned, folders, Today, Yesterday, Previous 7 days
    and Earlier. Right-click (or the Delete key) renames, pins, files in a folder or deletes,
    several at once where it makes sense. The window does the work."""

    def __init__(self, window, chats, current_id, zone, now_ms, mode, modes, search=""):
        super().__init__()
        self.window, self.chats, self.current_id = window, chats, current_id
        self.zone, self.now_ms = zone, now_ms
        self.setObjectName("chatSidebar")
        self.setAccessibleName("Conversations")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(
            row(label("ASSISTANT", "section"), None, button("", window.toggle_context, "angle-double-left"))
        )
        new = button("New chat", window.new_assistant_chat, "plus", True)
        new.setToolTip("Start a new conversation in the chosen mode (Ctrl+Shift+O)")
        layout.addWidget(new)
        layout.addWidget(label("MODE", "muted"))
        self.mode = QComboBox()
        self.mode.setAccessibleName("Assistant mode")
        for key, info in modes.items():
            # No icons: the pane can be narrow, and the name is what matters.
            self.mode.addItem(info["name"], key)
            self.mode.setItemData(self.mode.count() - 1, info["about"], Qt.ToolTipRole)
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
        self.mode.setToolTip(modes.get(mode, {}).get("about", ""))
        self.mode.setMinimumContentsLength(6)
        self.mode.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.mode.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: window.set_chat_mode(self.mode.currentData()))
        )
        layout.addWidget(self.mode)
        layout.addWidget(label("CONVERSATIONS", "muted"))
        self.search = QLineEdit(search)
        self.search.setPlaceholderText("Search conversations")
        self.search.setAccessibleName("Search conversations")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.fill)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("projectTree")
        self.list.setAccessibleName("Conversations on this device")
        self.list.setItemDelegate(CountDelegate(self.list))
        side = self.list.fontMetrics().height()
        self.list.setIconSize(QSize(side, side))
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self.clicked)
        self.list.itemActivated.connect(self.clicked)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)
        QShortcut(QKeySequence.Delete, self.list, self.delete, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence("F2"), self.list, self.rename, context=Qt.WidgetShortcut)
        layout.addWidget(self.list, 1)
        self.note = label("", "muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.fill()

    def fill(self, *_):
        self.list.clear()
        current = None
        for name, chats in grouped(self.chats, self.zone, self.now_ms, self.search.text()):
            heading = QListWidgetItem(name.upper() if not name.startswith(FOLDER) else name[len(FOLDER) :])
            heading.setFlags(Qt.NoItemFlags)
            if name.startswith(FOLDER):
                heading.setIcon(icon("folder"))
            heading.setData(Qt.AccessibleTextRole, name + " conversations")
            self.list.addItem(heading)
            for chat in chats:
                when = datetime.fromtimestamp(chat["updated_at"] / 1000, ZoneInfo(self.zone))
                item = QListWidgetItem(chat["title"])
                item.setData(Qt.UserRole, chat["id"])
                if getattr(self.window, "context", self).width() >= 230:
                    # A wide pane has room for when the conversation was last used.
                    stamp = (
                        when.strftime("%H:%M") if name in ("Today", "Yesterday") else when.strftime("%b %d")
                    )
                    item.setData(COUNT_ROLE, stamp)
                item.setToolTip(
                    chat["title"] + "\n" + when.strftime("%Y-%m-%d %H:%M") + " · " + size_text(chat["size"])
                )
                if chat.get("pinned"):
                    item.setIcon(icon("thumbtack"))
                elif chat.get("mode") == "code":
                    # Coding conversations stand out in the list (D-116).
                    item.setIcon(icon("code", CURRENT["code"]))
                self.list.addItem(item)
                if chat["id"] == self.current_id:
                    current = item
        if current is not None:
            self.list.setCurrentItem(current)
        total = sum(c["size"] for c in self.chats)
        self.note.setText(
            "%d conversations · %s on this device" % (len(self.chats), size_text(total))
            if self.chats
            else "No conversations yet."
        )

    def chosen(self):
        ids = [item.data(Qt.UserRole) for item in self.list.selectedItems() if item.data(Qt.UserRole)]
        return [c for c in self.chats if c["id"] in ids]

    def clicked(self, item):
        chat_id = item.data(Qt.UserRole) if item else None
        if chat_id and len(self.list.selectedItems()) <= 1:
            QTimer.singleShot(0, lambda: self.window.open_chat(chat_id))

    def rename(self):
        picked = self.chosen()
        if len(picked) == 1:
            QTimer.singleShot(0, lambda: self.window.rename_assistant_chat(picked[0]["id"]))

    def delete(self):
        picked = self.chosen()
        if picked:
            QTimer.singleShot(0, lambda: self.window.delete_assistant_chats([c["id"] for c in picked]))

    def move_to(self, folder):
        ids = [c["id"] for c in self.chosen()]
        if folder is None:
            name, ok = QInputDialog.getText(self, "New folder", "Folder name")
            folder = " ".join(name.split())[:60] if ok else ""
            if not folder:
                return
        QTimer.singleShot(0, lambda: self.window.file_assistant_chats(ids, folder))

    def menu(self, pos):
        item = self.list.itemAt(pos)
        if item is None or not item.data(Qt.UserRole):
            return
        if not item.isSelected():
            self.list.setCurrentItem(item)
        picked = self.chosen()
        w = self.window
        menu = QMenu(self.list)
        if len(picked) == 1:
            chat = picked[0]
            menu.addAction(
                icon("folder-open"), "Open", lambda: QTimer.singleShot(0, lambda: w.open_chat(chat["id"]))
            )
            menu.addAction(icon("pen"), "Rename…\tF2", self.rename)
            menu.addAction(
                icon("thumbtack"),
                "Unpin" if chat.get("pinned") else "Pin",
                lambda: QTimer.singleShot(
                    0, lambda: w.pin_assistant_chat(chat["id"], not chat.get("pinned"))
                ),
            )
        move = menu.addMenu(icon("folder"), "Move to folder")
        for folder in folders_of(self.chats):
            move.addAction(icon("folder"), folder, lambda f=folder: self.move_to(f))
        move.addAction(icon("folder-plus"), "New folder…", lambda: self.move_to(None))
        if any(c.get("folder") for c in picked):
            move.addSeparator()
            move.addAction("Take out of the folder", lambda: self.move_to(""))
        menu.addSeparator()
        menu.addAction(
            icon("trash-alt"),
            ("Delete %d conversations" % len(picked) if len(picked) > 1 else "Delete conversation") + "\tDel",
            self.delete,
        )
        menu.exec(self.list.viewport().mapToGlobal(pos))


class FindBar(QFrame):
    """Find in the conversation: Enter or the arrows go to the next or previous place, Esc
    closes. search(text) returns how many places there are; go(step) shows the next one."""

    def __init__(self, text, search, go, close):
        super().__init__()
        self.search_with, self.go, self.close_with = search, go, close
        self.setObjectName("assistantFind")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(6)
        self.field = QLineEdit(text)
        self.field.setPlaceholderText("Find in this conversation, thinking included")
        self.field.setAccessibleName("Find in this conversation")
        self.field.setClearButtonEnabled(True)
        self.field.textChanged.connect(self.changed)
        self.field.returnPressed.connect(self.enter)
        layout.addWidget(self.field, 1)
        self.count = label("", "muted")
        self.count.setObjectName("assistantFindCount")
        layout.addWidget(self.count)
        back = button("", lambda: self.go(-1), "chevron-up")
        back.setAccessibleName("Previous match")
        back.setToolTip("Previous match (Shift+Enter)")
        ahead = button("", lambda: self.go(1), "chevron-down")
        ahead.setAccessibleName("Next match")
        ahead.setToolTip("Next match (Enter)")
        shut = button("", self.close_with, "times")
        shut.setAccessibleName("Close find")
        shut.setToolTip("Close (Esc)")
        for widget in (back, ahead, shut):
            layout.addWidget(widget)

    def changed(self, text):
        self.search_with(text)

    def enter(self):
        shift = QGuiApplication.keyboardModifiers() & Qt.ShiftModifier
        self.go(-1 if shift else 1)

    def show_count(self, index, total, text):
        if not text:
            self.count.setText("")
        elif not total:
            self.count.setText("No matches")
        else:
            self.count.setText("%d of %d" % (index + 1, total))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close_with()
            return
        super().keyPressEvent(event)
