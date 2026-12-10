"""Woodblock art for the Ukiyo-e theme, painted in code.

The window's background is a print: washi paper, a sky shaded from the top, mist bands, a
red sun, a distant Fuji, plovers and a breaking wave with clawed foam. The navigation rail
carries the seigaiha wave pattern and a seal, and the masthead a title slip naming the page
in Japanese. Every color comes from the theme palette, so each scheme (and custom colors)
recolors the art, and nothing is read from disk. Only the Ukiyo-e theme installs it.
"""

from __future__ import annotations

import math
import random
import weakref
from datetime import date

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)

from .theme import CURRENT, icon, mix, pick_font

MODE = "ukiyoe"
# How strongly the print shows behind the pages: enough to be seen, faint enough to read over.
STRENGTH = {"light": 0.7, "dark": 0.66}
REBUILD_MS = 120
PAGE_NAMES = {
    "Today": "今日",
    "Projects": "案件",
    "Tickets": "札",
    "Code": "コード",
    "Translate": "翻訳",
    "Calendar": "暦",
    "Time": "時間",
    "Assistant": "助手",
    "Notes": "帳面",
    "Receipts": "領収",
    "Settings": "設定",
}
DIGITS = "〇一二三四五六七八九"
WEEKDAYS = "月火水木金土日"
BRUSH_FONTS = ("HGSeikaishotaiPRO", "HGGyoshotai", "Yu Mincho", "Noto Serif CJK JP", "MS Mincho")


def active():
    return CURRENT.get("mode") == MODE


def kanji_number(n):
    """1 to 99 in kanji numerals: 十, 十二, 二十, 三十一."""
    tens, ones = divmod(n, 10)
    text = ("" if tens < 2 else DIGITS[tens]) + ("十" if tens else "")
    return text + (DIGITS[ones] if ones else "")


def kanji_date(day):
    """十二月十日（木）"""
    return "%s月%s日（%s）" % (kanji_number(day.month), kanji_number(day.day), WEEKDAYS[day.weekday()])


def colors(c=None):
    """The print's inks, mixed from the palette."""
    c = c or CURRENT
    dark = c.get("dark", False)
    paper, ink, accent = c["panel"], c["text"], c["accent"]
    return {
        "dark": dark,
        "ground": c["bg"],
        "paper": paper,
        "ink": ink,
        "deep": mix(accent, c["rail"] if dark else ink, 0.42),
        "indigo": accent,
        "mid": mix(accent, paper, 0.3),
        "pale": mix(accent, paper, 0.62),
        "foam": mix(ink, paper, 0.12) if dark else mix(paper, "#ffffff", 0.55),
        "edge": mix(accent, c["bg"] if dark else ink, 0.55),
        "sun": mix(c["warning"], ink, 0.25) if dark else c["danger"],
        "seal": c["danger"],
        "mist": mix(c["warning"], c["bg"], 0.5),
        "rail": c["rail"],
        "rail_wave": mix(c["rail"], mix(accent, "#ffffff", 0.35), 0.32),
        "rail_ink": mix(paper, "#ffffff", 0.3) if not dark else ink,
    }


# Paper ----------------------------------------------------------------------------------------

_PAPER = {}


def paper_tile(ground, ink, size=192):
    """A seamless washi tile: long pale fibers and fine specks over the ground color."""
    key = (ground, ink, size)
    if key in _PAPER:
        return _PAPER[key]
    image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor(ground))
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    rnd = random.Random(11)
    light = QColor(mix(ground, "#ffffff", 0.6))
    dark = QColor(ink)
    for n in range(90):
        x, y = rnd.uniform(0, size), rnd.uniform(0, size)
        length = rnd.uniform(10, 46)
        angle = rnd.uniform(0, math.tau)
        bend = rnd.uniform(-8, 8)
        color = QColor(light if n % 3 else dark)
        color.setAlpha(rnd.randint(40, 90) if n % 3 else rnd.randint(8, 16))
        pen = QPen(color, rnd.uniform(0.5, 1.1))
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        for dx in (-size, 0, size):
            for dy in (-size, 0, size):
                start = QPointF(x + dx, y + dy)
                end = start + QPointF(math.cos(angle) * length, math.sin(angle) * length)
                middle = (start + end) / 2 + QPointF(-math.sin(angle) * bend, math.cos(angle) * bend)
                path = QPainterPath(start)
                path.quadTo(middle, end)
                p.drawPath(path)
    p.setPen(Qt.NoPen)
    for n in range(700):
        color = QColor(dark if n % 4 == 0 else light)
        color.setAlpha(rnd.randint(10, 26) if n % 4 == 0 else rnd.randint(30, 70))
        p.setBrush(color)
        r = rnd.uniform(0.3, 0.9)
        p.drawEllipse(QPointF(rnd.uniform(0, size), rnd.uniform(0, size)), r, r)
    p.end()
    tile = QPixmap.fromImage(image)
    _PAPER[key] = tile
    return tile


