"""Work codes drawn like the company timesheet (D-098).

The sheet's look is kept on purpose, whatever the theme: a blue header band over a pink one,
two-line cells with the code centred on top and the name below a dashed line, and white and
light-cyan rows. The Timesheet view, the code picker and the code library all use it.
ui/window/workcodes.py opens these and does the saving; the widgets here only read
window.data and call the window's methods.
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...core import domain as D
from ...core import workcodes as WC
from ..labels import LabelsEditor, label_choices
from ..theme import installed_families
from ..widgets import FormDialog, button, label, row, scroll

# Colours read off the company sheet.
SHEET = {
    "paper": "#ffffff",
    "ink": "#1f2a37",
    "muted": "#5b6b7d",
    "head": "#cfe0f6",
    "head_ink": "#1d4f91",
    "sub": "#fbe3ea",
    "sub_ink": "#8a3050",
    "row": "#ffffff",
    "row_alt": "#e6f8fa",
    "number": "#dbe8fb",
    "weekend": "#f3f5f8",
    "grid": "#a9c1e0",
    "dash": "#9fb3c8",
    "select": "#ffeeb0",
    "missing": "#b42318",
}
NAME = Qt.UserRole
MISSING = Qt.UserRole + 1
BAND = Qt.UserRole + 2
RECORD = Qt.UserRole + 3
NO_CODE = "コード未設定"
# The company sheet is Japanese: these come before the theme's font so kanji and kana use a
# proper Japanese face (Windows first, then Linux).
SHEET_FAMILIES = ("Yu Gothic UI", "Meiryo UI", "Meiryo", "Noto Sans CJK JP", "Noto Sans JP", "IPAexGothic")
MAX_BUTTON_TEXT = 46


def sheet_font(base):
    font = QFont(base)
    installed = installed_families()
    families = [installed[f.casefold()] for f in SHEET_FAMILIES if f.casefold() in installed]
    if families:
        font.setFamilies(families + [base.family()])
    return font


def sheet_style(widget):
    widget.setFont(sheet_font(widget.font()))
    widget.setStyleSheet(
        "QTableWidget{background:%s;color:%s;border:1px solid %s;outline:0;}"
        "QTableWidget QTableCornerButton::section{background:%s;border:0;}"
        % (SHEET["paper"], SHEET["ink"], SHEET["grid"], SHEET["head"])
    )


class SheetDelegate(QStyledItemDelegate):
    """One sheet cell: code over name for the code columns, a centred value elsewhere."""

    def __init__(self, parent, two_line=(), number_column=None, strong=(), left=(), weekend=()):
        super().__init__(parent)
        self.two_line = set(two_line)
        self.number_column = number_column
        self.strong = set(strong)
        self.left = set(left)
        self.weekend = set(weekend)

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width(), option.fontMetrics.height() * 2 + 12)

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        band = index.data(BAND)
        column = index.column()
        if band == "total":
            fill = SHEET["head"]
        elif column == self.number_column:
            fill = SHEET["number"]
        elif column in self.weekend:
            fill = SHEET["weekend"]
        else:
            fill = SHEET["row_alt"] if index.row() % 2 else SHEET["row"]
        if option.state & QStyle.State_Selected and band != "total":
            fill = SHEET["select"]
        painter.fillRect(rect, QColor(fill))
        painter.setPen(QPen(QColor(SHEET["grid"]), 1))
        painter.drawLine(rect.topRight(), rect.bottomRight())
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        font = QFont(option.font)
        font.setBold(band == "total" or column in self.strong)
        painter.setFont(font)
        ink = QColor(SHEET["missing"] if index.data(MISSING) else SHEET["ink"])
        painter.setPen(ink)
        text = str(index.data(Qt.DisplayRole) or "")
        metrics = painter.fontMetrics()
        if column in self.two_line and band != "total":
            half = rect.height() // 2
            top = QRect(rect.left() + 4, rect.top() + 2, rect.width() - 8, half - 2)
            bottom = QRect(rect.left() + 8, rect.top() + half, rect.width() - 14, rect.height() - half - 2)
            painter.drawText(top, Qt.AlignCenter, metrics.elidedText(text, Qt.ElideRight, top.width()))
            painter.setPen(QPen(QColor(SHEET["dash"]), 1, Qt.DashLine))
            painter.drawLine(rect.left() + 4, rect.top() + half, rect.right() - 4, rect.top() + half)
            font.setBold(False)
            painter.setFont(font)
            painter.setPen(ink)
            name = str(index.data(NAME) or "")
            painter.drawText(
                bottom,
                Qt.AlignVCenter | Qt.AlignLeft,
                painter.fontMetrics().elidedText(name, Qt.ElideRight, bottom.width()),
            )
        else:
            align = Qt.AlignLeft if column in self.left else Qt.AlignHCenter
            area = rect.adjusted(8, 0, -8, 0)
            painter.drawText(
                area, align | Qt.AlignVCenter, metrics.elidedText(text, Qt.ElideRight, area.width())
            )
        painter.restore()


class BandHeader(QHeaderView):
    """The sheet's header: a blue band over a pink one. bands holds (top, bottom) per column;
    a column without a bottom line is blue from top to bottom."""

    def __init__(self, bands, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.bands = list(bands)
        self.setSectionsClickable(False)
        self.setHighlightSections(False)
        self.setDefaultAlignment(Qt.AlignCenter)

    def sizeHint(self):
        size = super().sizeHint()
        size.setHeight(self.fontMetrics().height() * 2 + 14)
        return size

    def paintSection(self, painter, rect, index):
        if not rect.isValid():
            return
        painter.save()
        top, bottom = self.bands[index] if index < len(self.bands) else ("", None)
        half = rect.height() // 2
        upper = QRect(rect.left(), rect.top(), rect.width(), half if bottom is not None else rect.height())
        painter.fillRect(upper, QColor(SHEET["head"]))
        font = QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(SHEET["head_ink"]))
        painter.drawText(upper.adjusted(3, 0, -3, 0), Qt.AlignCenter, top)
        if bottom is not None:
            lower = QRect(rect.left(), rect.top() + half, rect.width(), rect.height() - half)
            painter.fillRect(lower, QColor(SHEET["sub"]))
            painter.setPen(QPen(QColor(SHEET["grid"]), 1))
            painter.drawLine(lower.topLeft(), lower.topRight())
            painter.setPen(QColor(SHEET["sub_ink"]))
            painter.drawText(lower.adjusted(3, 0, -3, 0), Qt.AlignCenter, bottom)
        painter.setPen(QPen(QColor(SHEET["grid"]), 1))
        painter.drawLine(rect.topRight(), rect.bottomRight())
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.restore()


def item(text="", name=None, missing=False, band=None, record=None, selectable=True):
    cell = QTableWidgetItem(str(text))
    if name is not None:
        cell.setData(NAME, name)
        cell.setToolTip(str(text) + ("  " + name if name else ""))
    cell.setData(MISSING, missing)
    cell.setData(BAND, band)
    if record is not None:
        cell.setData(RECORD, record)
    if not selectable:
        cell.setFlags(Qt.ItemIsEnabled)
    return cell


def fit_rows(table, extra_rows=0):
    """Let the page scroll instead of the table."""
    height = table.horizontalHeader().sizeHint().height() + 2
    height += sum(table.rowHeight(r) for r in range(table.rowCount()))
    height += extra_rows * table.verticalHeader().defaultSectionSize()
    table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    table.setFixedHeight(height)


# The timesheet -----------------------------------------------------------------------------------


class TimesheetTable(QTableWidget):
    """The week in the company sheet's layout. rows[r] is the sheet row behind table row r."""

    def __init__(self, sheet):
        bands = [("No", None), ("PJCD", "PJ名"), ("業務CD", "業務内容")]
        bands += [(d["date"][5:].replace("-", "/"), d["weekday"]) for d in sheet["days"]]
        bands.append(("合計時間", None))
        weekend = {3 + i for i, d in enumerate(sheet["days"]) if d["weekday"] in ("日", "土")}
        super().__init__(0, len(bands))
        self.setObjectName("timesheet")
        self.setAccessibleName("Timesheet")
        self.setHorizontalHeader(BandHeader(bands, self))
        self.setItemDelegate(
            SheetDelegate(self, two_line=(1, 2), number_column=0, strong=(len(bands) - 1,), weekend=weekend)
        )
        self.verticalHeader().hide()
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        sheet_style(self)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() * 2 + 12)
        header = self.horizontalHeader()
        header.setMinimumSectionSize(30)
        for column, width in enumerate([40, 260, 200] + [58] * 7 + [78]):
            header.resizeSection(column, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        self.rows = list(sheet["rows"])
        for sheet_row in self.rows:
            r = self.rowCount()
            self.insertRow(r)
            pj, task = sheet_row["pj"], sheet_row["task"]
            self.setItem(r, 0, item(sheet_row["number"]))
            self.setItem(r, 1, item(pj["code"] if pj else NO_CODE, pj["name"] if pj else "", not pj))
            self.setItem(
                r, 2, item(task["code"] if task else NO_CODE, task["name"] if task else "", not task)
            )
            for i, hours in enumerate(sheet_row["hours"]):
                cell = item(WC.hours_text(hours))
                if sheet_row.get("fill") and sheet["fill"][i]:
                    cell.setToolTip("What is left of the day's %.1f h" % sheet["fill"][i])
                self.setItem(r, 3 + i, cell)
            self.setItem(r, 10, item(WC.hours_text(sheet_row["total"])))
        r = self.rowCount()
        self.insertRow(r)
        self.setItem(r, 0, item("合計時間", band="total", selectable=False))
        self.setSpan(r, 0, 1, 3)
        for i, hours in enumerate(sheet["day_totals"]):
            self.setItem(r, 3 + i, item(WC.hours_text(hours), band="total", selectable=False))
        self.setItem(r, 10, item(WC.hours_text(sheet["total"]) or "0.0", band="total", selectable=False))
        fit_rows(self)

    def selected_rows(self):
        chosen = sorted({i.row() for i in self.selectedIndexes()})
        return [self.rows[r] for r in chosen if r < len(self.rows)]


# Code lists ---------------------------------------------------------------------------------------


def code_matches(code, text):
    text = text.strip().casefold()
    if not text:
        return True
    return any(text in str(code.get(k, "")).casefold() for k in ("code", "name", "work_type", "note")) or any(
        text in name.casefold() for name in code.get("labels") or ()
    )


class CodeTable(QTableWidget):
    """The codes of one type, drawn like the sheet: code over name, 区分, work type, note."""

    def __init__(self, code_type):
        heading = WC.HEADINGS[code_type]
        bands = [heading, ("区分", None), ("Work type", None), ("When to use", None)]
        super().__init__(0, len(bands))
        self.code_type = code_type
        self.ids = []
        self.setObjectName("codeTable")
        self.setAccessibleName(heading[0] + " codes")
        self.setHorizontalHeader(BandHeader(bands, self))
        self.setItemDelegate(SheetDelegate(self, two_line=(0,), left=(2, 3)))
        self.verticalHeader().hide()
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        sheet_style(self)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() * 2 + 12)
        header = self.horizontalHeader()
        for column, width in enumerate((250, 56, 150, 240)):
            header.resizeSection(column, width)
        header.setSectionResizeMode(3, QHeaderView.Stretch)

    def fill(self, codes, default=None):
        """codes in order; default, when given, is a first row such as ("", "Follow the
        defaults", "Default: T100 Translation …")."""
        self.setRowCount(0)
        self.ids = []
        rows = ([default] if default else []) + [
            (
                c["id"],
                c["code"],
                c["name"],
                WC.VARIANT_SHORT[c["variant"]],
                c["work_type"],
                (
                    "Labels: " + ", ".join(c["labels"]) + (" · " if c["note"] else "")
                    if c.get("labels")
                    else ""
                )
                + c["note"]
                + ("  (removed)" if c["archived"] else ""),
            )
            for c in codes
        ]
        for values in rows:
            if len(values) == 3:
                values = (values[0], values[1], values[2], "", "", "")
            code_id, code, name, variant, work, note = values
            r = self.rowCount()
            self.insertRow(r)
            self.ids.append(code_id)
            self.setItem(r, 0, item(code, name))
            self.setItem(r, 1, item(variant))
            self.setItem(r, 2, item(work))
            self.setItem(r, 3, item(note))

    def current_id(self):
        r = self.currentRow()
        return self.ids[r] if 0 <= r < len(self.ids) and self.selectionModel().isRowSelected(r) else None

    def selected_ids(self):
        return [self.ids[r] for r in sorted({i.row() for i in self.selectedIndexes()}) if r < len(self.ids)]

    def select_id(self, code_id):
        if code_id in self.ids:
            self.selectRow(self.ids.index(code_id))


