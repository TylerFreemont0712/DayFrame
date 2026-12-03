"""Dialogs for links between tickets: the relation chosen after a Map link drag, and a
searchable multi-select picker for a ticket's blockers, blocked tickets and related tickets."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialogButtonBox,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QRadioButton,
)
from .widgets import FormDialog, label

# What a Map link drag can create, in the order offered. blocks: the target waits for the
# dragged tickets; blocked_by: they wait for the target.
LINK_CHOICES = ("blocks", "blocked_by", "related", "child", "parent")

PICKERS = {
    "blocked_by": ("Blockers of ", "Tickets that must be done before this one can start."),
    "blocks": ("Blocked by ", "Tickets that wait for this one."),
    "related": ("Related to ", "Related tickets are linked for reference and never block each other."),
}


def link_phrases(sources, target):
    """Each choice in words, for the dragged tickets' keys and the target's key."""
    many = len(sources) > 1
    subject = str(len(sources)) + " tickets" if many else sources[0]
    return {
        "blocks": subject + (" block " if many else " blocks ") + target,
        "blocked_by": subject + (" are blocked by " if many else " is blocked by ") + target,
        "related": subject + (" are related to " if many else " is related to ") + target + " (never blocks)",
        "child": subject + (" become children of " if many else " becomes a child of ") + target,
        "parent": subject + (" become the parent of " if many else " becomes the parent of ") + target,
    }


class LinkChoiceDialog(FormDialog):
    """Confirms a Map link drag and lets the relation be chosen; unavailable maps a choice to why not."""

    def __init__(self, parent, sources, target, unavailable=None, details=""):
        super().__init__(parent, "Link tickets")
        unavailable = unavailable or {}
        if details:
            self.layout.addWidget(label(details, "muted"))
        self.layout.addWidget(label("Choose the link:"))
        self.group = QButtonGroup(self)
        self.options = {}
        for key, text in link_phrases(sources, target).items():
            radio = QRadioButton(text + (" — " + unavailable[key] if key in unavailable else ""))
            radio.setEnabled(key not in unavailable)
            self.group.addButton(radio)
            self.options[key] = radio
            self.layout.addWidget(radio)
        first = next((key for key in LINK_CHOICES if key not in unavailable), None)
        if first:
            self.options[first].setChecked(True)
        self.finish_form()
        link = self.buttons.button(QDialogButtonBox.Save)
        link.setText("Link")
        link.setEnabled(bool(first))

    def choice(self):
        return next((key for key, radio in self.options.items() if radio.isChecked()), None)


class TicketPickerDialog(FormDialog):
    """Ticks a ticket's links of one kind. choices: [(id, text)]; chosen: ids linked now;
    unavailable: ids that would close a dependency cycle, shown greyed out."""

    def __init__(self, parent, ticket_name, kind, choices, chosen, unavailable=()):
        title, hint = PICKERS[kind]
        super().__init__(parent, title + ticket_name)
        self.resize(480, 480)
        self.layout.addWidget(label(hint, "muted"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by key or title")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setMinimumHeight(240)
        for ticket_id, text in choices:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, ticket_id)
            if ticket_id in unavailable and ticket_id not in chosen:
                item.setFlags(Qt.ItemIsUserCheckable)
                item.setToolTip("Would create a dependency cycle.")
            else:
                item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            item.setCheckState(Qt.Checked if ticket_id in chosen else Qt.Unchecked)
            self.list.addItem(item)
        self.list.itemChanged.connect(self.count)
        self.layout.addWidget(self.list, 1)
        self.summary = label("", "muted")
        self.layout.addWidget(self.summary)
        self.finish_form()
        self.count()
        self.search.setFocus()

    def items(self):
        return [self.list.item(i) for i in range(self.list.count())]

    def filter(self, text):
        words = text.casefold().split()
        for item in self.items():
            item.setHidden(not all(word in item.text().casefold() for word in words))

    def chosen_ids(self):
        return [item.data(Qt.UserRole) for item in self.items() if item.checkState() == Qt.Checked]

    def count(self, *_):
        count = len(self.chosen_ids())
        self.summary.setText("None chosen" if not count else str(count) + " chosen")