def paper_brush(role="panel"):
    return QBrush(paper_tile(CURRENT[role], CURRENT["text"]))


def ground(role, alpha=205):
    """A painted view's background: the role's color, see-through under Ukiyo-e so the print
    shows behind it."""
    color = QColor(CURRENT[role])
    if active():
        color.setAlpha(alpha)
    return color


def veil(p, rect, role="bg", alpha=150):
    """Under Ukiyo-e, lay see-through paper under a painted view that has no background of its
    own, so the print stays faint behind its text. Other themes paint nothing here."""
    if active():
        p.fillRect(rect, ground(role, alpha))


# Seigaiha -------------------------------------------------------------------------------------


def seigaiha(p, rect, fill, line, radius=11.0, rings=4, width=1.0):
    """Blue-sea waves: rows of fanned rings, each row tucked under the next."""
    p.save()
    p.setClipRect(rect)
    pen = QPen(QColor(line), width)
    step_y = radius / 2
    rows = int(rect.height() / step_y) + 4
    cols = int(rect.width() / (2 * radius)) + 3
    for row in range(rows):
        y = rect.top() - radius + row * step_y
        shift = radius if row % 2 else 0
        for col in range(cols):
            x = rect.left() - radius + shift + col * 2 * radius
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(fill))
            p.drawEllipse(QPointF(x, y), radius, radius)
            p.setBrush(Qt.NoBrush)
            p.setPen(pen)
            for ring in range(rings):
                r = radius * (1 - ring / rings) - width
                if r > 0.8:
                    p.drawEllipse(QPointF(x, y), r, r)
    p.restore()


# The breaking wave ----------------------------------------------------------------------------