def variant_buttons(current):
    """All · 開発 · なし chips; returns (row widget, group). The group's checkedId is the
    index in WANTED."""
    group = QButtonGroup()
    group.setExclusive(True)
    widgets = []
    for index, (_, text) in enumerate(WANTED):
        chip = QPushButton(text)
        chip.setCheckable(True)
        chip.setAutoDefault(False)
        chip.setChecked(WANTED[index][0] == current)
        group.addButton(chip, index)
        widgets.append(chip)
    return row(*widgets), group


WANTED = (("all", "All"), ("dev", "開発"), ("other", "なし"))


class CodePicker(QDialog):
    """Choose a PJCD or 業務CD from the library, or the default. value holds the chosen id
    ("" for the default) once accepted."""

    def __init__(self, window, code_type, value="", default_text="", allow_default=True, variant=""):
        super().__init__(window)
        self.window = window
        self.code_type = code_type
        self.value = value
        self.default_text = default_text
        self.allow_default = allow_default
        heading = WC.HEADINGS[code_type]
        self.setWindowTitle("Choose a " + heading[0])
        self.setWindowModality(Qt.WindowModal)
        self.resize(720, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        self.search = QLineEdit()
        self.search.setObjectName("codeSearch")
        self.search.setPlaceholderText("Search code, " + heading[1] + ", work type or note")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refill)
        self.search.returnPressed.connect(self.choose)
        top = [self.search]
        self.variants = None
        if code_type == WC.TASK:
            current = WC.all_codes(window.data).get(value)
            if current and current["variant"] not in (variant, ""):
                variant = ""  # show the code already chosen
            chips, self.variants = variant_buttons(variant or "all")
            self.variants.idClicked.connect(lambda _: self.refill())
            top.append(chips)
        layout.addWidget(row(*top))
        self.table = CodeTable(code_type)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.cellDoubleClicked.connect(lambda r, c: self.choose())
        layout.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.choose_button = buttons.addButton("Choose", QDialogButtonBox.AcceptRole)
        self.choose_button.setObjectName("accent")
        buttons.accepted.connect(self.choose)
        buttons.rejected.connect(self.reject)
        layout.addWidget(row(button("Manage codes…", self.manage, "book"), None, buttons))
        self.refill()
        self.table.select_id(value if value or allow_default else None)
        self.search.setFocus()

    def wanted_variant(self):
        if not self.variants:
            return "all"
        return WANTED[max(0, self.variants.checkedId())][0]

    def refill(self):
        wanted = self.wanted_variant()
        codes = [
            c
            for c in WC.codes(self.window.data, self.code_type)
            if code_matches(c, self.search.text()) and (wanted == "all" or c["variant"] in (wanted, ""))
        ]
        default = None
        if self.allow_default and not self.search.text().strip():
            default = ("", "—", self.default_text or "Follow the defaults")
        self.table.fill(codes, default)
        if self.table.rowCount() and self.search.text().strip():
            self.table.selectRow(0)

    def manage(self):
        self.window.open_code_library(self.code_type)
        self.refill()

    def choose(self):
        chosen = self.table.current_id()
        if chosen is None:
            if self.table.rowCount() == 1:
                chosen = self.table.ids[0]
            else:
                return
        self.value = chosen
        self.accept()


