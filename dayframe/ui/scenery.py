"""The Ukiyo-e theme's art: a real woodblock print behind the pages, and printed chrome.

Each color scheme hangs a public-domain print from The Met's Open Access collection, kept in
resources/prints and credited in docs/operations/THIRD_PARTY.md: Hokusai's Great Wave for
Ai-zuri, Hodogaya's pines for Matsu, the lake at Misaka in grayscale for Sumi-e, Hiroshige's
snowy evening at Kanbara dimmed for the Yoru night print, and the Red Fuji for Aka-Fuji. The
print is cut to cover the page area around a focus point, so the wave or the mountain stays in
view whatever the window's shape.

The navigation rail is indigo with the seigaiha pattern, the bands above and below the pages are
paper with a double rule, and the top band carries a title slip naming the page in Japanese.
Those are pressed with woodblock.Press in the theme palette's colors. Only the Ukiyo-e theme
installs any of it.
"""

from __future__ import annotations

import random
import weakref
from datetime import date
from importlib.resources import files

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
    QTransform,
)

from .theme import CURRENT, icon, mix, pick_font
from .woodblock import OVER, Press, fiber_tile, rect_path, rough, text_path

MODE = "ukiyoe"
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
    "Knowledge": "知識",
    "Receipts": "領収",
    "Settings": "設定",
}
DIGITS = "〇一二三四五六七八九"
WEEKDAYS = "月火水木金土日"
BRUSH_FONTS = ("HGSeikaishotaiPRO", "HGGyoshotai", "Yu Mincho", "Noto Serif CJK JP", "MS Mincho")
# Each scheme's print: its file in resources/prints, how it is shown ("ink" for grayscale,
# "night" for dimmed towards the palette) and its focus, the point kept in view when the window
# crops the print, as fractions of its width and height.
PRINTS = {
    "aizuri": ("great-wave", None, (0.42, 0.5)),
    "matsu": ("hodogaya", None, (0.45, 0.55)),
    "sumie": ("misaka", "ink", (0.5, 0.45)),
    "yoru": ("kanbara", "night", (0.55, 0.5)),
    "akafuji": ("red-fuji", None, (0.66, 0.4)),
}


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
    """The chrome's inks, mixed from the palette."""
    c = c or CURRENT
    dark = bool(c.get("dark"))
    return {
        "dark": dark,
        "sheet": c["panel"],
        "ink": c["text"],
        "muted": c["muted"],
        "accent": c["accent"],
        "seal": c["danger"],
        "rail": c["rail"],
        "rail_line": mix(c["rail"], mix(c["accent"], "#ffffff", 0.35), 0.34),
        "rail_ink": mix(c["panel"], "#ffffff", 0.3) if not dark else c["text"],
    }


def palette_key(c=None):
    c = c or CURRENT
    return tuple(
        c.get(k)
        for k in ("scheme", "bg", "panel", "raised", "text", "muted", "accent", "danger", "rail", "warning")
    )


# Paper for painted views ----------------------------------------------------------------------

_PAPER = {}

# How opaque painted paper is: the print shows faintly, so the lines and labels on it stay clear.
SOLID = 240


def paper_tile(ground, size=256):
    """A seamless washi tile: the ground color with fibers and specks."""
    key = (ground, size)
    if key not in _PAPER:
        image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(ground))
        p = QPainter(image)
        dark = QColor(ground).lightness() < 110
        p.drawImage(0, 0, fiber_tile("#ffffff" if not dark else mix(ground, "#ffffff", 0.3), size=size))
        p.end()
        if len(_PAPER) > 16:
            _PAPER.clear()
        _PAPER[key] = QPixmap.fromImage(image)
    return _PAPER[key]


def paper_brush(role="panel"):
    return QBrush(paper_tile(CURRENT[role]))


def ground(role, alpha=SOLID):
    """A painted view's background: the role's color, see-through under Ukiyo-e so the print
    shows behind it."""
    color = QColor(CURRENT[role])
    if active():
        color.setAlpha(alpha)
    return color


