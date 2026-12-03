"""Remind me: a button with a menu for choosing up to five reminders on an event or deadline."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QMenu, QToolButton

from ..core import domain as D
from ..core import reminders as R
from .theme import icon

HINT = (
    "Reminders appear under the bell and as desktop notifications (Settings > Integrations).\n"
    "All-day events and deadlines remind at the all-day reminder time, 09:00 unless changed."
)


class ReminderPicker(QToolButton):
    """`values` is the list to save: minutes before the start, in the order they were chosen.

    Values another device chose that are not in this menu are kept and shown, so opening and
    saving an item never drops them.
    """

    changed = Signal()

    def __init__(self, values=(), all_day=False):
        super().__init__()
        self.values = list(values)
        self.all_day = all_day
        self.setAccessibleName("Remind me")
        self.setToolTip(HINT)
        self.setPopupMode(QToolButton.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.choices = QMenu(self)
        self.choices.aboutToShow.connect(self.fill)
        self.setMenu(self.choices)
        self.show_values()

    def set_all_day(self, all_day):
        if all_day != self.all_day:
            self.all_day = all_day
            self.show_values()

    def show_values(self):
        names = [R.describe(m, self.all_day) for m in sorted(self.values)]
        text = "Off" if not names else names[0] + (" +%d" % (len(names) - 1) if len(names) > 1 else "")
        self.setText(text)
        self.setIcon(icon("bell" if names else "bell-slash"))
        self.setToolTip((", ".join(names) + "\n\n" if names else "") + HINT)

    def fill(self):
        menu = self.choices
        menu.clear()
        options = dict(R.ALL_DAY_CHOICES if self.all_day else R.CHOICES)
        full = len(self.values) >= D.MAX_REMINDERS
        for minutes in sorted(set(options) | set(self.values)):
            action = menu.addAction(options.get(minutes) or R.describe(minutes, self.all_day))
            action.setCheckable(True)
            action.setChecked(minutes in self.values)
            action.setEnabled(minutes in self.values or not full)
            action.toggled.connect(lambda on, m=minutes: self.toggle(m, on))
        if full:
            menu.addAction("Up to five reminders").setEnabled(False)
        menu.addSeparator()
        menu.addAction("No reminders", self.clear).setEnabled(bool(self.values))

    def toggle(self, minutes, on):
        if on and minutes not in self.values and len(self.values) < D.MAX_REMINDERS:
            self.values.append(minutes)
        elif not on and minutes in self.values:
            self.values.remove(minutes)
        self.show_values()
        self.changed.emit()

    def clear(self):
        self.values = []
        self.show_values()
        self.changed.emit()