class Wave:
    """A wave rising from the left and curling to the right into a lip of clawed foam.

    The crest follows a tightening spiral around center, from start_deg (the back of the
    wave, on the left) over the top to end_deg (the lip, hanging down at the front). Under the
    lip the front face drops away to the trough, leaving a hollow."""

    def __init__(self, base_left, trough, center, radius, start_deg=165, end_deg=-98, face_from=0.4):
        self.left, self.right = base_left, trough
        self.center, self.radius = center, radius
        self.start, self.end = math.radians(start_deg), math.radians(end_deg)
        self.face_from = face_from

    def outer_r(self, s):
        return self.radius * (1 - 0.58 * s**1.1)

    def thickness(self, s):
        return self.radius * (0.5 * (1 - s) ** 1.1 + 0.05)

    def angle(self, s):
        return self.start + (self.end - self.start) * s

    def point(self, s, inset=0.0):
        a = self.angle(s)
        r = self.outer_r(s) - inset * self.thickness(s)
        return QPointF(self.center.x() + r * math.cos(a), self.center.y() - r * math.sin(a))

    def normal(self, s):
        a = self.angle(s)
        return QPointF(math.cos(a), -math.sin(a))

    def tangent(self, s):
        # The direction the crest travels: clockwise on screen.
        a = self.angle(s)
        return QPointF(math.sin(a), math.cos(a))

    def body(self, steps=100):
        r = self.radius
        path = QPainterPath(self.left)
        top = self.point(0)
        path.cubicTo(
            QPointF(self.left.x() + (top.x() - self.left.x()) * 0.5, self.left.y() - r * 0.1),
            QPointF(top.x() - r * 0.3, top.y() + r * 0.9),
            top,
        )
        for n in range(1, steps + 1):
            path.lineTo(self.point(n / steps))
        cut = int(steps * self.face_from)
        for n in range(steps, cut - 1, -1):
            path.lineTo(self.point(n / steps, 1.0))
        face = self.point(cut / steps, 1.0)
        path.cubicTo(
            QPointF(face.x() - r * 0.12, face.y() + r * 1.1),
            QPointF(self.right.x() - r * 1.1, self.right.y() - r * 0.15),
            self.right,
        )
        path.lineTo(self.left)
        path.closeSubpath()
        return path

    def foam(self, steps=90, depth=0.3, start=0.03, stop=0.99):
        path = QPainterPath(self.point(start))
        for n in range(1, steps + 1):
            path.lineTo(self.point(start + (stop - start) * n / steps))
        for n in range(steps, -1, -1):
            t = start + (stop - start) * n / steps
            # The foam's lower edge ripples gently.
            path.lineTo(self.point(t, depth + 0.05 * math.sin(n * 0.9)))
        path.closeSubpath()
        return path

    def claws(self, rnd, groups=10, start=0.3, stop=1.0):
        """Fingers of foam reaching forward from the crest and curling back, in clusters of
        three, finer towards the lip."""
        paths = []
        for g in range(groups):
            t = start + (stop - start) * g / (groups - 1)
            length = self.radius * (0.3 - 0.17 * t) * rnd.uniform(0.85, 1.1)
            for k, share in enumerate((1.0, 0.72, 0.5)):
                at = min(1.0, t + k * 0.022 * (1.2 - t))
                paths.append(tendril(self.point(at, 0.05), self.normal(at), self.tangent(at), length * share))
        return paths

    def stripes(self, count=4):
        """Fine carved lines following the curl, as on a woodblock."""
        paths = []
        for n in range(count):
            inset = 0.42 + 0.5 * n / max(1, count - 1)
            path = QPainterPath(self.point(0.0, inset))
            for k in range(1, 61):
                path.lineTo(self.point(0.85 * k / 60, inset))
            paths.append(path)
        return paths

    def back_stripes(self, count=7):
        paths = []
        top = self.point(0)
        r = self.radius
        for n in range(1, count + 1):
            shift = r * 0.2 * n
            start = QPointF(self.left.x() + shift * 1.3, self.left.y())
            end = QPointF(top.x() + shift * 0.9, top.y() + r * 0.16 * n)
            path = QPainterPath(start)
            path.cubicTo(
                QPointF(start.x() + (end.x() - start.x()) * 0.5, start.y() - r * 0.1),
                QPointF(end.x() - r * 0.3, end.y() + r * 0.9),
                end,
            )
            paths.append(path)
        return paths


def tendril(base, nrm, tan, length, steps=14):
    """A tapered finger of foam: out from the crest, forward, then hooked back down."""
    p0 = base
    p1 = base + nrm * length * 0.62 + tan * length * 0.05
    p2 = base + nrm * length * 0.95 + tan * length * 0.62
    p3 = base + nrm * length * 0.52 + tan * length * 0.92
    spine = []
    for n in range(steps + 1):
        t = n / steps
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3
        spine.append(p0 * a + p1 * b + p2 * c + p3 * d)
    left, right = [], []
    for n, point in enumerate(spine):
        ahead = spine[min(n + 1, steps)] - spine[max(n - 1, 0)]
        size = math.hypot(ahead.x(), ahead.y()) or 1.0
        side = QPointF(-ahead.y() / size, ahead.x() / size)
        half = length * 0.13 * (1 - n / steps) ** 0.9 + length * 0.008
        left.append(point + side * half)
        right.append(point - side * half)
    path = QPainterPath(left[0])
    for point in left[1:]:
        path.lineTo(point)
    for point in reversed(right):
        path.lineTo(point)
    path.closeSubpath()
    return path