def veil(p, rect, role="bg", alpha=SOLID):
    """Under Ukiyo-e, lay see-through paper under a painted view that has no background of its
    own, so the print stays faint behind its text. Other themes paint nothing here."""
    if active():
        p.fillRect(rect, ground(role, alpha))


# The print ------------------------------------------------------------------------------------

_SOURCES = {}


def print_for(c=None):
    """(file, treatment, focus) of the print a palette hangs. Custom colors hang the night print
    on dark paper and the wave on light."""
    c = c or CURRENT
    found = PRINTS.get(c.get("scheme"))
    if found:
        return found
    return PRINTS["yoru"] if c.get("dark") else PRINTS["aizuri"]


def source(name):
    """A print's scan, read once; only the print in use is kept."""
    image = _SOURCES.get(name)
    if image is None:
        _SOURCES.clear()
        image = _SOURCES[name] = QImage(str(files("dayframe").joinpath("resources/prints/%s.jpg" % name)))
    return image


def print_scene(width, height, c=None, ratio=1.0):
    """The palette's print cut to cover width by height logical pixels, as an image; plain
    paper if the print cannot be read."""
    c = c or CURRENT
    name, treatment, (fx, fy) = print_for(c)
    image = QImage(max(1, round(width * ratio)), max(1, round(height * ratio)), QImage.Format_RGB32)
    image.fill(QColor(c["bg"]))
    art = source(name)
    if not art.isNull():
        art = art.scaled(image.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        x = min(max(0, round(fx * art.width() - image.width() / 2)), art.width() - image.width())
        y = min(max(0, round(fy * art.height() - image.height() / 2)), art.height() - image.height())
        p = QPainter(image)
        p.drawImage(0, 0, art, x, y, image.width(), image.height())
        if treatment == "night":
            # Snow under a dark sky: the print dimmed and cooled towards the night palette, so
            # light text stays readable over it.
            p.setCompositionMode(QPainter.CompositionMode_Multiply)
            p.fillRect(image.rect(), QColor(mix(c["accent"], c["bg"], 0.55)))
        p.end()
        if treatment == "ink":
            image = image.convertToFormat(QImage.Format_Grayscale8).convertToFormat(QImage.Format_RGB32)
    image.setDevicePixelRatio(ratio)
    return image


# A seal stamped on the chrome -----------------------------------------------------------------


def seal_shapes(box, text, rnd, tilt=-3.0):
    """A seal stamped slightly askew: its outline, its inner frame and its characters."""
    turn = QTransform()
    turn.translate(box.center().x(), box.center().y())
    turn.rotate(tilt)
    turn.translate(-box.center().x(), -box.center().y())
    outline = QPainterPath()
    outline.addRoundedRect(box, box.width() * 0.08, box.width() * 0.08)
    inner = box.adjusted(box.width() * 0.11, box.height() * 0.11, -box.width() * 0.11, -box.height() * 0.11)
    frame = QPainterPath()
    frame.addRect(inner)
    stroker = QPainterPathStroker()
    stroker.setWidth(max(0.8, box.width() * 0.045))
    frame = stroker.createStroke(frame)
    face = QFont(pick_font(*BRUSH_FONTS))
    face.setPixelSize(max(5, int(inner.height() / max(1, len(text)) * 0.84)))
    face.setBold(True)
    glyphs = text_path(text, face, inner.adjusted(1, 1, -1, -1), vertical=True)
    amp = max(0.15, box.width() * 0.01)
    return (
        rough(turn.map(outline), rnd, amp=amp, step=1.4),
        turn.map(frame),
        rough(turn.map(glyphs), rnd, amp=amp * 0.6, step=1.0),
    )


def print_seal(press, box, text, ink, rnd, under=None):
    """A vermilion seal, the characters and frame left as paper and the stamp a little worn."""
    outline, frame, glyphs = seal_shapes(box, text, rnd)
    if under:
        press.block([outline], under, mode=OVER, grain=0, mottle=0, speckle=0, edge=0, register=0)
    press.block(
        [outline],
        ink["seal"],
        cuts=[frame, glyphs],
        grain=0.12,
        mottle=0.5,
        speckle=0.9,
        edge=0.3,
        register=0.3,
    )


# The window's chrome --------------------------------------------------------------------------


def seigaiha(p, rect, fill, line, rnd, radius=10.5, rings=4, width=0.9):
    """Blue-sea waves: rows of fanned rings, each row tucked under the next, cut by hand so
    no two rings are quite alike."""
    p.save()
    step_y = radius / 2
    rows = int(rect.height() / step_y) + 4
    cols = int(rect.width() / (2 * radius)) + 3
    for row in range(rows):
        y = rect.top() - radius + row * step_y
        shift = radius if row % 2 else 0
        for col in range(cols):
            x = rect.left() - radius + shift + col * 2 * radius
            at = QPointF(x + rnd.uniform(-0.25, 0.25), y + rnd.uniform(-0.2, 0.2))
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawEllipse(at, radius, radius)
            p.setBrush(Qt.NoBrush)
            for ring in range(rings):
                r = radius * (1 - ring / rings) - width + rnd.uniform(-0.25, 0.25)
                if r > 0.8:
                    p.setPen(QPen(line, width * rnd.uniform(0.75, 1.25)))
                    p.drawEllipse(at, r, r)
    p.restore()


def print_rail(width, height, c=None, ratio=1.0):
    """The navigation rail: indigo printed over the seigaiha's lighter blue, so the rings
    are the lighter ink showing through, darker towards the foot."""
    c = c or CURRENT
    ink = colors(c)
    paper = c["panel"] if not ink["dark"] else c["text"]
    press = Press(width, height, paper, ratio=ratio, seed=77)
    press.lay_paper(tone=0.5)
    whole = [rect_path(-4, -4, width + 8, height + 8)]
    rnd = random.Random(5)
    press.block(whole, ink["rail_line"], grain=0.3, mottle=0.25, speckle=0.2, edge=0, register=0)
    indigo = press.ink(ink["rail"], over=ink["rail_line"])
    white = QColor("#ffffff")
    press.block(
        [],
        paint=lambda p: seigaiha(p, QRectF(0, 0, width, height), indigo, white, rnd),
        area=QRectF(-4, -4, width + 8, height + 8),
        grain=0.35,
        mottle=0.3,
        speckle=0.35,
        edge=0,
        register=0.3,
    )
    press.block(
        whole,
        brush=press.bokashi(
            QPointF(0, 0),
            QPointF(0, height),
            [(0, ink["rail"], 0), (0.55, ink["rail"], 0), (1, ink["rail"], 0.65)],
            over=ink["rail"],
        ),
        grain=0.4,
        mottle=0.2,
        speckle=0.1,
        edge=0,
        register=0,
    )
    return press.finish(fibers=0.18)


def print_band(width, height, c=None, edge="bottom", ratio=1.0):
    """The bands above and below the pages: paper with a double rule like a print's border."""
    c = c or CURRENT
    ink = colors(c)
    press = Press(width, height, c["panel"], dark=ink["dark"], ratio=ratio, seed=3 if edge == "bottom" else 4)
    press.lay_paper(tone=0.6)
    y = height - 4.5 if edge == "bottom" else 1.0
    second = y + 3.2
    press.lines([[(-6, y), (width + 6, y)]], ink["ink"], 1.2, taper=0, swell=0.3, register=0.3)
    press.lines([[(-6, second), (width + 6, second)]], ink["accent"], 2.3, taper=0, swell=0.2, register=0.3)
    return press.finish(fibers=0.2)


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


def print_cartouche(width, height, title, subtitle, c=None, ratio=1.0):
    """The title slip of a print: a framed paper label with the page's name, the date and a
    seal, printed onto a clear sheet."""
    c = c or CURRENT
    ink = colors(c)
    press = Press(width, height, None, ratio=ratio, seed=len(title) * 7 + len(subtitle))
    rnd = random.Random(width)
    slip = rough(rect_path(1, 1, width - 2, height - 2), rnd, amp=0.3, step=2.0)
    sheet = c["panel"] if not ink["dark"] else c["raised"]
    press.block([slip], sheet, grain=0.12, mottle=0.12, speckle=0.12, edge=0, register=0)
    press.outline([slip], ink["ink"], 1.4, amp=0.3)
    press.outline([rect_path(3.5, 3.5, width - 7, height - 7)], ink["ink"], 0.7, amp=0.15)
    face = QFont(pick_font(*BRUSH_FONTS))
    face.setPixelSize(max(8, int(height * 0.56)))
    small = QFont(face)
    small.setPixelSize(max(7, int(height * 0.36)))
    seal = QRectF(width - height + 3, 4, height - 8, height - 8)
    text_box = QRectF(10, 0, seal.left() - 16, height)
    press.block(
        [rough(text_path(title, face, text_box), rnd, amp=0.15, step=1.0)], ink["ink"], grain=0.05, edge=0
    )
    title_width = QFontMetrics(face).horizontalAdvance(title)
    press.block(
        [text_path(subtitle, small, text_box.adjusted(title_width + 10, 1, 0, 0))],
        ink["muted"],
        grain=0.05,
        mottle=0.15,
        speckle=0.2,
        edge=0,
    )
    print_seal(press, seal, "日", ink, rnd, under=sheet)
    return press.finish()


def seal_pixmap(size, text, ratio=1.0, c=None):
    """A seal on a clear ground, for the logo spot."""
    ink = colors(c)
    press = Press(size, size, None, ratio=ratio, seed=size)
    print_seal(press, QRectF(1, 1, size - 2, size - 2), text, ink, random.Random(size), under=ink["sheet"])
    pixmap = QPixmap.fromImage(press.finish())
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


# Installing the art on the window -------------------------------------------------------------


class Scenery(QObject):
    """Paints the print behind the pages and the chrome on the rail and the bands. Installed as
    an event filter, so the widgets keep their own painting on top (their backgrounds are
    see-through under this theme)."""

    def __init__(self, window, outer, rail, masthead, footer, gap):
        super().__init__(outer)
        self.window = weakref.ref(window)
        self.outer, self.rail, self.masthead, self.footer = outer, rail, masthead, footer
        self.gap = gap
        self.scene = None
        self.scene_key = None
        self.cache = {}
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

    def check_day(self):
        if date.today() != self.day:
            self.day = date.today()
            self.masthead.update()

    def stage(self):
        """The page area, between the rail and the bands, in the central widget's coordinates."""
        whole = self.outer.rect()
        try:
            left = (
                self.rail.mapTo(self.outer, QPoint(self.rail.width(), 0)).x() if self.rail.isVisible() else 0
            )
            top = self.masthead.mapTo(self.outer, QPoint(0, self.masthead.height())).y()
            bottom = self.footer.mapTo(self.outer, QPoint(0, 0)).y()
        except RuntimeError:
            return whole
        area = QRect(QPoint(left, top), QPoint(whole.right(), bottom - 1))
        return area if area.width() >= 10 and area.height() >= 10 else whole

    def refresh_scene(self):
        if self.build_scene(self.stage()):
            self.outer.update()

    def build_scene(self, stage):
        """Cut the print for the page area; False while the window is too small to show it."""
        if stage.width() < 10 or stage.height() < 10:
            return False
        ratio = self.outer.devicePixelRatioF()
        pixmap = QPixmap.fromImage(print_scene(stage.width(), stage.height(), ratio=ratio))
        pixmap.setDevicePixelRatio(ratio)
        self.scene = pixmap
        self.scene_key = (stage.width(), stage.height(), palette_key())
        return True

    def cached(self, name, key, make):
        """A pixmap kept until its key changes (size, palette, text)."""
        held = self.cache.get(name)
        if held is None or held[0] != key:
            held = self.cache[name] = (key, make())
        return held[1]

    def printed(self, widget, image_of):
        ratio = widget.devicePixelRatioF()
        pixmap = QPixmap.fromImage(image_of(ratio))
        pixmap.setDevicePixelRatio(ratio)
        return pixmap

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Paint:
            if watched is self.outer:
                self.paint_outer()
            elif watched is self.rail:
                self.paint_strip(self.rail, "rail", lambda w, h, r: print_rail(w, h, ratio=r))
            elif watched is self.masthead:
                self.paint_masthead()
            elif watched is self.footer:
                self.paint_strip(self.footer, "footer", lambda w, h, r: print_band(w, h, edge="top", ratio=r))
        return False

    def paint_outer(self):
        stage = self.stage()
        key = (stage.width(), stage.height(), palette_key())
        if (self.scene is None or self.scene_key[2] != key[2]) and not self.build_scene(stage):
            return
        p = QPainter(self.outer)
        if self.scene_key != key:
            # While the window is being resized, stretch the last cut until the resizing
            # pauses and the print is cut again.
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(stage, self.scene)
            self.rebuild.start()
        else:
            p.drawPixmap(stage.topLeft(), self.scene)
        p.end()

    def paint_strip(self, widget, name, make):
        w, h = widget.width(), widget.height()
        if w < 1 or h < 1:
            return
        key = (w, h, widget.devicePixelRatioF(), palette_key())
        pixmap = self.cached(name, key, lambda: self.printed(widget, lambda r: make(w, h, r)))
        p = QPainter(widget)
        p.drawPixmap(0, 0, pixmap)
        p.end()

    def paint_masthead(self):
        self.paint_strip(self.masthead, "masthead", lambda w, h, r: print_band(w, h, edge="bottom", ratio=r))
        left, right = self.gap
        try:
            start = left.geometry().right() + 14
            end = right.geometry().left() - 14
        except RuntimeError:
            return
        height = min(34, self.masthead.height() - 9)
        window = self.window()
        page = getattr(window, "page", "Today") if window else "Today"
        title = PAGE_NAMES.get(page, "日々")
        subtitle = kanji_date(self.day)
        width = int(cartouche_width(height, title, subtitle))
        if end - start < width or height < 10:
            return
        key = (title, subtitle, width, height, self.masthead.devicePixelRatioF(), palette_key())
        slip = self.cached(
            "slip",
            key,
            lambda: self.printed(
                self.masthead, lambda r: print_cartouche(width, height, title, subtitle, ratio=r)
            ),
        )
        p = QPainter(self.masthead)
        x = start + (end - start - width) // 2
        p.drawPixmap(x, (self.masthead.height() - 5 - height) // 2, slip)
        p.end()


def dress(window, outer, rail, masthead, footer, gap, mark, nav, washed=()):
    """Install the print on a freshly built window shell when the Ukiyo-e theme is on.

    washed widgets (the page area) draw the style sheet's paper wash over the print."""
    if not active():
        return None
    scenery = Scenery(window, outer, rail, masthead, footer, gap)
    for widget in washed:
        widget.setAttribute(Qt.WA_StyledBackground, True)
    # Room for the double rules: the masthead's runs along its foot and the bottom bar's along
    # its top, so the controls sit clear of them.
    for bar, (left, top, right, bottom) in ((masthead, (10, 6, 8, 11)), (footer, (9, 9, 8, 5))):
        if bar.layout() is not None:
            bar.layout().setContentsMargins(left, top, right, bottom)
    ink = colors()
    # A seal in place of the logo, and icons in paper white on the indigo rail.
    mark.setPixmap(seal_pixmap(30, "日", mark.devicePixelRatioF()))
    mark.setToolTip("DayFrame")
    for button in nav.values():
        glyph = button.property("glyph")
        if glyph:
            button.setIcon(icon(glyph, ink["rail_ink"]))
        # Show the page's Japanese name on the slip as soon as the page changes.
        button.toggled.connect(lambda _checked, m=masthead: m.update())
    return scenery