def short(text):
    return text if len(text) <= MAX_BUTTON_TEXT else text[: MAX_BUTTON_TEXT - 1] + "…"


class CodeField(QPushButton):
    """A button that shows a chosen code and opens the picker. value is a code id, or "" for
    the default (shown as default_text). variant_of, when given, returns the 開発/なし of the
    PJCD the session books, so the 業務CD picker starts on matching codes. With mixed, it
    starts as "keep as they are" (value None) for sessions whose codes differ."""

    changed = Signal(str)

    def __init__(
        self, window, code_type, value="", default_text="", allow_default=True, variant_of=None, mixed=False
    ):
        super().__init__()
        self.window = window
        self.code_type = code_type
        # None while several sessions with different codes are shown and left as they are.
        self.value = None if mixed else value or ""
        self.default_text = default_text
        self.allow_default = allow_default
        self.variant_of = variant_of
        self.setAutoDefault(False)
        self.setObjectName("codeField")
        self.setAccessibleName(WC.HEADINGS[code_type][0])
        self.setMinimumWidth(240)
        self.clicked.connect(self.pick)
        self.update_text()

    def update_text(self):
        code = WC.all_codes(self.window.data).get(self.value)
        if code:
            text = WC.label(code)
        elif self.value is None:
            text = "Mixed — keep as they are"
        else:
            text = self.default_text or "Not set"
        self.setText(short(text))
        self.setToolTip(text + ("\n" + code["note"] if code and code["note"] else ""))

    def set_default_text(self, text):
        self.default_text = text
        self.update_text()

    def set_value(self, value):
        if value != self.value:
            self.value = value
            self.update_text()
            self.changed.emit(value or "")

    def pick(self):
        picker = CodePicker(
            self.window,
            self.code_type,
            self.value or "",
            self.default_text,
            self.allow_default,
            self.variant_of() if self.variant_of else "",
        )
        if picker.exec() == QDialog.Accepted:
            self.set_value(picker.value)


