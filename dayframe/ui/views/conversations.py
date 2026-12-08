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

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from ..theme import icon
from ..widgets import button, label, row
from .thinking import size_text

GROUPS = ("Pinned", "Today", "Yesterday", "Previous 7 days", "Earlier")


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
    """[(group, [chat, ...])] for the list, newest first in each group, filtered by text."""
    tz = ZoneInfo(zone)
    today = datetime.fromtimestamp(now_ms / 1000, tz).date()
    words = text.casefold().split()
    found = {name: [] for name in GROUPS}
    for chat in chats:
        if words and not all(w in chat["title"].casefold() for w in words):
            continue
        chat = {**chat, "day": datetime.fromtimestamp(chat["updated_at"] / 1000, tz).date()}
        found[group_of(chat, today)].append(chat)
    return [(name, found[name]) for name in GROUPS if found[name]]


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
