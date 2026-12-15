"""The editor's live preview (D-135): paints a sketch from translate/preview.py in the theme's
colours and measures what only font metrics can tell, such as text running out of a slide
shape, a text box or an Excel cell. ``over`` and ``notes`` say what it found after each layout.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...translate.preview import EMU_PER_PT, width
from ..theme import CURRENT

# Points to pixels at 100% zoom, and Excel's column width (in characters of its default font) to
# pixels, as Excel itself converts them.
PX_PER_PT = 96 / 72
MAX_HEIGHT = 300
WRAP = int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop)
# Fixed-pitch Japanese fonts, so a text box's columns line up as in a game; the first one this
# computer has is used, and each character is placed on the column grid whatever the font.
BOX_FONTS = ("MS Gothic", "ＭＳ ゴシック", "BIZ UDGothic", "Yu Gothic", "Consolas")


def colour(role, fallback="#888888"):
    return QColor(CURRENT.get(role, fallback))


def excel_pixels(chars):
    return chars * 7 + 5


class SketchView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sketch = None
        self.ops = []
        self.over = False
        self.notes = []
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Preview of the line in its place")
        self.setMinimumHeight(40)

    def set_sketch(self, sketch):
        self.sketch = sketch
        self.relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.relayout()

    def relayout(self):
        self.ops, self.notes, self.over = [], [], False
        sketch = self.sketch or {}
        kind = sketch.get("kind")
        available = max(160, self.width() - 2)
        height = getattr(self, "layout_" + kind, self.layout_text)(sketch, available) if kind else 40
        self.notes = list(sketch.get("notes") or []) + self.notes
        self.over = self.over or bool(sketch.get("over"))
        self.setFixedHeight(int(min(MAX_HEIGHT, max(40, height))))
        self.update()

    # Drawing operations, recorded by the layouts and replayed by paintEvent.

    def rect(self, box, fill=None, line=None, dashed=False):
        self.ops.append(("rect", QRectF(box), fill, line, dashed))

    def text(self, box, text, font, ink, flags=WRAP):
        self.ops.append(("text", QRectF(box), text, QFont(font), ink, flags))

    def sized(self, pixels, bold=False):
        font = QFont(self.font())
        font.setPixelSize(max(6, round(pixels)))
        font.setBold(bold)
        return font

    def needed(self, font, text, inner_width, wraps=True):
        metrics = QFontMetricsF(font)
        if not wraps:
            return max(
                (metrics.horizontalAdvance(line) for line in text.split("\n")), default=0
            ), metrics.lineSpacing() * (text.count("\n") + 1)
        bound = metrics.boundingRect(QRectF(0, 0, max(1.0, inner_width), 1e6), WRAP, text)
        return bound.width(), bound.height()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for op in self.ops:
            if op[0] == "rect":
                _, box, fill, line, dashed = op
                pen = QPen(line) if line is not None else QPen(Qt.NoPen)
                if dashed:
                    pen.setStyle(Qt.DashLine)
                painter.setPen(pen)
                painter.setBrush(fill if fill is not None else Qt.NoBrush)
                painter.drawRect(box)
            else:
                _, box, text, font, ink, flags = op
                painter.setFont(font)
                painter.setPen(ink)
                painter.drawText(box, flags, text)
        painter.end()

    # Layouts per kind: each records its drawing and returns the height it needs.

    def layout_slide(self, sketch, available):
        scale = min(available / sketch["width"], MAX_HEIGHT / sketch["height"])
        page = QRectF(0, 0, sketch["width"] * scale, sketch["height"] * scale)
        self.rect(page, colour("bg"), colour("strong_line"))
        for box in sorted(sketch["boxes"], key=lambda b: b["current"]):
            area = QRectF(box["x"] * scale, box["y"] * scale, box["w"] * scale, box["h"] * scale)
            if box["role"] == "picture":
                self.rect(area, colour("soft_line"), None)
                continue
            left, top, right, bottom = (v * scale for v in box.get("inset") or (0, 0, 0, 0))
            inner = area.adjusted(left, top, -right, -bottom)
            font = self.sized(box["size"] * EMU_PER_PT * scale, box["role"] == "title")
            text = "\n".join(box["lines"])
            used_w, used_h = self.needed(font, text, inner.width(), box.get("wrap", True))
            over = False
            if box["current"]:
                if box.get("fit") == "grow":
                    # The shape grows with its text: down, or across when it does not wrap.
                    over = inner.top() + used_h > page.bottom() + 0.5 or (
                        not box.get("wrap", True) and inner.left() + used_w > page.right() + 0.5
                    )
                elif box.get("fit") != "shrink":
                    over = used_h > inner.height() + 0.5 or (
                        not box.get("wrap", True) and used_w > inner.width() + 0.5
                    )
                if over:
                    self.over = True
                    self.notes.append(
                        "The text runs off the slide."
                        if box.get("fit") == "grow"
                        else "The text runs out of its shape."
                    )
            outline = colour("danger") if over else colour("accent") if box["current"] else colour("line")
            self.rect(area, None, outline, dashed=not box["current"])
            ink = colour("text") if box["current"] else colour("muted")
            shown = QRectF(inner.left(), inner.top(), max(inner.width(), used_w), max(inner.height(), used_h))
            self.text(
                shown,
                text,
                font,
                colour("danger") if over else ink,
                WRAP if box.get("wrap", True) else int(Qt.AlignLeft | Qt.AlignTop),
            )
        return page.height() + 2

    def layout_page(self, sketch, available):
        scale = min(1.4, available / (sketch["width_pt"] * PX_PER_PT + 24))
        column = sketch["width_pt"] * PX_PER_PT * scale
        x, y = 12, 8
        quiet = self.sized(10.5 * PX_PER_PT * scale)
        for text in sketch["before"]:
            _, h = self.needed(quiet, text, column)
            self.text(QRectF(x, y, column, h), text, quiet, colour("muted"))
            y += h + 6
        font = self.sized(sketch["size"] * PX_PER_PT * scale, sketch["role"] == "heading")
        _, h = self.needed(font, sketch["text"], column)
        limit = sketch.get("height_pt")
        box_h = limit * PX_PER_PT * scale if limit else h
        over = bool(limit) and h > box_h + 0.5
        if over:
            self.over = True
            self.notes.append("The text runs out of its text box.")
        self.rect(
            QRectF(x - 6, y - 3, column + 12, max(h, box_h) + 6),
            None,
            colour("danger") if over else colour("accent"),
        )
        self.text(QRectF(x, y, column, h), sketch["text"], font, colour("text"))
        y += max(h, box_h) + 10
        for text in sketch["after"]:
            _, h = self.needed(quiet, text, column)
            self.text(QRectF(x, y, column, h), text, quiet, colour("muted"))
            y += h + 6
        # The column's edges, so the line breaks can be judged against them.
        self.rect(QRectF(x - 1, 2, column + 2, y), None, colour("soft_line"), dashed=True)
        return y + 6

    def layout_cell(self, sketch, available):
        widths = [excel_pixels(c["width"]) for c in sketch["columns"]]
        scale = min(1.3, available / (sum(widths) + 2))
        x = 0.0
        row_h = (sketch.get("height_pt") or 15) * PX_PER_PT * scale
        tallest = row_h
        laid = []
        for c, w in zip(sketch["columns"], widths, strict=True):
            w *= scale
            font = self.sized(c["size"] * PX_PER_PT * scale)
            used_w, used_h = self.needed(font, c["text"], w - 6, c["wrap"])
            h = row_h if sketch.get("height_pt") or not c["wrap"] else max(row_h, used_h + 4)
            tallest = max(tallest, h)
            laid.append((c, x, w, font, used_w, used_h))
            x += w
        y = 18
        for c, x, w, font, used_w, used_h in laid:
            over = c["current"] and (
                (not c["wrap"] and used_w > w - 6) or (c["wrap"] and used_h + 4 > tallest + 0.5)
            )
            if over:
                self.over = True
                self.notes.append(
                    "The text is wider than the cell: Excel cuts it off or lets it run into the next cell."
                    if not c["wrap"]
                    else "The text needs a taller row than the row's set height."
                )
            self.text(
                QRectF(x, 0, w, 16),
                c["name"],
                self.sized(11),
                colour("muted"),
                int(Qt.AlignLeft | Qt.AlignBottom),
            )
            fill = colour("panel") if c["current"] else None
            self.rect(
                QRectF(x, y, w, tallest),
                fill,
                colour("danger") if over else colour("accent") if c["current"] else colour("line"),
            )
            flags = WRAP if c["wrap"] else int(Qt.AlignLeft | Qt.AlignVCenter)
            ink = colour("danger") if over else colour("text") if c["current"] else colour("muted")
            self.text(
                QRectF(x + 3, y + 2, max(w - 6, used_w if c["current"] else w - 6), tallest - 4),
                c["text"],
                font,
                ink,
                flags,
            )
        return y + tallest + 2

    def layout_subtitle(self, sketch, available):
        frame = QRectF(0, 0, available, min(MAX_HEIGHT, available * 9 / 16, 200))
        self.rect(frame, colour("bg"), colour("strong_line"))
        font = self.sized(max(13, frame.height() / 11), True)
        metrics = QFontMetricsF(font)
        lines = sketch["lines"]
        y = frame.bottom() - 10 - metrics.lineSpacing() * len(lines)
        for index, line in enumerate(lines):
            wide = width(line) > sketch["limit"] or index >= 2
            ink = colour("danger") if wide else colour("text")
            self.text(
                QRectF(frame.left(), y, frame.width(), metrics.lineSpacing()),
                line,
                font,
                ink,
                int(Qt.AlignHCenter | Qt.AlignTop),
            )
            y += metrics.lineSpacing()
        return frame.height() + 2

    def layout_box(self, sketch, available):
        """A game text box in a fixed-pitch font, where a Japanese character is exactly two Latin
        ones wide, as most game fonts draw them; lines past the box are drawn in red."""
        lines, columns, rows = sketch["lines"], sketch["columns"], sketch["rows"]
        span = columns or max((width(ln) for ln in lines), default=1) or 1
        families = set(QFontDatabase.families())
        font = QFont(next((f for f in BOX_FONTS if f in families), self.font().family()))
        font.setStyleHint(QFont.Monospace)
        font.setPixelSize(max(8, min(22, round((available - 16) / span * 2))))
        metrics = QFontMetricsF(font)
        unit = metrics.horizontalAdvance("あ") / 2
        line_h = metrics.lineSpacing()
        box_w, box_h = span * unit + 12, (rows or len(lines)) * line_h + 10
        self.rect(
            QRectF(0, 0, box_w, box_h),
            colour("panel"),
            colour("danger") if sketch["over"] else colour("accent"),
        )
        flags = int(Qt.AlignHCenter | Qt.AlignTop | Qt.TextDontClip)
        for index, line in enumerate(lines):
            ink = colour("danger") if rows and index >= rows else colour("text")
            x = 6.0
            for ch in line:
                step = width(ch) * unit
                self.text(QRectF(x, 5 + index * line_h, step, line_h), ch, font, ink, flags)
                x += step
        return max(box_h, len(lines) * line_h + 10) + 2

    def layout_text(self, sketch, available):
        font = self.sized(13)
        _, h = self.needed(font, sketch.get("text", ""), available - 8)
        self.text(QRectF(4, 4, available - 8, h), sketch.get("text", ""), font, colour("text"))
        return h + 8