def paint_wave(p, wave, ink, rnd, spray=60):
    body = wave.body()
    r = wave.radius
    p.save()
    gradient = QLinearGradient(QPointF(0, wave.left.y()), QPointF(0, wave.center.y() - r))
    gradient.setColorAt(0, QColor(ink["deep"]))
    gradient.setColorAt(0.5, QColor(ink["indigo"]))
    gradient.setColorAt(1, QColor(ink["mid"]))
    edge = QPen(QColor(ink["edge"]), max(1.0, r * 0.012))
    edge.setJoinStyle(Qt.RoundJoin)
    p.setPen(edge)
    p.setBrush(QBrush(gradient))
    p.drawPath(body)
    p.setClipPath(body)
    stripe = QPen(QColor(ink["pale"]), max(0.8, r * 0.008))
    stripe.setCapStyle(Qt.RoundCap)
    p.setPen(stripe)
    p.setBrush(Qt.NoBrush)
    for path in wave.stripes() + wave.back_stripes():
        p.drawPath(path)
    # Flecks of foam on the face.
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink["foam"]))
    face = wave.point(wave.face_from, 1.0)
    for _ in range(int(r * 0.25)):
        at = QPointF(face.x() + rnd.uniform(-0.3, 1.4) * r, face.y() + rnd.uniform(0.2, 1.6) * r)
        size = r * rnd.uniform(0.006, 0.016)
        p.drawEllipse(at, size, size)
    p.setClipping(False)
    p.setPen(QPen(QColor(ink["edge"]), max(0.8, r * 0.008)))
    p.setBrush(QColor(ink["foam"]))
    p.drawPath(wave.foam())
    for path in wave.claws(rnd):
        p.drawPath(path)
    # Spray thrown off the lip, finer the further it flies.
    p.setPen(Qt.NoPen)
    for _ in range(spray):
        t = rnd.uniform(0.45, 1.0)
        reach = rnd.uniform(0.12, 0.6) ** 1.4
        at = wave.point(t) + wave.normal(t) * r * reach * 0.9 + wave.tangent(t) * r * reach * 0.8
        size = r * max(0.004, 0.022 * (1 - reach) * rnd.uniform(0.5, 1.2))
        p.drawEllipse(at, size, size)
    p.restore()


def paint_swells(p, rect, ink, rnd, rows=3):
    """Low waves across the foreground, each row with a white crest line."""
    p.save()
    for row in range(rows):
        height = rect.height() * (0.34 + 0.18 * row)
        top = rect.bottom() - height
        span = rect.width() / (4.5 + row * 1.5)
        path = QPainterPath(QPointF(rect.left(), rect.bottom()))
        crest = QPainterPath()
        x = rect.left() - rnd.uniform(0, span)
        path.lineTo(x, top + height * 0.4)
        crest.moveTo(x, top + height * 0.4)
        while x < rect.right() + span:
            peak = top + height * rnd.uniform(0.05, 0.25)
            nxt = x + span * rnd.uniform(0.85, 1.15)
            path.cubicTo(
                QPointF(x + span * 0.35, peak),
                QPointF(x + span * 0.62, peak),
                QPointF(nxt, top + height * 0.42),
            )
            crest.cubicTo(
                QPointF(x + span * 0.35, peak),
                QPointF(x + span * 0.62, peak),
                QPointF(nxt, top + height * 0.42),
            )
            x = nxt
        path.lineTo(x, rect.bottom())
        path.closeSubpath()
        fill = mix(ink["indigo"], ink["deep"], row / max(1, rows - 1))
        p.setPen(QPen(QColor(ink["edge"]), 1.0))
        p.setBrush(QColor(fill))
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
        foam = QPen(QColor(ink["foam"]), 2.2 + row)
        foam.setCapStyle(Qt.RoundCap)
        p.setPen(foam)
        p.drawPath(crest)
        p.setPen(QPen(QColor(ink["pale"]), 1.0))
        p.drawPath(crest.translated(0, 6 + 3 * row))
    p.restore()


def paint_fuji(p, base, width, ink):
    """A small, distant Fuji with a snowcap that runs down in streaks."""
    height = width * 0.38
    left, right = QPointF(base.x() - width / 2, base.y()), QPointF(base.x() + width / 2, base.y())
    top_left = QPointF(base.x() - width * 0.07, base.y() - height)
    top_right = QPointF(base.x() + width * 0.07, base.y() - height)
    mountain = QPainterPath(left)
    mountain.cubicTo(
        QPointF(left.x() + width * 0.25, base.y() - height * 0.12),
        QPointF(top_left.x() - width * 0.08, top_left.y() + height * 0.2),
        top_left,
    )
    mountain.lineTo(top_right)
    mountain.cubicTo(
        QPointF(top_right.x() + width * 0.08, top_right.y() + height * 0.2),
        QPointF(right.x() - width * 0.25, base.y() - height * 0.12),
        right,
    )
    mountain.closeSubpath()
    p.save()
    p.setPen(QPen(QColor(ink["edge"]), 1.0))
    p.setBrush(QColor(ink["mid"]))
    p.drawPath(mountain)
    p.setClipPath(mountain)
    snow = QPainterPath(QPointF(base.x() - width * 0.5, top_left.y() - 4))
    snow.lineTo(base.x() + width * 0.5, top_left.y() - 4)
    snow.lineTo(base.x() + width * 0.5, base.y() - height * 0.62)
    teeth = 15
    for n in range(teeth, -1, -1):
        x = base.x() - width * 0.5 + width * n / teeth
        # Snow runs further down the gullies near the middle of the slope.
        reach = 0.5 + 0.22 * (1 - abs(n / teeth - 0.5) * 2)
        depth = height * (reach if n % 2 else 0.9 - 0.1 * (n % 4))
        snow.lineTo(x, base.y() - min(depth, height * 0.86))
    snow.closeSubpath()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink["foam"]))
    p.drawPath(snow)
    p.restore()


