"""Compact native controls and bounded scrolling modal forms."""

from PySide6.QtCore import Qt, QRect, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QFrame,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QScrollArea,
    QComboBox,
    QSizePolicy,
    QDialog,
    QDialogButtonBox,
    QMessageBox,
    QLineEdit,
    QStyle,
    QStyleOptionComboBox,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QListWidget,
    QListWidgetItem,
)
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor
from .theme import CURRENT, icon

COUNT_ROLE = Qt.UserRole + 7


class CountDelegate(QStyledItemDelegate):
    """List rows with the name on the left and a count kept to the right edge, sized from the
    font so rows never overlap whatever the text size."""

    def sizeHint(self, option, index):
        metrics = option.fontMetrics
        return QSize(80, max(22, metrics.height() + 10))

    def paint(self, painter, option, index):
        count = index.data(COUNT_ROLE)
        text = index.data(Qt.DisplayRole) or ""
        plain = QStyleOptionViewItem(option)
        self.initStyleOption(plain, index)
        plain.text = ""
        style = plain.widget.style() if plain.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, plain, painter, plain.widget)
        painter.save()
        rect = option.rect.adjusted(8, 0, -8, 0)
        if not plain.icon.isNull():
            size = plain.decorationSize
            plain.icon.paint(
                painter,
                rect.left(),
                rect.top() + (rect.height() - size.height()) // 2,
                size.width(),
                size.height(),
            )
            rect.setLeft(rect.left() + size.width() + 6)
        metrics = option.fontMetrics
        number = "" if count is None else str(count)
        number_width = metrics.horizontalAdvance(number) + (8 if number else 0)
        selected = bool(option.state & QStyle.State_Selected)
        painter.setPen(QColor(CURRENT["accent"] if selected else CURRENT["text"]))
        painter.drawText(
            rect.adjusted(0, 0, -number_width, 0),
            Qt.AlignVCenter | Qt.AlignLeft,
            metrics.elidedText(text, Qt.ElideRight, max(0, rect.width() - number_width)),
        )
        if number:
            painter.setPen(QColor(CURRENT["muted"]))
            painter.drawText(rect, Qt.AlignVCenter | Qt.AlignRight, number)
        painter.restore()


def counted_list(entries, current=None, name="", grow=False):
    """A list of (key, text, count[, icon]) rows with right-aligned counts. Without grow it is
    exactly as tall as its rows, so short lists never scroll or squeeze."""
    w = QListWidget()
    w.setObjectName("projectTree")
    w.setAccessibleName(name)
    w.setItemDelegate(CountDelegate(w))
    w.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    w.setTextElideMode(Qt.ElideRight)
    for entry in entries:
        key, text, count = entry[:3]
        item = QListWidgetItem(text)
        if len(entry) > 3 and entry[3] is not None:
            item.setIcon(entry[3])
        item.setData(Qt.UserRole, key)
        item.setData(COUNT_ROLE, count)
        item.setToolTip(text + ("" if count is None else " · " + str(count)))
        w.addItem(item)
        if key == current:
            w.setCurrentItem(item)
    if not grow:
        rows = sum(w.sizeHintForRow(i) for i in range(w.count()))
        w.setFixedHeight(rows + 2 * w.frameWidth() + 4)
        w.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return w


def label(text="", kind=None):
    w = QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    if kind:
        w.setObjectName(kind)
    return w


class Toast(QLabel):
    """The status line at the bottom of the window. A message stays for a while and then the
    line clears, so an old message does not read as news."""

    SHOWN_MS = 12000

    def __init__(self, text=""):
        super().__init__(text)
        self.setTextFormat(Qt.PlainText)
        self.setObjectName("muted")
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.clear)

    def setText(self, text):
        super().setText(text)
        if text:
            self.timer.start(self.SHOWN_MS)


class ElidingLabel(QLabel):
    """Keep full text accessible while fitting styled badges/identifiers."""

    def __init__(self, text="", kind=None, parent=None):
        super().__init__(parent)
        self._text_padding = 14 if kind == "badge" else 2
        self.full_text = str(text)
        self.setTextFormat(Qt.PlainText)
        if kind:
            self.setObjectName(kind)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setToolTip(self.full_text)
        self.setAccessibleName(self.full_text)
        self._elide()

    def setText(self, text):
        self.full_text = str(text)
        self.setToolTip(self.full_text)
        self.setAccessibleName(self.full_text)
        self._elide()

    def _elide(self):
        if not hasattr(self, "full_text"):
            return
        QLabel.setText(
            self,
            self.fontMetrics().elidedText(
                self.full_text, Qt.ElideRight, max(0, self.width() - self._text_padding)
            ),
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event):
        super().changeEvent(event)
        self._elide()


