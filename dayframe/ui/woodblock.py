"""A woodblock press in QPainter, for the Ukiyo-e theme's chrome (the rail, bands, seals and
title slip; the pictures behind the pages are real prints).

A print is made here the way a printer makes one. Every color is its own block: its edges are
hand-cut and a little uneven, its ink lies unevenly (the grain of the plank, the rubbing of the
baren, specks where the ink did not take) and it lands slightly out of register. Key lines are
carved, so they swell, taper and end in points. Whites are bare paper. On light paper the inks
multiply, so overlaps darken and the paper's fibers show through them.

Shapes and seeded randomness are all it uses: a print comes out the same each time, and
nothing is read from disk.
"""

from __future__ import annotations

import math
import random

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
    QTransform,
)

FORMAT = QImage.Format_ARGB32_Premultiplied
MULTIPLY = QPainter.CompositionMode_Multiply
OVER = QPainter.CompositionMode_SourceOver


def mix(a, b, share):
    """a moved share of the way towards b."""
    a, b = QColor(a), QColor(b)
    return QColor(
        round(a.red() + (b.red() - a.red()) * share),
        round(a.green() + (b.green() - a.green()) * share),
        round(a.blue() + (b.blue() - a.blue()) * share),
    ).name()


# Textures: seamless tiles, made once ----------------------------------------------------------

_TILES = {}


def _tile(key, build):
    tile = _TILES.get(key)
    if tile is None:
        if len(_TILES) > 48:
            _TILES.clear()
        tile = _TILES[key] = build()
    return tile


def _blank(width, height):
    image = QImage(width, height, FORMAT)
    image.fill(Qt.transparent)
    return image


def grain_tile():
    """Wood grain: long, gently waving lines of varying weight, densest in bands like the
    late wood of a cherry plank. Black on clear; wraps both ways."""

    def build():
        width, height = 1024, 256
        image = _blank(width, height)
        p = QPainter(image)
        p.setRenderHint(QPainter.Antialiasing)
        rnd = random.Random(7)
        y = 0.0
        while y < height:
            # Rings come in bands: close together for a while, then wide apart.
            y += rnd.uniform(0.8, 2.6) if math.sin(y * 0.09) > 0.35 else rnd.uniform(2.5, 7.5)
            waves = [
                (rnd.uniform(0.5, 4.0), rnd.choice((1, 2)), rnd.uniform(0, math.tau)),
                (rnd.uniform(0.2, 1.4), rnd.randint(3, 8), rnd.uniform(0, math.tau)),
            ]
            weight = rnd.uniform(0.35, 1.4)
            strength = rnd.randint(40, 150)
            x = 0.0
            while x < width:
                run = rnd.uniform(60, 340)
                path = QPainterPath()
                for n, xx in enumerate(range(int(x), int(min(width, x + run)) + 1, 6)):
                    yy = y + sum(a * math.sin(math.tau * k * xx / width + ph) for a, k, ph in waves)
                    if n == 0:
                        path.moveTo(xx, yy)
                    else:
                        path.lineTo(xx, yy)
                color = QColor(0, 0, 0, max(8, int(strength * rnd.uniform(0.35, 1.0))))
                p.setPen(QPen(color, weight * rnd.uniform(0.7, 1.2)))
                for dy in (-height, 0, height):
                    p.drawPath(path.translated(0, dy))
                x += run
        p.end()
        return image

    return _tile("grain", build)


def speckle_tile():
    """Pinpricks where ink did not take: fine dots and a few nicks. Black on clear."""

    def build():
        size = 256
        image = _blank(size, size)
        p = QPainter(image)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        rnd = random.Random(23)
        for n in range(1100):
            big = n % 25 == 0
            r = rnd.uniform(0.8, 1.7) if big else rnd.uniform(0.3, 0.75)
            p.setBrush(QColor(0, 0, 0, rnd.randint(60, 180) if big else rnd.randint(90, 255)))
            x, y = rnd.uniform(0, size), rnd.uniform(0, size)
            for dx in (-size, 0, size):
                for dy in (-size, 0, size):
                    p.drawEllipse(QPointF(x + dx, y + dy), r, r * rnd.uniform(0.6, 1.0))
        for _ in range(40):
            x, y, a = rnd.uniform(0, size), rnd.uniform(0, size), rnd.uniform(-0.4, 0.4)
            length = rnd.uniform(2, 7)
            p.setPen(QPen(QColor(0, 0, 0, rnd.randint(70, 160)), rnd.uniform(0.4, 0.8)))
            for dx in (-size, 0, size):
                for dy in (-size, 0, size):
                    start = QPointF(x + dx, y + dy)
                    p.drawLine(start, start + QPointF(math.cos(a) * length, math.sin(a) * length))
        p.end()
        return image

    return _tile("speckle", build)