# Editing the library --------------------------------------------------------------------------------


class CodeEditDialog(FormDialog):
    def __init__(self, window, code_type, code=None):
        heading = WC.HEADINGS[code_type]
        super().__init__(window, ("Edit " if code else "Add a ") + heading[0])
        self.code_type = code_type
        code = code or {}
        form = QFormLayout()
        self.layout.addLayout(form)
        self.code = QLineEdit(code.get("code", ""))
        self.code.setObjectName("codeValue")
        self.code.setPlaceholderText("T100" if code_type == WC.TASK else "P1000")
        self.code.setMaxLength(20)
        form.addRow(heading[0], self.code)
        self.name = QLineEdit(code.get("name", ""))
        self.name.setObjectName("codeName")
        self.name.setPlaceholderText("翻訳" if code_type == WC.TASK else "Project name")
        form.addRow(heading[1], self.name)
        self.variant = QComboBox()
        for value, text in WC.VARIANTS:
            self.variant.addItem(text, value)
        self.variant.setCurrentIndex(max(0, self.variant.findData(code.get("variant", ""))))
        self.variant.setAccessibleName("Classification")
        form.addRow("区分", self.variant)
        self.work = QComboBox()
        self.work.setEditable(True)
        self.work.addItems([""] + WC.work_types(window.data))
        self.work.setCurrentText(code.get("work_type", ""))
        self.work.setAccessibleName("Work type")
        self.work.setToolTip(
            "Codes for the same kind of work, such as a 開発 and a なし Translation code, share a "
            "work type, so DayFrame can pick the right one for the project."
        )
        if code_type == WC.TASK:
            form.addRow("Work type", self.work)
        self.note = QLineEdit(code.get("note", ""))
        self.note.setPlaceholderText("When to use it")
        form.addRow("Note", self.note)
        # Tickets with one of these labels book this code unless they have their own (D-106).
        self.labels = LabelsEditor(", ".join(code.get("labels") or []), label_choices(window.data))
        self.labels.setAccessibleName("Labels that book this code")
        self.labels.setToolTip(
            "Tickets with one of these labels, such as meeting, book this code unless the ticket "
            "or the session has a code of its own."
        )
        form.addRow("Labels", self.labels)
        self.pinned = QCheckBox("Show at the top of the lists")
        self.pinned.setChecked(bool(code.get("pinned")))
        form.addRow("", self.pinned)
        hint = label(
            "開発 codes are for development work; なし codes for other work. "
            "A PJCD's 区分 decides which one a work type books."
            if code_type == WC.TASK
            else "The 区分 says whether work on this PJCD is development (開発) or not (なし).",
            "muted",
        )
        hint.setWordWrap(True)
        self.layout.addWidget(hint)
        self.finish_form()

    def payload(self):
        return {
            "code_type": self.code_type,
            "code": self.code.text().strip(),
            "name": self.name.text().strip(),
            "variant": self.variant.currentData(),
            "work_type": self.work.currentText().strip() if self.code_type == WC.TASK else "",
            "note": self.note.text().strip(),
            "labels": self.labels.labels(),
            "pinned": int(self.pinned.isChecked()),
        }


