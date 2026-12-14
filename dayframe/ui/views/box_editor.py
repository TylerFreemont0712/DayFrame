"""Box mode (D-138): the line in its game text box, broken into lines as the game would break
them (kinsoku for Japanese, word wrap for English). Each line ends in a break marker: a filled
one where the text writes a break, a hollow one where wrapping put it. Drag a marker to move
the break; double-click a filled one to take it out. Lines wider than the box, lines past its
last row and kinsoku breaks are marked as they happen. Each change emits ``changed``.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...translate.preview import box_issues, box_lines, move_break, width
from .sketch import BOX_FONTS, colour

MARGIN = 8
MARKER = 7


class BoxEditor(QWidget):
    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.text, self.columns, self.rows, self.brk = "", 0, 0, "\n"
        self.spans, self.issues = [], []
        self.dragging = None  # line index whose break is being moved
        self.ghost = None  # (line, character offset) the break would move to
        families = set(QFontDatabase.families())
        self.box_font = QFont(next((f for f in BOX_FONTS if f in families), self.font().family()))
        self.box_font.setStyleHint(QFont.Monospace)
        self.box_font.setPixelSize(16)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAccessibleName("Text box: drag a break marker to move the line break")

    def set_text(self, text, columns, rows, brk="\n"):
        self.text, self.columns, self.rows, self.brk = text, int(columns or 0), int(rows or 0), brk
        self.spans = box_lines(text, self.columns, brk)
        self.issues = box_issues(text, self.spans, self.columns, self.rows)
        self.dragging = self.ghost = None
        self.relayout()

    # Geometry ----------------------------------------------------------------------------------

    def unit(self):
        return QFontMetricsF(self.box_font).horizontalAdvance("あ") / 2

    def line_height(self):
        return QFontMetricsF(self.box_font).lineSpacing() * 1.15

    def span_columns(self):
        return self.columns or max((width(self.text[a:b]) for a, b, _h in self.spans), default=10) or 10

    def relayout(self):
        unit, line_h = self.unit(), self.line_height()
        widest = max((width(self.text[a:b]) for a, b, _h in self.spans), default=0)
        columns = max(self.span_columns(), widest)
        shown = max(self.rows or 0, len(self.spans), 1)
        self.setFixedSize(int(columns * unit + 2 * MARGIN + 3 * MARKER), int(shown * line_h + 2 * MARGIN))
        self.update()

    def char_x(self, line, offset):
        """The x where character ``offset`` of the text sits on ``line``."""
        start, end, _hard = self.spans[line]
        return MARGIN + width(self.text[start : max(start, min(offset, end))]) * self.unit()

    def marker_rect(self, line):
        _start, end, _hard = self.spans[line]
        x = self.char_x(line, end) + 2
        y = MARGIN + line * self.line_height()
        return QRectF(x, y + (self.line_height() - 2 * MARKER) / 2, 2 * MARKER, 2 * MARKER)

    def offset_at(self, point):
        """The (line, character offset) nearest ``point``: where a dragged break would land."""
        line = int((point.y() - MARGIN) // self.line_height())
        line = max(0, min(len(self.spans) - 1, line))
        start, end, _hard = self.spans[line]
        best, best_distance = start, None
        for offset in range(start, end + 1):
            distance = abs(self.char_x(line, offset) - point.x())
            if best_distance is None or distance < best_distance:
                best, best_distance = offset, distance
        return line, best

    # Painting ----------------------------------------------------------------------------------

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        unit, line_h = self.unit(), self.line_height()
        columns = self.span_columns()
        rows = self.rows or len(self.spans)
        bad = bool(self.issues)
        box = QRectF(MARGIN - 4, MARGIN - 3, columns * unit + 8, rows * line_h + 6)
        painter.setPen(QPen(colour("danger") if bad else colour("accent"), 1.4))
        painter.setBrush(colour("panel"))
        painter.drawRect(box)
        painter.setPen(QPen(colour("soft_line"), 1, Qt.DotLine))
        for col in range(2, columns, 2):
            x = MARGIN + col * unit
            painter.drawLine(QPointF(x, box.top() + 2), QPointF(x, box.bottom() - 2))
        over_lines = {i["line"] for i in self.issues if i["kind"] == "over"}
        kinsoku = {i["line"] for i in self.issues if i["kind"] == "kinsoku"}
        painter.setFont(self.box_font)
        for index, (start, end, _hard) in enumerate(self.spans):
            y = MARGIN + index * line_h
            past = bool(self.rows) and index >= self.rows
            x = float(MARGIN)
            used = 0
            for ch in self.text[start:end]:
                step = width(ch)
                outside = self.columns and used + step > self.columns
                painter.setPen(colour("danger") if past or outside else colour("text"))
                painter.drawText(
                    QRectF(x, y, step * unit, line_h), int(Qt.AlignHCenter | Qt.AlignVCenter), ch
                )
                x += step * unit
                used += step
            if index in kinsoku:
                painter.setPen(QPen(colour("danger"), 1.5))
                painter.drawLine(QPointF(MARGIN, y + line_h - 2), QPointF(x, y + line_h - 2))
            if index in over_lines and self.columns:
                painter.setPen(QPen(colour("danger"), 1.2, Qt.DashLine))
                edge = MARGIN + self.columns * unit
                painter.drawLine(QPointF(edge, y + 2), QPointF(edge, y + line_h - 2))
        for index in range(len(self.spans) - 1):
            self.paint_marker(painter, index)
        if self.ghost is not None:
            line, offset = self.ghost
            x = self.char_x(line, offset)
            y = MARGIN + line * line_h
            painter.setPen(QPen(colour("accent"), 2))
            painter.drawLine(QPointF(x, y + 2), QPointF(x, y + line_h - 2))
        painter.end()

    def paint_marker(self, painter, index):
        rect = self.marker_rect(index)
        hard = self.spans[index][2]
        triangle = QPolygonF(
            [
                QPointF(rect.left(), rect.top()),
                QPointF(rect.right(), rect.center().y()),
                QPointF(rect.left(), rect.bottom()),
            ]
        )
        painter.setPen(QPen(colour("accent") if hard else colour("muted"), 1.3))
        painter.setBrush(colour("accent") if hard else Qt.NoBrush)
        painter.drawPolygon(triangle)

    # Mouse -------------------------------------------------------------------------------------

    def marker_at(self, point):
        return next(
            (
                i
                for i in range(len(self.spans) - 1)
                if self.marker_rect(i).adjusted(-3, -3, 3, 3).contains(point)
            ),
            None,
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.dragging = self.marker_at(event.position())
            if self.dragging is not None:
                self.setCursor(Qt.SizeHorCursor)

    def mouseMoveEvent(self, event):
        if self.dragging is None:
            hit = self.marker_at(event.position())
            if hit is not None:
                written = self.spans[hit][2]
                self.setToolTip(
                    "A break the text writes: drag to move it, double-click to take it out"
                    if written
                    else "A break wrapping put here: drag to write it somewhere else"
                )
                self.setCursor(Qt.SizeHorCursor)
            else:
                self.setToolTip("")
                self.unsetCursor()
            return
        self.ghost = self.offset_at(event.position())
        self.update()

    def mouseReleaseEvent(self, event):
        index, ghost = self.dragging, self.ghost
        self.dragging = self.ghost = None
        self.unsetCursor()
        self.update()
        if index is not None and ghost is not None:
            self.move_break(index, ghost[1])

    def mouseDoubleClickEvent(self, event):
        index = self.marker_at(event.position())
        if index is not None and self.spans[index][2]:
            self.remove_break(index)

    # Changes -----------------------------------------------------------------------------------

    def move_break(self, index, position):
        """Move the break after line ``index`` so the next line starts at ``position``."""
        start, end, hard = self.spans[index]
        if position <= start or (hard and position == end):
            return  # the line would be empty, or nothing moves
        text = move_break(self.text, self.spans, index, position, self.brk)
        if text != self.text:
            self.changed.emit(text)

    def remove_break(self, index):
        _start, end, hard = self.spans[index]
        if not hard:
            return
        from ...translate.preview import remove_breaks

        rest = self.text[end:]
        joined = remove_breaks(self.text[:end] + rest[: len(self.brk) + 1], self.brk)
        self.changed.emit(joined + rest[len(self.brk) + 1 :])