def button(text, callback=None, glyph=None, accent=False):
    w = QPushButton(text)
    w.setAutoDefault(False)
    if glyph:
        w.setIcon(icon(glyph))
    if accent:
        w.setObjectName("accent")
    if callback:
        w.clicked.connect(callback)
    return w


class DoubleClickButton(QPushButton):
    """A button whose double click does something of its own, such as opening a ticket's page
    while a single click shows it in the inspector."""

    def __init__(self, text, clicked=None, double_clicked=None):
        super().__init__(text)
        self.setAutoDefault(False)
        self.double_clicked = double_clicked
        if clicked:
            self.clicked.connect(clicked)

    def mouseDoubleClickEvent(self, event):
        if self.double_clicked and event.button() == Qt.LeftButton:
            event.accept()
            # The first click may have rebuilt the page; act once this event is over.
            QTimer.singleShot(0, self.double_clicked)
            return
        super().mouseDoubleClickEvent(event)


def column(parent=None, margins=0, spacing=6):
    w = QWidget(parent)
    l = QVBoxLayout(w)
    l.setContentsMargins(*([margins] * 4))
    l.setSpacing(spacing)
    return w, l


def row(*items):
    w = QWidget()
    l = QHBoxLayout(w)
    l.setContentsMargins(0, 0, 0, 0)
    l.setSpacing(6)
    for item in items:
        if item is None:
            l.addStretch()
        elif isinstance(item, str):
            l.addWidget(label(item))
        else:
            l.addWidget(item)
    return w


def panel(title=None):
    w = QFrame()
    w.setObjectName("panel")
    l = QVBoxLayout(w)
    l.setContentsMargins(10, 8, 10, 8)
    l.setSpacing(6)
    if title:
        l.addWidget(label(title, "section"))
    return w, l


def background_window(widget, margins=10):
    """A page or a block of Home set in its own background window. Under Ukiyo-e the window is
    solid paper with an ink outline, so its contents read against the print; other themes draw
    nothing around it."""
    frame = QFrame()
    frame.setObjectName("pageWindow")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(margins, margins, margins, margins)
    layout.setSpacing(0)
    layout.addWidget(widget)
    return frame


def fixed_row(*blocks, spacing=8):
    """Blocks side by side in fixed proportions, given as (widget, stretch) pairs. There are no
    dividers to drag, so the sizes stay where the page sets them."""
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for widget, stretch in blocks:
        layout.addWidget(widget, stretch)
    return holder


def scroll(w, fit_width=False):
    """A frameless scroll area. fit_width keeps the content to the area's width (no sideways
    scrolling), for narrow panes whose content can shrink."""
    s = QScrollArea()
    s.setWidgetResizable(True)
    s.setWidget(w)
    s.setFrameShape(QFrame.NoFrame)
    if fit_width:
        s.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        w.setMinimumWidth(0)
        w.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return s


class FitButton(QPushButton):
    """A button that keeps its icon and drops its text when the pane is too narrow for it, so
    a row of buttons shrinks with the pane instead of spilling past its edge."""

    def __init__(self, text, callback=None, glyph=None, accent=False):
        super().__init__(text)
        self.full_text = text
        self.setAutoDefault(False)
        if glyph:
            self.setIcon(icon(glyph))
        if accent:
            self.setObjectName("accent")
        if callback:
            self.clicked.connect(callback)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(30)
        self.setToolTip(text)
        self.setAccessibleName(text)

    def full_width(self):
        extra = self.iconSize().width() + 26 if not self.icon().isNull() else 22
        return self.fontMetrics().horizontalAdvance(self.full_text) + extra

    def resizeEvent(self, event):
        super().resizeEvent(event)
        wanted = self.full_text if self.width() >= self.full_width() else ""
        if self.text() != wanted:
            QPushButton.setText(self, wanted)

    def setText(self, text):
        self.full_text = text
        self.setToolTip(text)
        self.setAccessibleName(text)
        QPushButton.setText(self, text if self.width() >= self.full_width() else "")