def paint_mist(p, rect, ink, rnd, bands):
    """Kasumi: flat bands of mist with stepped ends, as painters used to divide a scene."""
    p.save()
    color = QColor(ink["mist"])
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    for x, y, w in bands:
        h = rect.height() * 0.032
        left = rect.left() + rect.width() * x
        top = rect.top() + rect.height() * y
        width = rect.width() * w
        path = QPainterPath()
        path.addRoundedRect(QRectF(left, top, width, h), h / 2, h / 2)
        step = QPainterPath()
        step.addRoundedRect(QRectF(left + width * 0.18, top - h * 0.75, width * 0.55, h), h / 2, h / 2)
        tail = QPainterPath()
        tail.addRoundedRect(QRectF(left + width * 0.42, top + h * 0.8, width * 0.48, h * 0.9), h / 2, h / 2)
        p.drawPath(path.united(step).united(tail))
    p.restore()


def plover(p, at, size, facing=-1):
    """Chidori: a plover in flight, body and head with two wings swept back."""
    f = facing
    body = QPainterPath()
    body.addEllipse(at, size * 0.36, size * 0.17)
    body.addEllipse(at + QPointF(f * size * 0.34, -size * 0.06), size * 0.13, size * 0.12)
    tail = QPainterPath(at + QPointF(-f * size * 0.3, -size * 0.04))
    tail.lineTo(at + QPointF(-f * size * 0.62, -size * 0.12))
    tail.lineTo(at + QPointF(-f * size * 0.3, size * 0.08))
    tail.closeSubpath()
    near = QPainterPath(at + QPointF(f * size * 0.1, -size * 0.06))
    near.quadTo(at + QPointF(-f * size * 0.05, -size * 0.55), at + QPointF(-f * size * 0.5, -size * 0.78))
    near.quadTo(at + QPointF(-f * size * 0.18, -size * 0.3), at + QPointF(-f * size * 0.16, size * 0.02))
    near.closeSubpath()
    far = QPainterPath(at + QPointF(f * size * 0.04, -size * 0.02))
    far.quadTo(at + QPointF(f * size * 0.2, -size * 0.42), at + QPointF(f * size * 0.02, -size * 0.66))
    far.quadTo(at + QPointF(-f * size * 0.05, -size * 0.3), at + QPointF(-f * size * 0.12, 0))
    far.closeSubpath()
    p.drawPath(body.united(tail).united(near).united(far))


def paint_plovers(p, rect, ink, rnd, count=5):
    """A small flock of plovers crossing the sky."""
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink["ink"]))
    for n in range(count):
        x = rect.left() + rect.width() * (n + rnd.uniform(0.1, 0.9)) / count
        y = rect.top() + rect.height() * rnd.uniform(0.1, 0.9)
        plover(p, QPointF(x, y), rnd.uniform(11, 16))
    p.restore()