def mottle_tile():
    """The baren's rubbing: soft clouds and circular swirls of thinner ink. Black on clear."""

    def build():
        size = 512
        image = _blank(size, size)
        p = QPainter(image)
        p.setRenderHint(QPainter.Antialiasing)
        rnd = random.Random(31)
        p.setPen(Qt.NoPen)
        for _ in range(90):
            x, y, r = rnd.uniform(0, size), rnd.uniform(0, size), rnd.uniform(14, 80)
            for dx in (-size, 0, size):
                for dy in (-size, 0, size):
                    glow = QRadialGradient(QPointF(x + dx, y + dy), r)
                    glow.setColorAt(0, QColor(0, 0, 0, rnd.randint(40, 120)))
                    glow.setColorAt(1, QColor(0, 0, 0, 0))
                    p.setBrush(QBrush(glow))
                    p.drawEllipse(QPointF(x + dx, y + dy), r, r)
        p.setBrush(Qt.NoBrush)
        for _ in range(70):
            x, y, r = rnd.uniform(0, size), rnd.uniform(0, size), rnd.uniform(10, 46)
            start, span = rnd.uniform(0, 360), rnd.uniform(60, 200)
            pen = QPen(QColor(0, 0, 0, rnd.randint(18, 50)), rnd.uniform(2, 7))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            for dx in (-size, 0, size):
                for dy in (-size, 0, size):
                    p.drawArc(QRectF(x + dx - r, y + dy - r, 2 * r, 2 * r), int(start * 16), int(span * 16))
        p.end()
        return image

    return _tile("mottle", build)


def fiber_tile(light="#ffffff", dark="#000000", size=256, strength=1.0):
    """Washi fibers: long pale kozo strands and a few dark flecks, on clear."""

    def build():
        image = _blank(size, size)
        p = QPainter(image)
        p.setRenderHint(QPainter.Antialiasing)
        rnd = random.Random(11)
        for n in range(150):
            x, y = rnd.uniform(0, size), rnd.uniform(0, size)
            length = rnd.uniform(8, 52)
            angle = rnd.uniform(0, math.tau)
            bend = rnd.uniform(-9, 9)
            pale = n % 5 != 0
            color = QColor(light if pale else dark)
            color.setAlpha(int((rnd.randint(40, 110) if pale else rnd.randint(10, 26)) * strength))
            pen = QPen(color, rnd.uniform(0.4, 1.2))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            start = QPointF(x, y)
            end = start + QPointF(math.cos(angle) * length, math.sin(angle) * length)
            middle = (start + end) / 2 + QPointF(-math.sin(angle) * bend, math.cos(angle) * bend)
            path = QPainterPath(start)
            path.quadTo(middle, end)
            for dx in (-size, 0, size):
                for dy in (-size, 0, size):
                    p.drawPath(path.translated(dx, dy))
        p.setPen(Qt.NoPen)
        for n in range(500):
            pale = n % 4 != 0
            color = QColor(light if pale else dark)
            color.setAlpha(int((rnd.randint(30, 80) if pale else rnd.randint(14, 34)) * strength))
            p.setBrush(color)
            r = rnd.uniform(0.3, 0.9)
            p.drawEllipse(QPointF(rnd.uniform(0, size), rnd.uniform(0, size)), r, r)
        p.end()
        return image

    return _tile(("fiber", light, dark, size, strength), build)


def tiled(image, origin):
    """A brush that repeats image, shifted so each block's texture starts somewhere else."""
    brush = QBrush(image)
    brush.setTransform(QTransform.fromTranslate(-origin.x(), -origin.y()))
    return brush


# Hand-cut shapes ------------------------------------------------------------------------------


def wobble(count, rnd, spans=(11.0, 3.5), weights=(0.72, 0.28)):
    """Smooth random values in about -1..1 for count steps along an edge."""
    values = [0.0] * count
    for span, weight in zip(spans, weights):
        knots = [rnd.uniform(-1, 1) for _ in range(int(count / span) + 3)]
        for i in range(count):
            x = i / span
            k = int(x)
            f = x - k
            f = f * f * (3 - 2 * f)
            values[i] += weight * (knots[k] + (knots[k + 1] - knots[k]) * f)
    return values


