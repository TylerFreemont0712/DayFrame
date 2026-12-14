"""Align mode (D-138): the source's units on top, the translation's below, and a line for each
link between them. Press on units and drag across them to choose a span on one side, then do the
same on the other side to link the two; right-click a unit to unlink it. A new link replaces any
it overlaps. Lines are coloured by how the link was found: glossary terms in the accent colour,
placeholders and numbers muted, phrase-table and owner links solid, co-occurrence guesses dashed.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .sketch import colour

PAD_X, PAD_Y, GAP = 6, 3, 4
BAND = 70  # room for the link lines between the two rows
HOW_NAMES = {
    "term": "glossary",
    "avoid": "a form the glossary says not to use",
    "same": "same on both sides",
    "phrase": "phrase table",
    "dice": "guessed from your approved lines",
    "owner": "yours",
}


class AlignView(QWidget):
    linksChanged = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.source, self.target, self.links = [], [], []
        self.rects = {"source": [], "target": []}
        self.picking = None  # (side, first index, last index) while dragging
        self.chosen = {}  # side -> (first, last) waiting for the other side
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAccessibleName("Alignment: drag across units on both sides to link them")

    def set_line(self, source_units, target_units, links):
        self.source, self.target = list(source_units), list(target_units)
        self.links = [list(link) for link in links]
        self.picking, self.chosen = None, {}
        self.relayout()

    # Links -------------------------------------------------------------------------------------

    def span(self, side, first, last):
        units = self.source if side == "source" else self.target
        first, last = sorted((first, last))
        return units[first]["start"], units[last]["end"]

    def link(self, source_range, target_range, how="owner"):
        """Link source units ``source_range`` (first, last) to target units ``target_range``."""
        s0, s1 = self.span("source", *source_range)
        t0, t1 = self.span("target", *target_range)
        self.links = [
            k for k in self.links if not (k[0] < s1 and s0 < k[1]) and not (k[2] < t1 and t0 < k[3])
        ]
        self.links.append([s0, s1, t0, t1, how])
        self.links.sort()
        self.chosen = {}
        self.update()
        self.linksChanged.emit(self.links)

    def unlink(self, side, index):
        units = self.source if side == "source" else self.target
        u = units[index]
        a, b = (0, 1) if side == "source" else (2, 3)
        kept = [k for k in self.links if not (k[a] < u["end"] and u["start"] < k[b])]
        if len(kept) != len(self.links):
            self.links = kept
            self.update()
            self.linksChanged.emit(self.links)

    def linked(self, side, index):
        units = self.source if side == "source" else self.target
        u = units[index]
        a, b = (0, 1) if side == "source" else (2, 3)
        return next((k for k in self.links if k[a] < u["end"] and u["start"] < k[b]), None)

    # Layout ------------------------------------------------------------------------------------

    def relayout(self):
        metrics = QFontMetricsF(QFont(self.font()))
        height = metrics.height() + 2 * PAD_Y
        width = 0.0
        for side, y in (("source", 0), ("target", height + BAND)):
            x = 0.0
            rects = []
            for u in self.source if side == "source" else self.target:
                w = metrics.horizontalAdvance(u["text"]) + 2 * PAD_X
                rects.append(QRectF(x, y, w, height))
                x += w + GAP
            self.rects[side] = rects
            width = max(width, x)
        self.setFixedSize(int(max(width, 200)) + 2, int(2 * height + BAND) + 2)
        self.update()

    def unit_at(self, point, side=None):
        for s in (side,) if side else ("source", "target"):
            for i, rect in enumerate(self.rects[s]):
                if (
                    rect.left() - GAP / 2 <= point.x() <= rect.right() + GAP / 2
                    and rect.top() <= point.y() <= rect.bottom()
                ):
                    return s, i
        return None

    def span_rect(self, side, start, end):
        units = self.source if side == "source" else self.target
        rects = [
            r for u, r in zip(units, self.rects[side], strict=True) if u["start"] < end and u["end"] > start
        ]
        if not rects:
            return None
        found = QRectF(rects[0])
        for r in rects[1:]:
            found = found.united(r)
        return found

    # Painting ----------------------------------------------------------------------------------

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for s0, s1, t0, t1, how in self.links:
            top, bottom = self.span_rect("source", s0, s1), self.span_rect("target", t0, t1)
            if top is None or bottom is None:
                continue
            pen = QPen(self.link_colour(how), 1.6)
            if how == "dice":
                pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            start = QPointF(top.center().x(), top.bottom())
            end = QPointF(bottom.center().x(), bottom.top())
            path = QPainterPath(start)
            middle = (start.y() + end.y()) / 2
            path.cubicTo(QPointF(start.x(), middle), QPointF(end.x(), middle), end)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)
        for side in ("source", "target"):
            units = self.source if side == "source" else self.target
            picked = self.picking[1:] if self.picking and self.picking[0] == side else self.chosen.get(side)
            for i, (u, rect) in enumerate(zip(units, self.rects[side], strict=True)):
                link = self.linked(side, i)
                selected = picked is not None and min(picked) <= i <= max(picked)
                line = self.link_colour(link[4]) if link else colour("soft_line")
                fill = colour("glow", "#335566") if selected else colour("panel")
                painter.setPen(QPen(colour("accent") if selected else line, 1.2))
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, 3, 3)
                painter.setPen(colour("text") if link or u["kind"] == "word" else colour("muted"))
                painter.drawText(rect, Qt.AlignCenter, u["text"])
        painter.end()

    def link_colour(self, how):
        return {
            "term": colour("accent"),
            "avoid": colour("danger"),
            "same": colour("muted"),
            "dice": colour("strong_line"),
        }.get(how, colour("text"))

    # Mouse -------------------------------------------------------------------------------------

    def mousePressEvent(self, event):
        found = self.unit_at(event.position())
        if found is None:
            self.chosen, self.picking = {}, None
            self.update()
            return
        side, index = found
        if event.button() == Qt.RightButton:
            self.unlink(side, index)
            return
        self.picking = (side, index, index)
        self.update()

    def mouseMoveEvent(self, event):
        if self.picking is None:
            found = self.unit_at(event.position())
            self.setToolTip(self.tip(*found) if found else "")
            return
        found = self.unit_at(event.position(), self.picking[0])
        if found is not None and found[1] != self.picking[2]:
            self.picking = (self.picking[0], self.picking[1], found[1])
            self.update()

    def mouseReleaseEvent(self, event):
        if self.picking is None:
            return
        side, first, last = self.picking
        self.picking = None
        other = "target" if side == "source" else "source"
        if other in self.chosen:
            pair = {side: (first, last), other: self.chosen[other]}
            self.link(pair["source"], pair["target"])
        else:
            self.chosen = {side: (first, last)}
            self.update()

    def tip(self, side, index):
        link = self.linked(side, index)
        if link is None:
            return "Not linked. Drag across units here and on the other side to link them."
        return "Linked (%s). Right-click to unlink." % HOW_NAMES.get(link[4], link[4])