def fit_button(text, callback=None, glyph=None, accent=False):
    return FitButton(text, callback, glyph, accent)


def combo(items, current=None):
    w = QComboBox()
    for value, display in items:
        w.addItem(display, value)
    if current is not None:
        w.setCurrentIndex(max(0, w.findData(current)))
    return w


def fit_text_width(widget, sample, extra=0, fixed=True):
    """Size a label to its style-sheet font so sample text never clips at any text scale."""
    widget.ensurePolished()
    width = widget.fontMetrics().horizontalAdvance(sample) + extra
    if fixed:
        widget.setFixedWidth(width)
    else:
        widget.setMinimumWidth(width)
    return width


def fit_combo_width(box, extra=6):
    """Fixed width that shows the longest item beside the drop-down arrow.

    The space around the text (padding, borders and the arrow) is measured from the
    style, so the result stays right for every theme, density and text size.
    """
    box.ensurePolished()
    metrics = box.fontMetrics()
    longest = max((metrics.horizontalAdvance(box.itemText(i)) for i in range(box.count())), default=0)
    option = QStyleOptionComboBox()
    box.initStyleOption(option)
    option.rect = QRect(0, 0, 400, max(20, box.sizeHint().height()))
    field = box.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, box)
    width = longest + (400 - field.width()) + extra
    box.setFixedWidth(width)
    return width


def error(parent, exc):
    QMessageBox.warning(parent, "DayFrame", str(exc))


class FormDialog(QDialog):
    """Callers add to layout; finish_form keeps actions outside scroll content."""

    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(460, 280)
        self.setWindowModality(Qt.WindowModal if parent else Qt.ApplicationModal)
        self.setSizeGripEnabled(True)
        self.outer_layout = QVBoxLayout(self)
        self.outer_layout.setContentsMargins(12, 12, 12, 12)
        self.outer_layout.setSpacing(10)
        self.content = QWidget()
        self.layout = QVBoxLayout(self.content)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(8)
        self.layout.setAlignment(Qt.AlignTop)
        self.form_scroll = QScrollArea()
        self.form_scroll.setObjectName("dialogContent")
        self.form_scroll.setFrameShape(QFrame.NoFrame)
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.form_scroll.setWidget(self.content)
        self.outer_layout.addWidget(self.form_scroll, 1)
        self.buttons = None
        self._footer = None

    def finish_form(self):
        if self.buttons:
            return
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.Save).setDefault(True)
        self.buttons.button(QDialogButtonBox.Save).setObjectName("accent")
        self.set_footer(self.buttons)

    def set_footer(self, widget):
        if self._footer:
            self.outer_layout.removeWidget(self._footer)
            self._footer.hide()
            self._footer.deleteLater()
        self._footer = widget
        self.outer_layout.addWidget(widget)

    def available_rect(self):
        screen = self.screen() or QApplication.primaryScreen()
        return screen.availableGeometry().adjusted(16, 16, -16, -16) if screen else QRect(16, 16, 992, 688)

    def fit_to_contents(self):
        self.layout.activate()
        available = self.available_rect()
        self.setMaximumSize(available.size())
        footer = self._footer.sizeHint().height() + 10 if self._footer else 0
        height = min(max(150, self.content.sizeHint().height() + 24 + footer + 4), available.height(), 620)
        self.resize(min(max(360, self.width()), available.width()), height)
        center = self.parentWidget().frameGeometry().center() if self.parentWidget() else available.center()
        position = center - self.rect().center()
        self.move(
            max(available.left(), min(position.x(), available.right() - self.width() + 1)),
            max(available.top(), min(position.y(), available.bottom() - self.height() + 1)),
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_to_contents()
        QTimer.singleShot(0, self.fit_to_contents)


def ask_text(parent, title, prompt, value=""):
    d = FormDialog(parent, title)
    d.resize(430, 170)
    prompt_label = label(prompt)
    prompt_label.setWordWrap(True)
    d.layout.addWidget(prompt_label)
    edit = QLineEdit(value)
    d.layout.addWidget(edit)
    d.finish_form()
    return edit.text().strip() if d.exec() == QDialog.Accepted else None