def resample(points, step, closed):
    """Points every step along a polyline given as (x, y) tuples."""
    if closed and points[0] != points[-1]:
        points = points + [points[0]]
    out = [points[0]]
    walked = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 0:
            continue
        d = step - walked
        while d <= seg:
            t = d / seg
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
            d += step
        walked = seg - (d - step)
    if closed:
        if len(out) > 1 and math.hypot(out[-1][0] - out[0][0], out[-1][1] - out[0][1]) < step * 0.5:
            out.pop()
    elif out[-1] != points[-1]:
        out.append(points[-1])
    return out


def rough(path, rnd, amp=0.8, step=3.0):
    """path with its edges hand-cut: every outline pushed in and out a little, smoothly."""
    out = QPainterPath()
    out.setFillRule(path.fillRule())
    for polygon in path.toSubpathPolygons():
        if polygon.size() < 3:
            continue
        points = resample([(pt.x(), pt.y()) for pt in polygon], step, True)
        count = len(points)
        if count < 4:
            out.addPolygon(polygon)
            continue
        noise = wobble(count, rnd)
        moved = []
        for i, (x, y) in enumerate(points):
            ax, ay = points[i - 1]
            bx, by = points[(i + 1) % count]
            dx, dy = bx - ax, by - ay
            size = math.hypot(dx, dy) or 1.0
            d = amp * noise[i]
            moved.append(QPointF(x - dy / size * d, y + dx / size * d))
        out.addPolygon(QPolygonF(moved))
        out.closeSubpath()
    return out


def carve(points, width, rnd, taper=0.22, swell=0.35, ends=(True, True)):
    """A carved line along points, (x, y) tuples: it swells and thins along its run and
    tapers to a point at each end."""
    count = len(points)
    if count < 2:
        return QPainterPath()
    noise = wobble(count, rnd, spans=(14.0, 4.0), weights=(0.8, 0.2))
    left, right = [], []
    for i, (x, y) in enumerate(points):
        t = i / (count - 1)
        reach = 1.0
        if taper:
            if ends[0]:
                reach = min(reach, t / taper)
            if ends[1]:
                reach = min(reach, (1 - t) / taper)
        half = width / 2 * (0.08 + 0.92 * max(0.0, reach) ** 0.6) * (1 + swell * noise[i])
        ax, ay = points[max(0, i - 1)]
        bx, by = points[min(count - 1, i + 1)]
        dx, dy = bx - ax, by - ay
        size = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / size * half, dx / size * half
        left.append(QPointF(x + nx, y + ny))
        right.append(QPointF(x - nx, y - ny))
    path = QPainterPath()
    path.addPolygon(QPolygonF(left + right[::-1]))
    path.closeSubpath()
    return path


def ring(path, width, rnd, step=3.0, swell=0.4, amp=0.0):
    """A carved line all round each outline of path: a band whose weight varies as a knife
    would leave it. amp > 0 also lets the line wander off the outline a little."""
    out = QPainterPath()
    out.setFillRule(Qt.OddEvenFill)
    for polygon in path.toSubpathPolygons():
        if polygon.size() < 3:
            continue
        points = resample([(pt.x(), pt.y()) for pt in polygon], step, True)
        count = len(points)
        if count < 3:
            continue
        weight = wobble(count, rnd, spans=(9.0, 3.0), weights=(0.75, 0.25))
        drift = wobble(count, rnd) if amp else None
        outer, inner = [], []
        for i, (x, y) in enumerate(points):
            ax, ay = points[i - 1]
            bx, by = points[(i + 1) % count]
            dx, dy = bx - ax, by - ay
            size = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / size, dx / size
            half = width / 2 * (1 + swell * weight[i])
            shift = amp * drift[i] if drift else 0.0
            outer.append(QPointF(x + nx * (shift + half), y + ny * (shift + half)))
            inner.append(QPointF(x + nx * (shift - half), y + ny * (shift - half)))
        out.addPolygon(QPolygonF(outer))
        out.closeSubpath()
        out.addPolygon(QPolygonF(inner))
        out.closeSubpath()
    return out


def rect_path(x, y, width, height):
    path = QPainterPath()
    path.addRect(QRectF(x, y, width, height))
    return path


