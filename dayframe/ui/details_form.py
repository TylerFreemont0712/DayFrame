"""A form built from a kind's fields, for the type-specific details of events and tickets."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QDoubleValidator, QIntValidator
from PySide6.QtWidgets import QFormLayout, QLineEdit, QPlainTextEdit, QWidget

from ..core import kinds as K
from .widgets import combo


class DetailsForm(QWidget):
    """Edits the fields of one kind. values() returns the details to save.

    Keys the kind does not know are carried through unchanged, and empty fields are left
    out, so saving never invents or drops data written by another device.
    """

    changed = Signal()

    def __init__(self, kind, details=None, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.original = dict(details or {})
        self.editors = {}
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        for field in kind.fields:
            editor = self.editor(field, self.original.get(field.key))
            editor.setAccessibleName(field.label)
            if field.help:
                editor.setToolTip(field.help)
            self.editors[field.key] = editor
            form.addRow(field.label, editor)

    def editor(self, field, value):
        if field.type in ("long_text", "checklist"):
            w = QPlainTextEdit()
            if field.type == "checklist":
                w.setPlainText("\n".join(item["text"] for item in value or [] if isinstance(item, dict)))
                w.setPlaceholderText("One step per line")
            else:
                w.setPlainText(value if isinstance(value, str) else "")
            w.setFixedHeight(64)
            w.textChanged.connect(self.changed)
            return w
        if field.type == "choice":
            w = combo([("", "—"), *field.choices], value if value is not None else "")
            w.currentIndexChanged.connect(self.changed)
            return w
        w = QLineEdit()
        if field.type == "people":
            w.setText(", ".join(value) if isinstance(value, list) else "")
            w.setPlaceholderText("Names, separated by commas")
        elif value is not None:
            w.setText(str(value))
        placeholders = {"date": "yyyy-mm-dd", "time": "HH:mm", "url": "https://", "year": "yyyy"}
        if field.type in placeholders:
            w.setPlaceholderText(placeholders[field.type])
        if field.type == "year":
            w.setValidator(QIntValidator(1800, 2200, w))
        elif field.type in ("number", "money"):
            validator = QDoubleValidator(w)
            validator.setNotation(QDoubleValidator.StandardNotation)
            if field.type == "money":
                validator.setBottom(0)
            w.setValidator(validator)
        w.textChanged.connect(self.changed)
        return w

    def raw(self, field):
        w = self.editors[field.key]
        if field.type == "choice":
            return w.currentData()
        if field.type == "checklist":
            done = {
                item["text"]: item["done"]
                for item in self.original.get(field.key) or []
                if isinstance(item, dict)
            }
            lines = [line.strip() for line in w.toPlainText().splitlines() if line.strip()]
            return [{"text": line, "done": bool(done.get(line, False))} for line in lines]
        if field.type == "long_text":
            return w.toPlainText()
        text = w.text().strip()
        if field.type == "people":
            return [name.strip() for name in text.split(",") if name.strip()]
        if not text:
            return ""
        if field.type == "year":
            return int(text) if text.isdigit() else text
        if field.type in ("number", "money"):
            try:
                number = float(text.replace(",", ""))
            except ValueError:
                return text
            return int(number) if number.is_integer() else number
        return text

    def values(self):
        """The details to save; raises ValueError naming the first invalid field."""
        result = {k: v for k, v in self.original.items() if not self.kind.field(k)}
        for field in self.kind.fields:
            value = self.raw(field)
            if not K.is_empty(value):
                result[field.key] = K.clean_value(field, value)
        return result
