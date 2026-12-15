"""Chips mode (D-138): the line's units as chips. The source's chips sit above for reference; the
translation's chips can be dragged into a new order, double-clicked to edit and right-clicked
for alternatives (the glossary's forms and the phrase table). Tags and placeholders are chips of
their own, so they move whole and are never broken. Hovering a chip lights up the chips it is
linked to on the other side. Each change emits ``changed`` with the line put back together.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QMenu, QSizePolicy, QWidget

from ...translate.learn.align import join
from .sketch import colour

PAD_X, PAD_Y, GAP, ROW_GAP = 7, 3, 5, 6
DRAG_START = 5


def linked_units(links, source_units, target_units):
    """For each link, the source and target unit indices it covers."""
    pairs = []
    for s0, s1, t0, t1, how in links:
        src = {i for i, u in enumerate(source_units) if u["start"] < s1 and u["end"] > s0}
        tgt = {i for i, u in enumerate(target_units) if u["start"] < t1 and u["end"] > t0}
        if src and tgt:
            pairs.append((src, tgt, how))
    return pairs


class ChipsView(QWidget):
    changed = Signal(str)

    def __init__(self, parent=None, *, alternatives=None, edit=None):
        super().__init__(parent)
        self.alternatives = alternatives  # target chip index -> [{"text", "why", "usage"}]
        self.edit = edit  # chip text -> new text, or None to leave it
        self.lang = "en"
        self.source, self.target, self.pairs = [], [], []
        self.texts = []
        self.rects = {"source": [], "target": []}
        self.hover = None  # ("source" | "target", index)
        self.press = None  # (index, point)
        self.drop = None  # insertion index while dragging
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Chips: drag to reorder, double-click to edit, right-click for alternatives")
        self.setFocusPolicy(Qt.StrongFocus)

    def set_line(self, source_units, target_units, links, lang):
        self.source, self.target, self.lang = list(source_units), list(target_units), lang
        self.texts = [u["text"] for u in self.target]
        self.pairs = linked_units(links, self.source, self.target)
        self.press = self.drop = self.hover = None
        self.relayout()

    # Changing the chips --------------------------------------------------------------------

    def emit_text(self):
        self.changed.emit(join(self.texts, self.lang))

    def move(self, index, to):
        """Move chip ``index`` so it sits before the chip now at ``to`` (len(texts) for the end)."""
        if not 0 <= index < len(self.texts) or to in (index, index + 1):
            return
        text = self.texts.pop(index)
        self.texts.insert(to - 1 if to > index else to, text)
        self.emit_text()

    def replace(self, index, text):
        if 0 <= index < len(self.texts) and text != self.texts[index]:
            if text.strip():
                self.texts[index] = text.strip()
            else:
                del self.texts[index]
            self.emit_text()

    def delete(self, index):
        self.replace(index, "")

    def linked_targets(self, index):
        """The translation chips linked to the same source span as chip ``index`` (itself if none)."""
        for _src, tgt, _how in self.pairs:
            if index in tgt:
                return sorted(tgt)
        return [index]

    def replace_span(self, indices, text):
        """Put ``text`` in place of the chips ``indices`` (one chip for the whole phrase)."""
        indices = sorted(i for i in indices if 0 <= i < len(self.texts))
        if not indices or not text.strip():
            return
        self.texts[indices[0] : indices[-1] + 1] = [text.strip()]
        self.emit_text()

    # Layout ----------------------------------------------------------------------------------

    def chip_font(self):
        font = QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF()))
        return font

    def relayout(self):
        metrics = QFontMetricsF(self.chip_font())
        height = metrics.height() + 2 * PAD_Y
        available = max(200, self.width() - 4)
        y = 0
        for side, texts in (("source", [u["text"] for u in self.source]), ("target", self.texts)):
            y += metrics.height() + 2  # the side's caption
            x = 0
            rects = []
            for text in texts:
                w = metrics.horizontalAdvance(text) + 2 * PAD_X
                if x and x + w > available:
                    x, y = 0, y + height + GAP
                rects.append(QRectF(x, y, w, height))
                x += w + GAP
            self.rects[side] = rects
            y += height + ROW_GAP * 2
        self.setFixedHeight(int(y))
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.relayout()

    def chip_at(self, point):
        for side in ("target", "source"):
            for i, rect in enumerate(self.rects[side]):
                if rect.adjusted(-GAP / 2, -GAP / 2, GAP / 2, GAP / 2).contains(point):
                    return side, i
        return None

    def gap_at(self, point):
        """The insertion index nearest ``point`` among the translation's chips."""
        rects = self.rects["target"]
        if not rects:
            return 0
        best, best_distance = len(rects), None
        for i in range(len(rects) + 1):
            if i < len(rects):
                anchor = QPointF(rects[i].left() - GAP / 2, rects[i].center().y())
            else:
                anchor = QPointF(rects[-1].right() + GAP / 2, rects[-1].center().y())
            distance = abs(anchor.x() - point.x()) + 3 * abs(anchor.y() - point.y())
            if best_distance is None or distance < best_distance:
                best, best_distance = i, distance
        return best

    def lit(self):
        """Chips linked to the hovered one: {"source": set, "target": set}."""
        found = {"source": set(), "target": set()}
        if self.hover is None:
            return found
        side, index = self.hover
        for src, tgt, _how in self.pairs:
            if (side == "source" and index in src) or (side == "target" and index in tgt):
                found["source"] |= src
                found["target"] |= tgt
        return found

    # Painting --------------------------------------------------------------------------------

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        font = self.chip_font()
        metrics = QFontMetricsF(font)
        lit = self.lit()
        marked = {"term": set(), "avoid": set()}
        for _s, tgt, how in self.pairs:
            if how in marked:
                marked[how] |= tgt
        for side, caption in (("source", "Source"), ("target", "Translation")):
            rects = self.rects[side]
            top = (rects[0].top() if rects else 0) - metrics.height() - 2
            small = QFont(font)
            small.setPointSizeF(font.pointSizeF() * 0.85)
            painter.setFont(small)
            painter.setPen(colour("muted"))
            painter.drawText(QRectF(0, top, 200, metrics.height()), Qt.AlignLeft | Qt.AlignVCenter, caption)
            painter.setFont(font)
            units = self.source if side == "source" else None
            for i, rect in enumerate(rects):
                text = units[i]["text"] if units is not None else self.texts[i]
                kind = units[i]["kind"] if units is not None else self.target_kind(i)
                fill = colour("panel") if side == "target" else colour("bg")
                line = colour("soft_line")
                ink = colour("text") if side == "target" else colour("muted")
                if i in lit[side]:
                    fill, line = colour("glow", "#335566"), colour("accent")
                if side == "target" and i in marked["term"]:
                    ink = colour("accent")
                if side == "target" and i in marked["avoid"]:
                    ink = colour("danger")  # a form the glossary says not to use
                if self.press and side == "target" and i == self.press[0] and self.drop is not None:
                    fill = colour("hover_fill", "#444444")
                pen = QPen(colour("accent") if kind == "tag" else line)
                if kind == "tag":
                    pen.setStyle(Qt.DashLine)
                painter.setPen(pen)
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, 4, 4)
                painter.setPen(ink)
                painter.drawText(rect, Qt.AlignCenter, text)
        if self.drop is not None and self.rects["target"]:
            rects = self.rects["target"]
            if self.drop < len(rects):
                x, rect = rects[self.drop].left() - GAP / 2, rects[self.drop]
            else:
                x, rect = rects[-1].right() + GAP / 2, rects[-1]
            painter.setPen(QPen(colour("accent"), 2))
            painter.drawLine(QPointF(x, rect.top() - 2), QPointF(x, rect.bottom() + 2))
        painter.end()

    def target_kind(self, index):
        text = self.texts[index]
        return next((u["kind"] for u in self.target if u["text"] == text), "word")

    # Mouse -----------------------------------------------------------------------------------

    def mousePressEvent(self, event):
        found = self.chip_at(event.position())
        if event.button() == Qt.LeftButton and found and found[0] == "target":
            self.press = (found[1], event.position())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position()
        if self.press is not None:
            if (point - self.press[1]).manhattanLength() >= DRAG_START:
                self.drop = self.gap_at(point)
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
            return
        found = self.chip_at(point)
        if found != self.hover:
            self.hover = found
            self.setCursor(Qt.OpenHandCursor if found and found[0] == "target" else Qt.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        press, drop = self.press, self.drop
        self.press = self.drop = None
        self.unsetCursor()
        self.update()
        if press is not None and drop is not None:
            self.move(press[0], drop)

    def leaveEvent(self, event):
        self.hover = None
        self.update()
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event):
        found = self.chip_at(event.position())
        if found and found[0] == "target" and self.edit is not None:
            index = found[1]
            text = self.edit(self.texts[index])
            if text is not None:
                self.replace(index, text)

    def contextMenuEvent(self, event):
        found = self.chip_at(event.pos())
        if not found or found[0] != "target":
            return
        menu = self.chip_menu(found[1])
        menu.exec(event.globalPos())

    def chip_menu(self, index):
        menu = QMenu(self)
        choices = self.alternatives(index) if self.alternatives else []
        span = self.linked_targets(index)
        current = " ".join(self.texts[i] for i in span).casefold()
        for choice in choices:
            mark = {"preferred": "★ ", "forbidden": "✗ "}.get(choice["usage"], "")
            action = menu.addAction("%s%s  (%s)" % (mark, choice["text"], choice["why"]))
            action.setEnabled(choice["usage"] != "forbidden" and choice["text"].casefold() != current)
            action.triggered.connect(
                lambda _=False, t=choice["text"]: self.replace_span(self.linked_targets(index), t)
            )
        if not choices:
            menu.addAction("No alternatives: link this chip to the source in Align mode").setEnabled(False)
        menu.addSeparator()
        if self.edit is not None:
            menu.addAction(
                "Edit…", lambda: self.replace(index, self.edit(self.texts[index]) or self.texts[index])
            )
        menu.addAction("Move to the start", lambda: self.move(index, 0))
        menu.addAction("Move to the end", lambda: self.move(index, len(self.texts)))
        menu.addAction("Delete", lambda: self.delete(index))
        return menu