def text_path(text, font, box, vertical=False):
    """Glyph outlines of text centred in box, so letters can be printed like any block. A
    vertical text runs top to bottom, one character per line."""
    path = QPainterPath()
    if vertical:
        line = box.height() / max(1, len(text))
        for n, char in enumerate(text):
            glyph = QPainterPath()
            glyph.addText(0, 0, font, char)
            cell = QRectF(box.left(), box.top() + n * line, box.width(), line)
            bounds = glyph.boundingRect()
            path.addPath(glyph.translated(cell.center() - bounds.center()))
        return path
    glyph = QPainterPath()
    glyph.addText(0, 0, font, text)
    bounds = glyph.boundingRect()
    shift = QPointF(box.left() - bounds.left(), box.center().y() - bounds.center().y())
    return glyph.translated(shift)


# The press ------------------------------------------------------------------------------------


class Press:
    """A sheet of paper and the blocks printed on it.

    Coordinates are logical; the sheet itself has ratio device pixels per logical pixel, so
    textures stay fine on scaled displays. dark marks dark paper, where inks are lighter than
    the sheet and lie on top of it rather than multiplying. paper=None starts from a clear
    sheet (for seals and labels laid over something else)."""

    def __init__(self, width, height, paper=None, *, dark=False, ratio=1.0, seed=1849):
        self.width, self.height, self.ratio = width, height, ratio
        self.image = _blank(max(1, round(width * ratio)), max(1, round(height * ratio)))
        self.paper = QColor(paper) if paper else None
        self.dark = dark or paper is None
        self.rnd = random.Random(seed)
        self.bounds = QRect(0, 0, self.image.width(), self.image.height())

    # Paper

    def lay_paper(self, tone=1.0, fibers=1.0):
        """Fill the sheet with washi: a cloudy tone and fibers."""
        if self.paper is None:
            return
        rnd = self.rnd
        p = QPainter(self.image)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.image.width(), self.image.height()
        p.fillRect(self.bounds, self.paper)
        p.setPen(Qt.NoPen)
        dark = self.paper.lightness() < 110
        for _ in range(int(16 * tone)):
            center = QPointF(rnd.uniform(0, w), rnd.uniform(0, h))
            r = max(w, h) * rnd.uniform(0.12, 0.4)
            cloud = QRadialGradient(center, r)
            shade = QColor("#ffffff" if rnd.random() < 0.5 else ("#000000" if dark else "#6b4a1e"))
            shade.setAlpha(rnd.randint(6, 18))
            cloud.setColorAt(0, shade)
            shade.setAlpha(0)
            cloud.setColorAt(1, shade)
            p.setBrush(QBrush(cloud))
            p.drawEllipse(center, r, r)
        if fibers:
            p.setOpacity(fibers)
            light = "#ffffff" if not dark else mix(self.paper.name(), "#ffffff", 0.35)
            p.fillRect(
                self.bounds, tiled(fiber_tile(light), QPointF(rnd.uniform(0, 256), rnd.uniform(0, 256)))
            )
            p.setOpacity(1)
        p.end()

    # Inks

    def ink(self, color, over=None):
        """The ink that shows as color once pressed: on light paper inks multiply, so the
        ink is the color divided by what it lands on."""
        color = QColor(color)
        if self.dark:
            return color
        under = QColor(over) if over else self.paper
        return QColor(
            min(255, round(255 * color.red() / max(1, under.red()))),
            min(255, round(255 * color.green() / max(1, under.green()))),
            min(255, round(255 * color.blue() / max(1, under.blue()))),
        )

    def bokashi(self, start, end, stops, over=None):
        """A wiped gradation: stops are (position, color, alpha 0..1)."""
        fade = QLinearGradient(start, end)
        for at, color, alpha in stops:
            ink = self.ink(color, over)
            ink.setAlphaF(max(0.0, min(1.0, alpha)))
            fade.setColorAt(at, ink)
        return QBrush(fade)

    # Printing

    def block(
        self,
        shapes=(),
        color=None,
        *,
        brush=None,
        paint=None,
        area=None,
        cuts=(),
        grain=0.22,
        mottle=0.3,
        speckle=0.45,
        edge=0.3,
        register=1.0,
        mode=None,
        over=None,
    ):
        """Print one block. shapes are filled with color (or brush); paint(painter) may draw
        more, inside area. cuts are carved away, leaving bare paper."""
        if area is None:
            area = QRectF()
            for shape in shapes:
                area = area.united(shape.boundingRect())
        if area.isEmpty():
            return
        r = self.ratio
        device = QRectF(area.left() * r, area.top() * r, area.width() * r, area.height() * r)
        device = device.adjusted(-4, -4, 4, 4).toAlignedRect().intersected(self.bounds)
        if device.isEmpty():
            return
        rnd = self.rnd
        layer = _blank(device.width(), device.height())
        p = QPainter(layer)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(-device.left(), -device.top())
        p.scale(r, r)
        ink = brush if brush is not None else self.ink(color, over)
        p.setPen(Qt.NoPen)
        p.setBrush(ink)
        for shape in shapes:
            p.drawPath(shape)
        if paint is not None:
            paint(p)
        if edge and color is not None:
            # Ink gathers where the block's surface ends.
            p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            rim = self.ink(color, over).darker(125 if not self.dark else 108)
            rim.setAlphaF(edge)
            p.setPen(QPen(rim, 1.8))
            p.setBrush(Qt.NoBrush)
            for shape in shapes:
                p.drawPath(shape)
            p.setPen(Qt.NoPen)
        p.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        p.setBrush(QColor(0, 0, 0))
        for cut in cuts:
            p.drawPath(cut)
        # Texture in device pixels.
        p.resetTransform()
        full = QRectF(0, 0, device.width(), device.height())
        spot = QPointF(rnd.uniform(0, 1024), rnd.uniform(0, 512))
        if grain:
            p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            p.setOpacity(grain)
            p.fillRect(full, tiled(grain_tile(), spot))
            p.setCompositionMode(QPainter.CompositionMode_DestinationOut)
            p.setOpacity(grain * 0.7)
            p.fillRect(full, tiled(grain_tile(), spot + QPointF(377, 91)))
        p.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        if mottle:
            p.setOpacity(mottle)
            p.fillRect(full, tiled(mottle_tile(), spot * 0.7))
        if speckle:
            p.setOpacity(speckle)
            p.fillRect(full, tiled(speckle_tile(), spot * 1.3))
        p.end()
        shift = QPointF(rnd.uniform(-1, 1), rnd.uniform(-1, 1)) * (register * r)
        sheet = QPainter(self.image)
        sheet.setCompositionMode(mode if mode is not None else (OVER if self.dark else MULTIPLY))
        sheet.drawImage(QPointF(device.left(), device.top()) + shift, layer)
        sheet.end()

    def outline(self, shapes, color, width, *, amp=None, **kw):
        """Key lines around shapes, cut by hand so they vary in weight."""
        amp = width * 0.25 if amp is None else amp
        lines = []
        for shape in shapes:
            box = shape.boundingRect()
            step = 1.6 if max(box.width(), box.height()) < 60 else 3.0
            lines.append(ring(shape, width, self.rnd, step=step, amp=amp))
        kw.setdefault("grain", 0.1)
        kw.setdefault("mottle", 0.12)
        kw.setdefault("speckle", 0.25)
        kw.setdefault("edge", 0)
        kw.setdefault("register", 0.6)
        self.block(lines, color, **kw)

    def lines(self, polylines, color, width, *, taper=0.22, swell=0.35, **kw):
        """Carved lines along polylines of (x, y) points, printed as one block."""
        paths = [
            carve(resample(list(points), 2.5, False), width, self.rnd, taper=taper, swell=swell)
            for points in polylines
            if len(points) > 1
        ]
        kw.setdefault("grain", 0.1)
        kw.setdefault("mottle", 0.15)
        kw.setdefault("speckle", 0.3)
        kw.setdefault("edge", 0)
        kw.setdefault("register", 0.6)
        self.block(paths, color, **kw)

    def finish(self, fibers=0.0):
        """The finished sheet; fibers > 0 lays the paper's fibers back over the inks, as they
        show through in a real print."""
        if fibers and self.paper is not None:
            p = QPainter(self.image)
            p.setOpacity(fibers)
            light = "#ffffff" if not self.dark else mix(self.paper.name(), "#ffffff", 0.3)
            spot = QPointF(self.rnd.uniform(0, 256), self.rnd.uniform(0, 256))
            p.fillRect(self.bounds, tiled(fiber_tile(light, strength=0.8), spot))
            p.end()
        return self.image
