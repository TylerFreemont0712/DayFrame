"""The live Markdown editor for Knowledge notes (D-124).

One pane: headings, emphasis, code, lists, checkboxes, quotes, links and #tags are styled as
they are typed, and the text stays plain Markdown. Ctrl+click follows a link ([[note]],
a ticket key, a date, a person's or project's name, a web address); a click on a checkbox
ticks it; typing [[ offers note titles. The text saves itself a moment after typing stops,
when the editor loses focus and when it is hidden (the page is rebuilt or left), through the
save callback the window passes in.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from PySide6.QtCore import QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFrameFormat,
    QTextTable,
)
from PySide6.QtWidgets import QCompleter, QPlainTextEdit, QTextBrowser

from ...core import knowledge as KN
from .. import theme
from ..labels import label_color

SAVE_AFTER_MS = 1200
HEADING_SCALE = {1: 1.45, 2: 1.25, 3: 1.12, 4: 1.05, 5: 1.0, 6: 1.0}
URL = re.compile(r"https?://[^\s)>\]]+")
MD_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
ITALIC = re.compile(r"(?<![*_\w])([*_])(?=\S)(.+?)(?<=\S)\1(?![*_\w])")
CODE = re.compile(r"`[^`\n]+`")
STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
LIST = re.compile(r"^(\s*)([-*+]|\d+[.)])\s")
CHECKBOX = re.compile(r"^(\s*[-*+]\s)\[([ xX])\]\s")
FENCED = 1


def _format(color=None, bold=False, italic=False, underline=False, scale=None, mono=False, strike=False):
    fmt = QTextCharFormat()
    if color:
        fmt.setForeground(QColor(color))
    if bold:
        fmt.setFontWeight(QFont.Bold)
    if italic:
        fmt.setFontItalic(True)
    if underline:
        fmt.setFontUnderline(True)
    if strike:
        fmt.setFontStrikeOut(True)
    if scale:
        fmt.setProperty(QTextCharFormat.FontSizeAdjustment, 0)
        fmt.setFontPointSize(max(6.0, theme_point_size() * scale))
    if mono:
        fmt.setFontFamilies([theme.CURRENT.get("mono", "Consolas")])
    return fmt


def theme_point_size():
    return 9.0 * float(theme.CURRENT.get("scale", 0.9)) / 0.9


class MarkdownHighlighter(QSyntaxHighlighter):
    """Markdown styled as it is typed; names is a compiled pattern of people and project names
    that link themselves, or None."""

    def __init__(self, document, names=None):
        super().__init__(document)
        self.names = names
        c = theme.CURRENT
        self.styles = {
            "mark": _format(c["muted"]),
            "bold": _format(bold=True),
            "italic": _format(italic=True),
            "code": _format(c["warning"], mono=True),
            "strike": _format(c["muted"], strike=True),
            "link": _format(c["accent"], underline=True),
            "quote": _format(c["muted"], italic=True),
            "done": _format(c["muted"], strike=True),
            "box": _format(c["accent"], bold=True, mono=True),
            "bullet": _format(c["accent"], bold=True),
        }

    def highlightBlock(self, text):
        c = theme.CURRENT
        previous = self.previousBlockState()
        if text.lstrip().startswith(("```", "~~~")):
            self.setFormat(0, len(text), self.styles["code"])
            self.setCurrentBlockState(0 if previous == FENCED else FENCED)
            return
        if previous == FENCED:
            self.setFormat(0, len(text), self.styles["code"])
            self.setCurrentBlockState(FENCED)
            return
        self.setCurrentBlockState(0)
        heading = KN.HEADING.match(text)
        if heading:
            level = len(heading.group(1))
            self.setFormat(0, len(text), _format(c["heading_text"], bold=True, scale=HEADING_SCALE[level]))
            self.setFormat(0, len(heading.group(1)), self.styles["mark"])
            return
        if text.lstrip().startswith(">"):
            self.setFormat(0, len(text), self.styles["quote"])
        box = CHECKBOX.match(text)
        if box:
            start = len(box.group(1))
            self.setFormat(start, 3, self.styles["box"])
            if box.group(2) in "xX":
                self.setFormat(start + 4, len(text) - start - 4, self.styles["done"])
        else:
            bullet = LIST.match(text)
            if bullet:
                self.setFormat(len(bullet.group(1)), len(bullet.group(2)), self.styles["bullet"])
        for pattern, style in ((BOLD, "bold"), (ITALIC, "italic"), (STRIKE, "strike")):
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), self.styles[style])
                self.setFormat(m.start(), len(m.group(1)) if style != "strike" else 2, self.styles["mark"])
                self.setFormat(
                    m.end() - (len(m.group(1)) if style != "strike" else 2), 2, self.styles["mark"]
                )
        for m in CODE.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), self.styles["code"])
        for start, end, _kind, _target in links_in_line(text, self.names):
            self.setFormat(start, end - start, self.styles["link"])
        for m in KN.TAG.finditer(text):
            if m.group(1).isdigit():
                continue
            color = label_color(m.group(1))
            self.setFormat(m.start(), m.end() - m.start(), _format(color, bold=True))


def links_in_line(text, names=None):
    """[(start, end, kind, target)] for the links in one line of a note: note links, web links,
    ticket keys, dates and the names in names. kind is "note", "file" (a file kept with the note),
    "url", "key", "date" or "name"."""
    found = []
    taken = []

    def add(start, end, kind, target):
        if any(start < b and end > a for a, b in taken):
            return
        taken.append((start, end))
        found.append((start, end, kind, target))

    for m in KN.WIKILINK.finditer(text):
        add(m.start(), m.end(), "note", m.group(1).strip())
    for m in MD_LINK.finditer(text):
        target = m.group(2)
        kind = (
            "note"
            if target.startswith("note:")
            else "file"
            if target.startswith("file:")
            else "url"
            if target.startswith(("http://", "https://"))
            else ""
        )
        if kind:
            add(m.start(), m.end(), kind, unquote(target[5:]) if kind in ("note", "file") else target)
    for m in URL.finditer(text):
        add(m.start(), m.end(), "url", m.group(0))
    for m in KN.TICKET_KEY.finditer(text):
        add(m.start(), m.end(), "key", m.group(0))
    for m in KN.DATE_TEXT.finditer(text):
        add(m.start(1), m.end(1), "date", m.group(1))
    if names is not None:
        for m in names.finditer(text):
            add(m.start(), m.end(), "name", m.group(0))
    return sorted(found)


def names_pattern(names):
    """A pattern matching any of names as whole words (longest first), or None."""
    names = sorted({n for n in names if n and len(n) > 2}, key=len, reverse=True)[:400]
    if not names:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w])", re.IGNORECASE)


class NoteEditor(QPlainTextEdit):
    """A note's own text. save(text) is called when the text should be stored; open_link(kind,
    target) when a link is followed; titles() gives the note titles [[ offers."""

    saved = Signal(str)

    def __init__(
        self,
        text="",
        save=None,
        open_link=None,
        titles=None,
        names=None,
        grow=False,
        parent=None,
        paste_image=None,
    ):
        super().__init__(parent)
        # paste_image(QImage) keeps a pasted picture and returns the Markdown to insert, or None.
        self.paste_image = paste_image
        self.setObjectName("noteEditor")
        self.setAccessibleName("Your notes")
        self.save_callback = save
        self.open_link = open_link
        self.titles = titles or (lambda: [])
        self.grow = grow
        self.setTabChangesFocus(False)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setPlainText(text)
        self.stored = text
        self.highlighter = MarkdownHighlighter(self.document(), names)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(SAVE_AFTER_MS)
        self.timer.timeout.connect(self.flush)
        self.textChanged.connect(self._changed)
        self.completer = QCompleter(self)
        self.completer.setModel(QStringListModel([], self.completer))
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setWidget(self)
        self.completer.activated.connect(self._complete)
        self.setMouseTracking(True)
        if grow:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.document().documentLayout().documentSizeChanged.connect(lambda _size: self._fit())
            QTimer.singleShot(0, self._fit)

    # Saving -------------------------------------------------------------------------------------

    def pending(self):
        return self.toPlainText() != self.stored

    def _changed(self):
        self.timer.start()
        self._offer_titles()

    def flush(self):
        """Store the text now if it changed since it was last stored."""
        self.timer.stop()
        text = self.toPlainText()
        if text == self.stored:
            return True
        ok = self.save_callback(text) if self.save_callback else True
        if ok:
            self.stored = text
            self.saved.emit(text)
        return ok

    def focusOutEvent(self, event):
        if not (self.completer.popup() and self.completer.popup().isVisible()):
            self.flush()
        super().focusOutEvent(event)

    def hideEvent(self, event):
        self.flush()
        super().hideEvent(event)

    # Height -------------------------------------------------------------------------------------

    def _fit(self):
        if not self.grow:
            return
        lines = max(4, int(self.document().size().height()) + 1)
        height = int(lines * self.fontMetrics().lineSpacing() + 2 * self.frameWidth() + 12)
        self.setFixedHeight(min(height, 2000))

    # Links and checkboxes -----------------------------------------------------------------------

    def link_at(self, position):
        cursor = self.cursorForPosition(position)
        block = cursor.block()
        column = cursor.positionInBlock()
        for start, end, kind, target in links_in_line(block.text(), self.highlighter.names):
            if start <= column <= end:
                return kind, target
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and not event.modifiers():
            cursor = self.cursorForPosition(event.position().toPoint())
            block = cursor.block()
            box = CHECKBOX.match(block.text())
            if box:
                start = len(box.group(1))
                if start <= cursor.positionInBlock() <= start + 3:
                    edit = QTextCursor(block)
                    edit.setPosition(block.position() + start + 1)
                    edit.setPosition(block.position() + start + 2, QTextCursor.KeepAnchor)
                    edit.insertText(" " if box.group(2) in "xX" else "x")
                    return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and event.modifiers() & Qt.ControlModifier and self.open_link:
            found = self.link_at(event.position().toPoint())
            if found:
                self.flush()
                kind, target = found
                QTimer.singleShot(0, lambda: self.open_link(kind, target))
                return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        over = bool(event.modifiers() & Qt.ControlModifier) and self.link_at(event.position().toPoint())
        self.viewport().setCursor(Qt.PointingHandCursor if over else Qt.IBeamCursor)
        super().mouseMoveEvent(event)

    # [[ completion ------------------------------------------------------------------------------

    def _typed_link(self):
        cursor = self.textCursor()
        before = cursor.block().text()[: cursor.positionInBlock()]
        found = re.search(r"\[\[([^\]\[\n]*)$", before)
        return found.group(1) if found else None

    def _offer_titles(self):
        prefix = self._typed_link()
        popup = self.completer.popup()
        if prefix is None:
            popup.hide()
            return
        model = self.completer.model()
        if not model.stringList():
            model.setStringList(sorted(set(self.titles()), key=str.casefold))
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() == 0:
            popup.hide()
            return
        rect = self.cursorRect()
        rect.setWidth(max(240, popup.sizeHintForColumn(0) + 24))
        self.completer.complete(rect)

    def _complete(self, title):
        prefix = self._typed_link()
        if prefix is None:
            return
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, len(prefix))
        after = cursor.block().text()[cursor.positionInBlock() + len(prefix) :]
        cursor.insertText(title + ("" if after.startswith("]]") else "]]"))
        self.setTextCursor(cursor)

    def canInsertFromMimeData(self, source):
        return (source.hasImage() and self.paste_image is not None) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasImage() and self.paste_image is not None:
            markdown = self.paste_image(source.imageData())
            if markdown:
                self.textCursor().insertText(markdown)
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event):
        popup = self.completer.popup()
        if popup.isVisible() and event.key() in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Tab, Qt.Key_Escape):
            event.ignore()
            if event.key() == Qt.Key_Escape:
                popup.hide()
            return
        super().keyPressEvent(event)


class NoteText(QTextBrowser):
    """The part of a note DayFrame writes, shown as Markdown at its full height so it scrolls
    with the owner's text below it. Links are reported through open_url(QUrl)."""

    def __init__(self, markdown="", open_url=None, parent=None):
        super().__init__(parent)
        self.setObjectName("noteView")
        self.setAccessibleName("What DayFrame knows")
        self.setOpenLinks(False)
        self.setFrameShape(QTextBrowser.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMarkdown(markdown)
        if open_url:
            self.anchorClicked.connect(lambda url: QTimer.singleShot(0, lambda: open_url(url)))
        self.document().documentLayout().documentSizeChanged.connect(lambda _size: self._fit())

    def _fit(self):
        self.document().setTextWidth(self.viewport().width())
        height = int(self.document().size().height() + 2 * self.frameWidth() + 4)
        if height != self.height():
            self.setFixedHeight(min(max(height, 24), 20000))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()


def reading_markdown(text, resolve=None):
    """The owner's text ready for the read view: [[links]] that resolve(title) finds become
    note: links, the others plain text. Fenced code is left alone."""
    out = []
    fenced = False
    for line in (text or "").split("\n"):
        if KN.FENCE.match(line):
            fenced = not fenced
        if not fenced:

            def link(m):
                target = m.group(1).strip()
                shown = (m.group(2) or target).strip()
                note_id = resolve(target) if resolve else None
                return KN.note_link(note_id, shown) if note_id else shown

            line = KN.WIKILINK.sub(link, line)
        out.append(line)
    return "\n".join(out)


class NoteReader(NoteText):
    """The owner's text rendered for reading: headings, tables, task lists, quotes, code and the
    pictures kept with the note (![name](file:<id>), loaded through picture(file_id) -> path)."""

    def __init__(self, markdown="", open_url=None, picture=None, parent=None):
        self.picture = picture
        self._pictures = {}
        super().__init__("", open_url, parent)
        self.setObjectName("noteReader")
        self.setAccessibleName("Your notes, read view")
        self.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.document().setMarkdown(markdown, QTextDocument.MarkdownDialectGitHub)
        self._style_tables()

    def _style_tables(self):
        # Markdown tables come in without borders, which makes wide tables hard to read.
        line = self.palette().mid().color()
        for frame in self.document().rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                fmt = frame.format()
                fmt.setBorder(1)
                fmt.setBorderStyle(QTextFrameFormat.BorderStyle_Solid)
                fmt.setBorderBrush(QBrush(line))
                fmt.setCellPadding(4)
                fmt.setCellSpacing(0)
                fmt.setBorderCollapse(True)
                frame.setFormat(fmt)

    def loadResource(self, kind, url):
        if kind == QTextDocument.ImageResource and url.scheme() == "file" and "/" not in url.path():
            file_id = url.path()
            if file_id not in self._pictures:
                image = QImage()
                path = self.picture(file_id) if self.picture else None
                if path:
                    image.load(str(path))
                width = max(200, self.viewport().width() - 16)
                if not image.isNull() and image.width() > width:
                    image = image.scaledToWidth(width, Qt.SmoothTransformation)
                self._pictures[file_id] = image
            return self._pictures[file_id]
        return super().loadResource(kind, url)
