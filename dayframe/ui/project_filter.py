"""The Projects shown drop-down: check boxes for the projects whose tickets the pages show.

A device preference (hiddenProjects) keeps, say, personal tool projects out of Home, the All
tickets board and table on Projects, the Tickets lists and the calendar's deadlines and work
blocks. Choosing such a project by name still shows its tickets.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QMenu, QToolButton

from .theme import icon


class StayOpenMenu(QMenu):
    """A menu whose check boxes toggle without closing it, so several can be changed at once."""

    def mouseReleaseEvent(self, event):
        action = self.activeAction()
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        action = self.activeAction()
        if (
            event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space)
            and action is not None
            and action.isCheckable()
        ):
            action.trigger()
            event.accept()
            return
        super().keyPressEvent(event)


class ProjectFilterButton(QToolButton):
    """Projects shown ▾: check the projects whose tickets the pages show."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setObjectName("projectFilter")
        self.setAccessibleName("Projects shown")
        self.setPopupMode(QToolButton.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.menu_ = StayOpenMenu(self)
        self.menu_.aboutToHide.connect(self.apply)
        self.setMenu(self.menu_)
        self.actions_ = {}
        projects = [p for p in window.data["project"] if not p["archived"]]
        hidden = window.hidden_projects()
        title = self.menu_.addAction("Projects shown")
        title.setEnabled(False)
        for p in projects:
            action = self.menu_.addAction(p["name"])
            action.setCheckable(True)
            action.setChecked(p["id"] not in hidden)
            self.actions_[p["id"]] = action
        self.menu_.addSeparator()
        self.menu_.addAction("Show every project", self.show_all)
        count = sum(1 for p in projects if p["id"] in hidden)
        self.setText("Projects: all" if not count else "Projects: %d hidden" % count)
        self.setIcon(icon("eye-slash" if count else "eye"))
        self.setToolTip(
            "Untick projects to leave their tickets off Today, All tickets, Tickets and the calendar. "
            "Opening a project by name still shows its tickets."
        )

    def chosen(self):
        return [pid for pid, action in self.actions_.items() if not action.isChecked()]

    def show_all(self):
        for action in self.actions_.values():
            action.setChecked(True)

    def apply(self):
        hidden = self.chosen()
        window = self.window
        # The page rebuilds after saving, which deletes this button: wait for the menu to close.
        QTimer.singleShot(0, lambda: window.set_hidden_projects(hidden))