def paint_scene(p, rect, c=None, strength=None):
    """The whole print, for a background of the given size."""
    ink = colors(c)
    rnd = random.Random(1849)
    strength = STRENGTH["dark" if ink["dark"] else "light"] if strength is None else strength
    p.save()
    p.fillRect(rect, paper_brush("bg") if c is None else QBrush(paper_tile(c["bg"], c["text"])))
    # Shade the sky from the top edge, as printers did with a wiped block.
    sky = QLinearGradient(QPointF(0, rect.top()), QPointF(0, rect.top() + rect.height() * 0.36))
    top = QColor(ink["indigo"])
    top.setAlphaF(0.4 * strength)
    clear = QColor(ink["indigo"])
    clear.setAlpha(0)
    sky.setColorAt(0, top)
    sky.setColorAt(1, clear)
    p.fillRect(rect, QBrush(sky))
    layer = QImage(int(rect.width()), int(rect.height()), QImage.Format_ARGB32_Premultiplied)
    layer.fill(Qt.transparent)
    art = QPainter(layer)
    art.setRenderHint(QPainter.Antialiasing)
    art.translate(-rect.left(), -rect.top())
    w, h = rect.width(), rect.height()
    unit = min(h, w * 0.8)
    # Sun, or moon on the night scheme.
    sun = QPointF(rect.left() + w * 0.8, rect.top() + h * 0.2)
    radius = unit * 0.075
    glow = QRadialGradient(sun, radius * 2.4)
    halo = QColor(ink["sun"])
    halo.setAlpha(60)
    glow.setColorAt(0, halo)
    halo.setAlpha(0)
    glow.setColorAt(1, halo)
    art.setPen(Qt.NoPen)
    art.setBrush(QBrush(glow))
    art.drawEllipse(sun, radius * 2.4, radius * 2.4)
    art.setBrush(QColor(ink["sun"]))
    art.drawEllipse(sun, radius, radius)
    paint_mist(art, rect, ink, rnd, [(0.56, 0.28, 0.36)])
    paint_plovers(art, QRectF(rect.left() + w * 0.5, rect.top() + h * 0.08, w * 0.2, h * 0.12), ink, rnd)
    # Fuji far off, between the waves.
    paint_fuji(art, QPointF(rect.left() + w * 0.6, rect.top() + h * 0.89), unit * 0.36, ink)
    # A smaller wave to the right, then the great wave on the left.
    small = unit * 0.1
    x = rect.left() + w * 0.76
    paint_wave(
        art,
        Wave(
            QPointF(x - small * 0.8, rect.bottom()),
            QPointF(x + small * 3.4, rect.bottom()),
            QPointF(x + small * 1.2, rect.bottom() - small * 2.1),
            small,
        ),
        ink,
        rnd,
        spray=24,
    )
    big = unit * 0.25
    paint_wave(
        art,
        Wave(
            QPointF(rect.left() - big * 0.5, rect.bottom()),
            QPointF(rect.left() + big * 3.6, rect.bottom()),
            QPointF(rect.left() + big * 1.35, rect.bottom() - big * 2.35),
            big,
        ),
        ink,
        rnd,
        spray=90,
    )
    paint_swells(art, QRectF(rect.left(), rect.bottom() - unit * 0.12, w, unit * 0.12), ink, rnd)
    art.end()
    p.setOpacity(strength)
    p.drawImage(QPointF(rect.left(), rect.top()), layer)
    p.restore()


def paint_seal(p, rect, text, c=None, font=None):
    """A vermilion seal with white characters, worn a little at the edges like a stamp."""
    ink = colors(c)
    rnd = random.Random(len(text) * 31 + int(rect.width()))
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink["seal"]))
    p.drawRoundedRect(rect, rect.width() * 0.08, rect.width() * 0.08)
    inner = rect.adjusted(rect.width() * 0.1, rect.height() * 0.1, -rect.width() * 0.1, -rect.height() * 0.1)
    p.setPen(QPen(QColor(ink["paper"]), max(0.8, rect.width() * 0.04)))
    p.setBrush(Qt.NoBrush)
    p.drawRect(inner)
    face = QFont(font or pick_font(*BRUSH_FONTS))
    face.setPixelSize(max(6, int(inner.height() / max(1, len(text)) * 0.86)))
    face.setBold(True)
    p.setFont(face)
    p.setPen(QColor(ink["paper"]))
    line = inner.height() / max(1, len(text))
    for n, char in enumerate(text):
        p.drawText(QRectF(inner.left(), inner.top() + n * line, inner.width(), line), Qt.AlignCenter, char)
    # Worn edges: paper showing through in specks.
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ink["paper"]))
    for _ in range(int(rect.width() * 0.6)):
        side = rnd.randrange(4)
        t = rnd.uniform(0, 1)
        x = rect.left() + (t * rect.width() if side < 2 else (0 if side == 2 else rect.width()))
        y = rect.top() + (t * rect.height() if side >= 2 else (0 if side == 0 else rect.height()))
        r = rnd.uniform(0.3, rect.width() * 0.035)
        p.drawEllipse(QPointF(x, y), r, r)
    p.restore()