class CodeLibraryDialog(QDialog):
    """The library: PJCD and 業務CD codes, and which codes projects and General work book.
    Changes save at once through the window (with Undo there)."""

    def __init__(self, window, code_type=WC.TASK):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("Work codes")
        self.setObjectName("codeLibrary")
        self.setWindowModality(Qt.WindowModal)
        self.resize(860, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        intro = label(
            "Sessions book one PJCD and one 業務CD: their own, else the ticket's, a label's, the "
            "ticket kind's or the project's. Projects, labels and defaults sets the project, General work "
            "and label codes. The Timesheet on the Time page adds them up per day.",
            "muted",
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("codeTabs")
        self.pages = {}
        for kind in (WC.PROJECT, WC.TASK):
            self.tabs.addTab(self.code_page(kind), WC.HEADINGS[kind][0] + "  " + WC.HEADINGS[kind][1])
        self.defaults_holder = QWidget()
        self.defaults_layout = QVBoxLayout(self.defaults_holder)
        self.defaults_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs.addTab(self.defaults_holder, "Projects, labels and defaults")
        layout.addWidget(self.tabs, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.reload()
        self.tabs.setCurrentIndex(0 if code_type == WC.PROJECT else 1)

    def code_page(self, code_type):
        page = QWidget()
        layout = QVBoxLayout(page)
        search = QLineEdit()
        search.setPlaceholderText("Search")
        search.setClearButtonEnabled(True)
        removed = QCheckBox("Show removed")
        table = CodeTable(code_type)
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.cellDoubleClicked.connect(lambda r, c: self.edit(code_type))
        self.pages[code_type] = {"search": search, "removed": removed, "table": table}
        search.textChanged.connect(lambda _: self.fill(code_type))
        removed.toggled.connect(lambda _: self.fill(code_type))
        layout.addWidget(
            row(
                search,
                removed,
                button("Add…", lambda: self.add(code_type), "plus", True),
                button("Edit…", lambda: self.edit(code_type), "pen"),
                button("Remove", lambda: self.remove(code_type), "trash-alt"),
                button("Restore", lambda: self.restore(code_type), "undo"),
            )
        )
        layout.addWidget(table, 1)
        return page

    def codes(self, code_type):
        page = self.pages[code_type]
        found = [
            c
            for c in self.window.data.get("workcode", [])
            if c["code_type"] == code_type and (page["removed"].isChecked() or not c["archived"])
        ]
        found.sort(key=lambda c: (c["archived"], not c["pinned"], c["code"].casefold()))
        return [c for c in found if code_matches(c, page["search"].text())]

    def fill(self, code_type):
        page = self.pages[code_type]
        page["table"].fill(self.codes(code_type))
        count = len(WC.codes(self.window.data, code_type))
        self.tabs.setTabText(
            0 if code_type == WC.PROJECT else 1, "%s  %s (%d)" % (*WC.HEADINGS[code_type], count)
        )

    def reload(self):
        for code_type in self.pages:
            self.fill(code_type)
        self.fill_defaults()

    def fill_defaults(self):
        while self.defaults_layout.count():
            widget = self.defaults_layout.takeAt(0).widget()
            if widget:
                widget.deleteLater()
        content = QWidget()
        grid = QGridLayout(content)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.addWidget(label("Books", "section"), 0, 0)
        grid.addWidget(label("PJCD", "section"), 0, 1)
        grid.addWidget(label("Default 業務CD", "section"), 0, 2)
        settings = self.window.data["settings"]
        self.general = (
            CodeField(self.window, WC.PROJECT, settings.get("generalPjCode", ""), "Not set"),
            CodeField(self.window, WC.TASK, settings.get("generalTaskCode", ""), "Not set"),
        )
        self.general[1].variant_of = lambda: self.variant_of(self.general[0].value)
        for field in self.general:
            field.changed.connect(lambda _: self.window.set_general_codes(*(f.value for f in self.general)))
        grid.addWidget(label("General work (no ticket) · this device"), 1, 0)
        grid.addWidget(self.general[0], 1, 1)
        grid.addWidget(self.general[1], 1, 2)
        self.project_fields = {}
        projects = [p for p in self.window.data["project"] if not p["archived"]]
        for line, project in enumerate(sorted(projects, key=lambda p: p["name"].casefold()), 2):
            pj = CodeField(self.window, WC.PROJECT, project.get("pj_code", ""), "Not set")
            task = CodeField(self.window, WC.TASK, project.get("task_code", ""), "Not set")
            task.variant_of = lambda pj=pj: self.variant_of(pj.value)
            for field in (pj, task):
                field.changed.connect(
                    lambda _, p=project["id"], a=pj, b=task: self.window.set_project_codes(
                        p, a.value, b.value
                    )
                )
            self.project_fields[project["id"]] = (pj, task)
            grid.addWidget(label(project["name"]), line, 0)
            grid.addWidget(pj, line, 1)
            grid.addWidget(task, line, 2)
        # Labels (D-106): which codes a ticket with the label books, unless it has its own.
        line = len(projects) + 2
        grid.addWidget(label("Labels", "section"), line, 0)
        grid.addWidget(label("PJCD it books", "section"), line, 1)
        grid.addWidget(label("業務CD it books", "section"), line, 2)
        self.label_fields = {}
        for line, name in enumerate(self.label_names(), line + 1):
            fields = []
            for code_type in (WC.PROJECT, WC.TASK):
                code = WC.label_code(self.window.data, [name], code_type)
                field = CodeField(self.window, code_type, code["id"] if code else "", "Not set")
                field.setAccessibleName(name + " " + WC.HEADINGS[code_type][0])
                field.changed.connect(
                    lambda value, n=name, t=code_type: self.window.set_label_code(n, t, value)
                )
                fields.append(field)
            fields[1].variant_of = lambda f=fields[0]: self.variant_of(f.value)
            self.label_fields[name] = fields
            grid.addWidget(label(name), line, 0)
            grid.addWidget(fields[0], line, 1)
            grid.addWidget(fields[1], line, 2)
        self.new_label = QLineEdit()
        self.new_label.setPlaceholderText("Another label, such as 教育 or review")
        self.new_label.setAccessibleName("Label to give codes")
        self.new_label.returnPressed.connect(self.add_label_row)
        grid.addWidget(self.new_label, line + 1, 0)
        grid.addWidget(label("Press Enter, then choose its codes", "muted"), line + 1, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setRowStretch(line + 2, 1)
        hint = label(
            "A session books its own codes, else its ticket's own, else a label's, else the ticket "
            "kind's (Translation books the Translation code in the PJCD's classification, 開発 or "
            "なし), else the project's. With several labels, the first in alphabetical order wins. "
            "Sessions can always be set by hand on the Timesheet.",
            "muted",
        )
        hint.setWordWrap(True)
        self.defaults_layout.addWidget(hint)
        self.defaults_layout.addWidget(scroll(content), 1)

    def variant_of(self, code_id):
        code = WC.all_codes(self.window.data).get(code_id)
        return code["variant"] if code else ""

    def label_names(self):
        """Labels on tickets, labels codes already name and the Meeting label, in order."""
        data = self.window.data
        names = {t for ticket in data.get("ticket", []) for t in ticket.get("labels", [])}
        names |= {
            t for code in data.get("workcode", []) if not code["archived"] for t in code.get("labels") or ()
        }
        names |= {D.MEETING_LABEL} | set(getattr(self, "extra_labels", ()))
        folded = {}
        for name in sorted(names, key=str.casefold):
            folded.setdefault(name.casefold(), name)
        return list(folded.values())

    def add_label_row(self):
        name = self.new_label.text().strip()
        if name:
            self.extra_labels = [*getattr(self, "extra_labels", []), name]
            self.fill_defaults()
            fields = self.label_fields.get(name) or next(
                (f for n, f in self.label_fields.items() if n.casefold() == name.casefold()), None
            )
            if fields:
                fields[0].setFocus()

    def chosen(self, code_type):
        return self.pages[code_type]["table"].selected_ids()

    def add(self, code_type):
        dialog = CodeEditDialog(self.window, code_type)
        while dialog.exec() == QDialog.Accepted:
            if self.window.save_work_code(dialog.payload()):
                self.reload()
                return True
        return False

    def edit(self, code_type):
        ids = self.chosen(code_type)
        if len(ids) != 1:
            self.window.toast.setText("Choose one code to edit.")
            return False
        code = WC.all_codes(self.window.data)[ids[0]]
        dialog = CodeEditDialog(self.window, code_type, code)
        while dialog.exec() == QDialog.Accepted:
            if self.window.save_work_code({"id": code["id"], **dialog.payload()}):
                self.reload()
                self.pages[code_type]["table"].select_id(code["id"])
                return True
        return False

    def remove(self, code_type):
        ids = self.chosen(code_type)
        if ids and self.window.remove_work_codes(ids):
            self.reload()
            return True
        return False

    def restore(self, code_type):
        ids = self.chosen(code_type)
        if ids and self.window.remove_work_codes(ids, restore=True):
            self.reload()
            return True
        return False