def paint_cartouche(p, rect, title, subtitle, c=None):
    """The title slip of a print: a framed paper label."""
    ink = colors(c)
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QBrush(paper_tile(ink["paper"], ink["ink"])) if c else paper_brush("panel"))
    p.setPen(QPen(QColor(ink["ink"]), 1.2))
    p.drawRect(rect)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(ink["ink"]), 0.6))
    p.drawRect(rect.adjusted(2.5, 2.5, -2.5, -2.5))
    face = QFont(pick_font(*BRUSH_FONTS))
    face.setPixelSize(max(8, int(rect.height() * 0.56)))
    p.setFont(face)
    p.setPen(QColor(ink["ink"]))
    seal = QRectF(rect.right() - rect.height() + 3, rect.top() + 4, rect.height() - 8, rect.height() - 8)
    text_rect = QRectF(rect.left() + 10, rect.top(), seal.left() - rect.left() - 16, rect.height())
    title_width = p.fontMetrics().horizontalAdvance(title)
    p.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, title)
    small = QFont(face)
    small.setPixelSize(max(7, int(rect.height() * 0.36)))
    p.setFont(small)
    p.setPen(QColor((c or CURRENT)["muted"]))
    p.drawText(text_rect.adjusted(title_width + 10, 1, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, subtitle)
    p.restore()
    paint_seal(p, seal, "日", c)


def cartouche_width(height, title, subtitle):
    """How wide the title slip needs to be for its text and seal."""
    face = QFont(pick_font(*BRUSH_FONTS))
    face.setPixelSize(max(8, int(height * 0.56)))
    small = QFont(face)
    small.setPixelSize(max(7, int(height * 0.36)))
    return (
        QFontMetrics(face).horizontalAdvance(title)
        + QFontMetrics(small).horizontalAdvance(subtitle)
        + height
        + 30
    )


def paint_rail(p, rect, c=None):
    ink = colors(c)
    p.save()
    p.fillRect(rect, QColor(ink["rail"]))
    seigaiha(p, rect, ink["rail"], ink["rail_wave"], radius=10.5, rings=4, width=0.9)
    # A darker wash towards the bottom, so the settings button sits on calm water.
    fade = QLinearGradient(QPointF(0, rect.top()), QPointF(0, rect.bottom()))
    calm = QColor(ink["rail"])
    calm.setAlpha(0)
    fade.setColorAt(0.55, calm)
    calm.setAlpha(170)
    fade.setColorAt(1, calm)
    p.fillRect(rect, QBrush(fade))
    p.restore()


def paint_band(p, rect, c=None, edge="bottom"):
    """Masthead and footer: paper with a double rule like a print's border."""
    ink = colors(c)
    p.save()
    p.fillRect(rect, QBrush(paper_tile(ink["paper"], ink["ink"])) if c else paper_brush("panel"))
    y = rect.bottom() - 3.5 if edge == "bottom" else rect.top() + 0.5
    p.setPen(QPen(QColor(ink["ink"]), 1.0))
    p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
    p.setPen(QPen(QColor(ink["indigo"]), 2.0))
    p.drawLine(QPointF(rect.left(), y + 3), QPointF(rect.right(), y + 3))
    p.restore()


# Installing the art on the window -------------------------------------------------------------


class Scenery(QObject):
    """Paints the print behind the window's central widget, the rail and the bands. Installed
    as an event filter, so the widgets keep their own painting on top (their backgrounds are
    see-through under this theme)."""

    def __init__(self, window, outer, rail, masthead, footer, gap):
        super().__init__(outer)
        self.window = weakref.ref(window)
        self.outer, self.rail, self.masthead, self.footer = outer, rail, masthead, footer
        self.gap = gap
        self.scene = None
        self.scene_key = None
        self.rail_cache = None
        self.rebuild = QTimer(self)
        self.rebuild.setSingleShot(True)
        self.rebuild.setInterval(REBUILD_MS)
        self.rebuild.timeout.connect(self.refresh_scene)
        # The slip shows today's date: look once a minute whether the day has turned.
        self.day = date.today()
        self.clock = QTimer(self)
        self.clock.setInterval(60_000)
        self.clock.timeout.connect(self.check_day)
        self.clock.start()
        for widget in (outer, rail, masthead, footer):
            widget.installEventFilter(self)

    def palette_key(self):
        return tuple(CURRENT.get(k) for k in ("bg", "panel", "text", "accent", "danger", "rail", "warning"))

    def check_day(self):
        if date.today() != self.day:
            self.day = date.today()
            self.masthead.update()

    def refresh_scene(self):
        if self.build_scene():
            self.outer.update()

    def build_scene(self):
        """Draw the print for the current size; False while the window is too small to draw."""
        size = self.outer.size()
        if size.width() < 10 or size.height() < 10:
            return False
        ratio = self.outer.devicePixelRatioF()
        pixmap = QPixmap(QSize(int(size.width() * ratio), int(size.height() * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        paint_scene(p, QRectF(0, 0, size.width(), size.height()))
        p.end()
        self.scene = pixmap
        self.scene_key = (size.width(), size.height(), self.palette_key())
        return True

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Paint:
            if watched is self.outer:
                self.paint_outer()
            elif watched is self.rail:
                self.paint_rail()
            elif watched is self.masthead:
                self.paint_masthead()
            elif watched is self.footer:
                p = QPainter(self.footer)
                paint_band(p, QRectF(self.footer.rect()), edge="top")
                p.end()
        elif kind == QEvent.Resize and watched is self.outer:
            if self.scene is not None:
                self.rebuild.start()
        return False

    def paint_outer(self):
        size = self.outer.size()
        key = (size.width(), size.height(), self.palette_key())
        if (self.scene is None or self.scene_key[2] != key[2]) and not self.build_scene():
            return
        p = QPainter(self.outer)
        if self.scene_key != key:
            # While the window is being resized, stretch the last print until it is redrawn.
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(self.outer.rect(), self.scene)
        else:
            p.drawPixmap(0, 0, self.scene)
        p.end()

    def paint_rail(self):
        size = self.rail.size()
        key = (size.width(), size.height(), self.palette_key())
        if self.rail_cache is None or self.rail_cache[0] != key:
            pixmap = QPixmap(size * self.rail.devicePixelRatioF())
            pixmap.setDevicePixelRatio(self.rail.devicePixelRatioF())
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.Antialiasing)
            paint_rail(painter, QRectF(0, 0, size.width(), size.height()))
            painter.end()
            self.rail_cache = (key, pixmap)
        p = QPainter(self.rail)
        p.drawPixmap(0, 0, self.rail_cache[1])
        p.end()

    def paint_masthead(self):
        p = QPainter(self.masthead)
        rect = QRectF(self.masthead.rect())
        paint_band(p, rect, edge="bottom")
        window = self.window()
        left, right = self.gap
        try:
            start = left.geometry().right() + 14
            end = right.geometry().left() - 14
        except RuntimeError:
            p.end()
            return
        height = min(26.0, rect.height() - 9)
        page = getattr(window, "page", "Today") if window else "Today"
        title = PAGE_NAMES.get(page, "日々")
        subtitle = kanji_date(self.day)
        width = cartouche_width(height, title, subtitle)
        if end - start >= width:
            x = start + (end - start - width) / 2
            paint_cartouche(p, QRectF(x, (rect.height() - 3 - height) / 2, width, height), title, subtitle)
        p.end()


def dress(window, outer, rail, masthead, footer, gap, mark, nav, washed=()):
    """Install the print on a freshly built window shell when the Ukiyo-e theme is on.

    washed widgets (the page area) draw the style sheet's paper wash over the print."""
    if not active():
        return None
    scenery = Scenery(window, outer, rail, masthead, footer, gap)
    for widget in washed:
        widget.setAttribute(Qt.WA_StyledBackground, True)
    ink = colors()
    # A seal in place of the logo, and icons in paper white on the indigo rail.
    seal = QPixmap(QSize(30, 30) * mark.devicePixelRatioF())
    seal.setDevicePixelRatio(mark.devicePixelRatioF())
    seal.fill(Qt.transparent)
    p = QPainter(seal)
    paint_seal(p, QRectF(1, 1, 28, 28), "日")
    p.end()
    mark.setPixmap(seal)
    mark.setToolTip("DayFrame")
    for button in nav.values():
        glyph = button.property("glyph")
        if glyph:
            button.setIcon(icon(glyph, ink["rail_ink"]))
        # Show the page's Japanese name on the slip as soon as the page changes.
        button.toggled.connect(lambda _checked, m=masthead: m.update())
    return scenery
