"""Applies a theme to the running QApplication: palette, fonts, sizes and the shared style sheet.

Colors come from core/palettes.py (theme, preset scheme or custom colors). Preferences
from core/preferences.py add text and heading scale, density, corner style and font
overrides. CURRENT holds the resolved values so painted widgets can read them.
"""

import os
import sys
from datetime import date
import tempfile
from importlib.resources import files
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPalette
from PySide6.QtWidgets import QApplication
import qtawesome as qta
from ..core.palettes import (
    contrast,
    CUSTOM,
    LEGACY_THEMES,
    THEMES,
    default_scheme,
    is_dark,
    palette,
    schemes,
)

CURRENT = palette("graphite")
# Values apply_theme() also sets, so painted widgets can read them before the first call.
CURRENT.update(
    theme="graphite",
    scheme="cyan",
    dark=True,
    scale=0.9,
    font="Segoe UI",
    heading="Segoe UI",
    mono="Consolas",
)
DESIGN_POINT_SIZE = 8.5
DENSITY_PADDING = {"compact": 3, "comfortable": 5, "spacious": 7}
# Fallbacks tried after a theme's own fonts; the first installed family wins.
UI_FALLBACKS = ("Segoe UI", "Noto Sans", "Cantarell", "Ubuntu", "DejaVu Sans")
MONO_FALLBACKS = (
    "Cascadia Mono",
    "Cascadia Code",
    "Consolas",
    "JetBrains Mono",
    "Fira Code",
    "Ubuntu Mono",
    "DejaVu Sans Mono",
    "Liberation Mono",
)
# Suggested choices shown first in the font pickers when they are installed.
SUGGESTED_UI_FONTS = (
    "Segoe UI",
    "Segoe UI Variable Text",
    "Inter",
    "Aptos",
    "Atkinson Hyperlegible",
    "Lexend",
    "IBM Plex Sans",
    "Source Sans 3",
    "Roboto",
    "Noto Sans",
    "Ubuntu",
    "Cantarell",
    "Verdana",
    "Trebuchet MS",
    "Bahnschrift",
    "Georgia",
    "Calibri",
)
SUGGESTED_MONO_FONTS = MONO_FALLBACKS + ("IBM Plex Mono", "Source Code Pro", "Iosevka", "Lucida Console")


def installed_families():
    return {name.casefold(): name for name in QFontDatabase.families()}


def pick_font(*candidates):
    """First installed family among candidates.

    When none is installed (for example under Qt's offscreen platform, which lists no
    fonts) the first candidate is returned and Qt substitutes its own match.
    """
    names = [c for c in candidates if c]
    installed = installed_families()
    for name in names:
        if name.casefold() in installed:
            return installed[name.casefold()]
    return names[0] if names else QApplication.font().family()


def resolve_theme(settings):
    """Theme id and color scheme id for saved preferences; System follows the OS."""
    name = settings.get("theme", "graphite")
    name = LEGACY_THEMES.get(name, name)
    if name == "system":
        name = "light" if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Light else "graphite"
    if name not in THEMES:
        name = "graphite"
    colors = settings.get("themeColors")
    scheme = colors.get(name) if isinstance(colors, dict) else None
    if scheme != CUSTOM and scheme not in dict(schemes(name)):
        scheme = default_scheme(name)
    return name, scheme


def resolve_palette(settings):
    """Complete color palette (advanced roles included) for saved preferences."""
    name, scheme = resolve_theme(settings)
    custom = settings.get("customColors")
    return palette(name, scheme, custom.get(name) if isinstance(custom, dict) else None)


def mix(a, b, share):
    """#rrggbb of color a moved share (0 to 1) of the way towards color b."""
    first, second = QColor(a), QColor(b)
    return QColor(
        round(first.red() + (second.red() - first.red()) * share),
        round(first.green() + (second.green() - first.green()) * share),
        round(first.blue() + (second.blue() - first.blue()) * share),
    ).name()


def rgba(color, alpha):
    """A style sheet rgba() of a #rrggbb color with alpha from 0 to 255."""
    q = QColor(color)
    return "rgba(%d,%d,%d,%d)" % (q.red(), q.green(), q.blue(), alpha)


def glow(accent, bg):
    """A second hue for accents that shade from one color into another (Aurora): the accent
    turned about 50 degrees round the color wheel, kept as readable on the background."""
    color = QColor(accent)
    hue, saturation, value, _ = color.getHsvF()
    if hue < 0:  # grey has no hue to turn
        return accent
    turned = QColor.fromHsvF((hue - 0.14) % 1.0, saturation, value).name()
    for share in (0.0, 0.25, 0.5, 0.75, 1.0):
        candidate = mix(turned, accent, share)
        if contrast(candidate, bg) >= 4.0:
            return candidate
    return accent


# Small marks drawn by the style sheet: (width, height, SVG body with {color}).
MARKS = {
    "down": (
        12,
        10,
        '<path d="M2 3 L6 7 L10 3" fill="none" stroke="{color}" stroke-width="1.5" '
        'stroke-linecap="round" stroke-linejoin="round"/>',
    ),
    "up": (
        12,
        10,
        '<path d="M2 7 L6 3 L10 7" fill="none" stroke="{color}" stroke-width="1.5" '
        'stroke-linecap="round" stroke-linejoin="round"/>',
    ),
    "check": (
        12,
        12,
        '<path d="M2.6 6.3 L5 8.6 L9.6 3.6" fill="none" stroke="{color}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/>',
    ),
    "dash": (12, 12, '<path d="M3 6 L9 6" stroke="{color}" stroke-width="1.8" stroke-linecap="round"/>'),
    "dot": (12, 12, '<circle cx="6" cy="6" r="3" fill="{color}"/>'),
}


def chevron(direction, color):
    """Path of a chevron SVG in the given color, written on first use outside the checkout."""
    return mark(direction, color)


def mark(name, color):
    """Path of one of MARKS as an SVG in the given color, written on first use outside the checkout."""
    path = Path(tempfile.gettempdir()) / "dayframe-theme" / ("%s-%s.svg" % (name, color.lstrip("#")))
    if name in ("down", "up"):
        path = path.with_name("chevron-" + path.name)
    if not path.exists():
        width, height, body = MARKS[name]
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">%s</svg>'
            % (
                width,
                height,
                width,
                height,
                body.format(color=color),
            )
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Another instance may be writing the same file, so publish it with an atomic rename.
            partial = path.with_name(path.name + ".%d.tmp" % os.getpid())
            partial.write_text(svg, encoding="utf-8")
            os.replace(partial, path)
        except OSError:
            return ""
    return str(path).replace("\\", "/")


def _fonts(c, settings):
    windows = sys.platform == "win32"
    own = (c["font_win"], c["font_linux"]) if windows else (c["font_linux"], c["font_win"])
    ui = pick_font(settings.get("fontFamily"), *own, *UI_FALLBACKS)
    if c["mode"] == "paper" and not windows:
        heading_own = ("DejaVu Serif", c["heading"])
    elif c["mode"] == "ukiyoe" and not windows:
        heading_own = ("Noto Serif CJK JP", c["heading"]) + own
    elif c["mode"] in ("terminal", "editor"):
        heading_own = (c["heading"],) + MONO_FALLBACKS
    else:
        heading_own = (c["heading"],) + own
    heading = pick_font(settings.get("headingFamily"), *heading_own, *UI_FALLBACKS)
    mono_own = own if c["mode"] == "terminal" else ()
    mono = pick_font(settings.get("monoFamily"), *mono_own, *MONO_FALLBACKS)
    return ui, heading, mono


def apply_theme(settings):
    name, scheme = resolve_theme(settings)
    CURRENT.clear()
    CURRENT.update(resolve_palette(settings))
    c = CURRENT
    c["theme"] = name
    c["scheme"] = scheme
    c["dark"] = is_dark(c)
    scale = settings.get("textScale", 90) / 100
    heading_scale = settings.get("headingScale", 100) / 100
    c["scale"] = scale
    corner = settings.get("cornerRadius", -1)
    if isinstance(corner, int) and corner >= 0:
        c["radius"] = corner
    app = QApplication.instance()
    app.setStyle("Fusion")
    colors = QPalette()
    for role, color in [
        (QPalette.Window, c["bg"]),
        (QPalette.WindowText, c["text"]),
        (QPalette.Base, c["input"]),
        (QPalette.AlternateBase, c["raised"]),
        (QPalette.Text, c["text"]),
        (QPalette.Button, c["button"]),
        (QPalette.ButtonText, c["button_text"]),
        (QPalette.Highlight, c["selection"]),
        (QPalette.HighlightedText, c["accent_text"]),
        (QPalette.ToolTipBase, c["panel"]),
        (QPalette.ToolTipText, c["text"]),
        (QPalette.PlaceholderText, c["muted"]),
        # Links in Markdown (answers, ticket threads) follow the accent instead of plain blue.
        (QPalette.Link, c["accent"]),
        (QPalette.LinkVisited, c["accent"]),
        (QPalette.Light, c["raised"]),
        (QPalette.Midlight, c["line"]),
        (QPalette.Mid, c["line"]),
        (QPalette.Dark, c["bg"]),
        (QPalette.Shadow, c["bg"]),
    ]:
        colors.setColor(role, QColor(color))
    app.setPalette(colors)
    ui_font, heading_font, mono_font = _fonts(c, settings)
    c["font"], c["heading"], c["mono"] = ui_font, heading_font, mono_font
    font = QFont(ui_font)
    font.setPointSizeF(DESIGN_POINT_SIZE * scale)
    app.setFont(font)
    c["down"] = chevron("down", c["muted"])
    c["up"] = chevron("up", c["muted"])
    c["check"] = mark("check", c["accent_text"])
    c["dash"] = mark("dash", c["accent_text"])
    c["dot"] = mark("dot", c["accent"])
    # Quieter edges for surfaces, a firmer one for controls under the pointer, and the fills
    # that show what the pointer is over.
    c["soft_line"] = mix(c["line"], c["panel"], 0.45)
    c["strong_line"] = mix(c["line"], c["text"], 0.3)
    # An ink outline a step darker than the edges: boxes and headers drawn on the print.
    c["ink_line"] = mix(c["line"], c["text"], 0.22)
    c["hover_fill"] = mix(c["button"], c["text"], 0.08)
    c["accent_hover"] = mix(c["accent"], c["text"], 0.2)
    c["glow"] = glow(c["accent"], c["bg"])
    c["rail_glow"] = mix(c["rail"], c["glow"], 0.14)
    # See-through surfaces for themes that paint art behind the pages (Ukiyo-e).
    c["veil"] = rgba(c["panel"], 238)
    c["veil_soft"] = rgba(c["panel"], 212)
    c["veil_raised"] = rgba(c["raised"], 232)
    c["wash"] = rgba(c["bg"], 80)
    pad = DENSITY_PADDING.get(settings.get("density", "compact"), 3)
    # The Assistant's coding mode has a colour of its own, apart from the accent (D-116).
    c["code"] = "#b794f6" if c["dark"] else "#6f42c1"

    def px(size, factor=1.0):
        return max(6, round(size * scale * factor))

    values = {
        **c,
        "small_radius": min(c["radius"], 6),
        "check_radius": min(c["radius"], 3),
        "pad": pad,
        "item_pad": pad + 1,
        "heading_px": px(23 if c["mode"] == "paper" else 20, heading_scale),
        "capture_px": px(15, heading_scale),
        "title_px": px(13),
        "clock_px": px(13),
        "status_px": px(10),
        # Conversation text in the Assistant, a little larger than the rest of the page.
        "chat_px": px(13.5),
    }
    sheet = [
        """
    QWidget { color:%(text)s; }
    QMainWindow,QDialog { background:%(bg)s; }
    QWidget#navigationRail { background:%(rail)s; border-right:1px solid %(line)s; }
    QFrame#masthead,QFrame#utilityBar { background:%(panel)s; border-bottom:1px solid %(line)s; }
    QFrame#utilityBar { border-top:1px solid %(line)s; border-bottom:0; }
    QWidget#contextPane { background:%(rail)s; border-right:1px solid %(line)s; }
    QWidget#ticketInspector { border-left:1px solid %(line)s; }
    QFrame#panel { background:%(panel)s; border:1px solid %(soft_line)s; border-radius:%(radius)spx; }
    QFrame#focusPanel { background:%(raised)s; border:1px solid %(accent)s; border-radius:%(radius)spx; }
    QFrame#taskRow { background:%(panel)s; border:1px solid %(soft_line)s; border-radius:%(radius)spx; }
    QFrame#taskRow:hover { border-top-color:%(strong_line)s; border-right-color:%(strong_line)s; border-bottom-color:%(strong_line)s; }
    QFrame#overdueRow { background:%(raised)s; border:1px solid %(warning)s; border-radius:%(radius)spx; }
    QLabel#captureError { color:%(danger)s; }
    QLabel#muted { color:%(muted)s; }
    QLabel#warning { color:%(warning)s; }
    QLabel#captureHeading { font-size:%(capture_px)spx; font-weight:650; color:%(heading_text)s; font-family:"%(heading)s"; }
    QLineEdit#captureTitle { font-size:%(title_px)spx; padding:7px 8px; }
    QLabel#heading { font-size:%(heading_px)spx; font-weight:700; font-family:"%(heading)s"; color:%(heading_text)s; }
    QLabel#section { font-weight:%(weight)s; font-family:"%(heading)s"; color:%(heading_text)s; }
    QLabel#badge { background:%(raised)s; color:%(accent)s; padding:1px 5px; border-radius:%(radius)spx; }
    QLabel#count { background:%(raised)s; color:%(muted)s; padding:1px 4px; border-radius:%(radius)spx; }
    QLabel#clock { font-family:"%(mono)s",monospace; font-size:%(clock_px)spx; font-weight:650; color:%(clock)s; }
    QLabel#worldClock { font-family:"%(mono)s",monospace; color:%(muted)s; }
    QPushButton,QToolButton { background:%(button)s; color:%(button_text)s; border:1px solid transparent; border-radius:%(radius)spx; padding:%(pad)spx 7px; }
    QPushButton:hover,QToolButton:hover { background:%(hover_fill)s; border-color:%(button_hover)s; }
    QPushButton:checked,QToolButton:checked { color:%(accent)s; border-color:%(accent)s; }
    QPushButton#accent { background:%(accent)s; color:%(accent_text)s; font-weight:650; }
    QPushButton#accent:hover { background:%(accent_hover)s; border-color:%(accent_hover)s; }
    QPushButton#rowTitle { background:transparent; color:%(text)s; border:0; text-align:left; padding:1px 2px; }
    QPushButton#rowTitle:hover { color:%(accent)s; }
    QPushButton#iconOnly { background:transparent; padding:1px; border:0; }
    QPushButton#colorSwatch { border:1px solid %(line)s; padding:0; }
    QPushButton:disabled { color:%(muted)s; }
    QLineEdit,QPlainTextEdit,QComboBox,QSpinBox,QDateEdit,QTimeEdit,QDateTimeEdit {
      background:%(input)s; border:1px solid %(line)s; border-radius:%(radius)spx; padding:%(pad)spx 5px; selection-background-color:%(selection)s; selection-color:%(accent_text)s; }
    QComboBox { padding-right:24px; }
    /* Projects shown sits among the filter drop-downs and looks like one. */
    QToolButton#projectFilter { background:%(input)s; color:%(text)s; border:1px solid %(line)s; border-radius:%(radius)spx; padding:%(pad)spx 5px; }
    QToolButton#projectFilter:hover { border-color:%(strong_line)s; }
    QAbstractSpinBox QLineEdit,QComboBox QLineEdit { background:transparent; border:0; padding:0; }
    QComboBox::drop-down { subcontrol-origin:padding; subcontrol-position:top right; width:20px; border:0; background:transparent; }
    QComboBox::down-arrow { image:url("%(down)s"); width:10px; height:8px; }
    QComboBox QAbstractItemView { background:%(panel)s; color:%(text)s; border:1px solid %(line)s; outline:0; selection-background-color:%(raised)s; selection-color:%(accent)s; }
    QToolButton::menu-indicator,QPushButton::menu-indicator { image:url("%(down)s"); width:9px; height:7px; }
    QLineEdit:hover,QPlainTextEdit:hover,QComboBox:hover,QAbstractSpinBox:hover { border-color:%(strong_line)s; }
    QLineEdit:focus,QPlainTextEdit:focus,QComboBox:focus,QAbstractSpinBox:focus { border-color:%(accent)s; }
    QComboBox QAbstractItemView::item { padding:%(item_pad)spx 6px; }
    QCheckBox { spacing:6px; }
    QCheckBox::indicator,QAbstractItemView::indicator { width:13px; height:13px; border:1px solid %(strong_line)s; border-radius:%(check_radius)spx; background:%(input)s; }
    QCheckBox::indicator:hover,QAbstractItemView::indicator:hover { border-color:%(accent)s; }
    QCheckBox::indicator:checked,QAbstractItemView::indicator:checked { background:%(accent)s; border-color:%(accent)s; image:url("%(check)s"); }
    QCheckBox::indicator:indeterminate,QAbstractItemView::indicator:indeterminate { background:%(accent)s; border-color:%(accent)s; image:url("%(dash)s"); }
    QCheckBox::indicator:disabled { background:%(raised)s; border-color:%(soft_line)s; }
    QRadioButton { spacing:6px; }
    QRadioButton::indicator { width:13px; height:13px; border:1px solid %(strong_line)s; border-radius:7px; background:%(input)s; }
    QRadioButton::indicator:hover { border-color:%(accent)s; }
    QRadioButton::indicator:checked { border-color:%(accent)s; image:url("%(dot)s"); }
    QLineEdit#ticketTitle { font-size:%(title_px)spx; font-weight:650; }
    QLabel#inspectorTitle { font-size:%(title_px)spx; font-weight:650; color:%(heading_text)s; }
    QLabel#ticketHeading { font-size:%(heading_px)spx; font-weight:700; font-family:"%(heading)s"; color:%(heading_text)s; }
    QFrame#postCard { background:%(panel)s; border:1px solid %(soft_line)s; border-radius:%(radius)spx; }
    QFrame#stepRow { background:transparent; border:1px solid transparent; border-radius:%(radius)spx; }
    QFrame#stepRow:hover { background:%(raised)s; }
    QFrame#stepRow:focus { border-color:%(accent)s; }
    QLabel#stepTitle { color:%(text)s; }
    QLabel#stepMeta,QLabel#answerFooter,QLabel#roundDivider,QLabel#assistantLevel,QLabel#assistantVersion,
    QLabel#assistantEditing,QLabel#aiSupports { color:%(muted)s; }
    QLabel#thinkingStatus { color:%(text)s; }
    QTextBrowser#thinkingText,QTextBrowser#thinkingReply,QTextBrowser#answerText { background:transparent; border:0; padding:0; selection-background-color:%(selection)s; selection-color:%(accent_text)s; }
    QTextBrowser#thinkingText { color:%(muted)s; }
    QTextBrowser#thinkingReply,QTextBrowser#answerText { color:%(text)s; font-size:%(chat_px)spx; }
    QFrame#userMessage { background:%(raised)s; border:0; border-left:3px solid %(accent)s; border-radius:%(radius)spx; }
    QLabel#userText { font-size:%(chat_px)spx; }
    QLabel#chatWho { color:%(muted)s; font-weight:650; }
    QPushButton[chat="true"],QToolButton[chat="true"] { background:transparent; color:%(muted)s; border:1px solid transparent; padding:2px 6px; }
    QPushButton[chat="true"]:hover,QToolButton[chat="true"]:hover { color:%(text)s; border-color:%(line)s; }
    QPushButton[chat="true"]:disabled { color:%(line)s; }
    QToolButton[chat="true"]::menu-indicator,QToolButton#assistantChatMenu::menu-indicator { image:none; width:0; }
    QFrame#composer { background:%(input)s; border:1px solid %(line)s; border-radius:%(radius)spx; }
    QFrame#composer[coding="true"] { border:1px solid %(code)s; }
    QPlainTextEdit#assistantInput { background:transparent; border:0; padding:2px 2px; font-size:%(chat_px)spx; }
    QFrame#codingBanner { background:%(raised)s; border:1px solid %(line)s; border-left:4px solid %(code)s; border-radius:%(radius)spx; }
    QLabel#codingTitle { color:%(code)s; font-weight:700; }
    QTabBar#assistantSpaces::tab, QTabBar#translateTabs::tab { padding:5px 14px; }
    QTabBar#assistantSpaces::tab:selected, QTabBar#translateTabs::tab:selected { color:%(accent)s; border-color:%(accent)s; }
    QTextBrowser#thinkingData { background:%(input)s; border:1px solid %(line)s; border-radius:%(radius)spx; font-family:"%(mono)s",monospace; }
    QFrame#statTile { background:%(panel)s; border:1px solid %(soft_line)s; border-radius:%(radius)spx; }
    QLabel#statValue { font-size:%(heading_px)spx; font-weight:650; color:%(heading_text)s; }
    QFrame#homeStat { background:%(panel)s; border:1px solid %(soft_line)s; border-radius:%(radius)spx; }
    QFrame#homeStat:hover { border-color:%(button_hover)s; }
    QLabel#homeStatValue,QLabel#homeStatWarn { font-family:"%(mono)s",monospace; font-size:%(capture_px)spx; font-weight:700; color:%(heading_text)s; }
    QLabel#homeStatWarn { color:%(warning)s; }
    QListWidget,QTreeWidget,QTableWidget,QScrollArea { background:%(panel)s; border:1px solid %(soft_line)s; border-radius:%(radius)spx; }
    QScrollArea { border:0; background:transparent; }
    QScrollArea#dialogContent { background:transparent; }
    QListWidget::item,QTreeWidget::item { padding:%(item_pad)spx 4px; }
    QListWidget::item:hover,QTreeWidget::item:hover { background:%(hover_fill)s; }
    QListWidget::item:selected,QTreeWidget::item:selected { background:%(raised)s; color:%(accent)s; }
    QListWidget#settingsNavigation { background:transparent; border:0; }
    QListWidget#settingsNavigation::item { padding:10px 8px; margin-bottom:4px; border:1px solid transparent; border-radius:%(radius)spx; }
    QListWidget#settingsNavigation::item:hover { background:%(panel)s; }
    QListWidget#settingsNavigation::item:selected { background:%(raised)s; color:%(accent)s; border-color:%(line)s; }
    QListWidget#ticketLane { background:%(panel)s; border:1px solid %(soft_line)s; }
    QListWidget#ticketLane::item { padding:0; margin:0; border:0; background:transparent; }
    QTreeWidget#projectTree { border:0; background:transparent; }
    QListWidget#checklist::item { padding:2px; }
    QHeaderView::section { background:%(raised)s; color:%(muted)s; border:0; border-bottom:1px solid %(soft_line)s; padding:4px 6px; }
    QTabWidget::pane { border:0; background:transparent; }
    QTabBar { qproperty-drawBase:0; border:0; background:transparent; }
    QTabBar::tear { border:0; background:transparent; }
    QTabBar::tab { background:%(panel)s; padding:5px 10px; border:1px solid %(line)s; }
    QTabBar::tab:selected { color:%(accent)s; border-color:%(accent)s; }
    QTabBar::tab:!selected:hover { color:%(heading_text)s; }
    QSplitter::handle { background:%(soft_line)s; }
    QSplitter::handle:hover { background:%(accent)s; }
    QScrollBar:vertical { background:transparent; width:8px; margin:1px; }
    QScrollBar:horizontal { background:transparent; height:8px; margin:1px; }
    QScrollBar::handle:vertical { background:%(line)s; min-height:28px; border-radius:3px; }
    QScrollBar::handle:horizontal { background:%(line)s; min-width:28px; border-radius:3px; }
    QScrollBar::handle:hover { background:%(muted)s; }
    QScrollBar::add-line,QScrollBar::sub-line { width:0; height:0; border:0; }
    QScrollBar::add-page,QScrollBar::sub-page { background:transparent; }
    QSlider::groove:horizontal { height:6px; background:%(raised)s; border:1px solid %(line)s; border-radius:3px; }
    QSlider::handle:horizontal { width:12px; margin:-5px 0; background:%(accent)s; border-radius:6px; }
    QGroupBox { border:1px solid %(soft_line)s; border-radius:%(radius)spx; margin-top:10px; padding-top:10px; }
    QGroupBox::title { subcontrol-origin:margin; left:8px; padding:0 4px; }
    QMenu { background:%(panel)s; border:1px solid %(line)s; padding:4px; }
    QMenu::item { padding:5px 18px; margin:1px 0; border-radius:%(small_radius)spx; }
    QMenu::item:disabled { color:%(muted)s; }
    QMenu::separator { height:1px; background:%(soft_line)s; margin:4px 8px; }
    QMenu#optionsMenu::icon { left:6px; }
    QMenu::item:selected { background:%(raised)s; color:%(accent)s; }
    QStatusBar { color:%(muted)s; font-size:%(status_px)spx; border-top:1px solid %(line)s; }
    QToolTip { background:%(panel)s; color:%(text)s; border:1px solid %(line)s; padding:4px 6px; }
    """
    ]
    sheet.append(PROFILE_RULES.get(c["mode"], ""))
    sheet.append(
        """
    QPushButton:pressed,QToolButton:pressed { background:%(line)s; border-color:%(accent)s; }
    QPushButton#accent:pressed { background:%(line)s; color:%(text)s; }
    QPushButton#rowTitle:pressed,QPushButton#iconOnly:pressed { background:%(line)s; color:%(text)s; }
    """
    )
    controls = ("QSpinBox", "QDoubleSpinBox", "QDateEdit", "QTimeEdit", "QDateTimeEdit")
    for control in controls:
        sheet.extend(
            [
                control + " {padding-right:24px;}",
                control
                + "::up-button {subcontrol-origin:border;subcontrol-position:top right;width:18px;height:10px;top:2px;right:3px;border:0;background:transparent;}",
                control
                + "::down-button {subcontrol-origin:border;subcontrol-position:bottom right;width:18px;height:10px;bottom:2px;right:3px;border:0;background:transparent;}",
                control + '::up-arrow {image:url("%(up)s");width:8px;height:6px;}',
                control + '::down-arrow {image:url("%(down)s");width:8px;height:6px;}',
                control
                + "::drop-down {subcontrol-origin:padding;subcontrol-position:top right;width:20px;border:0;background:transparent;}",
            ]
        )
    app.setStyleSheet("\n".join(part % values for part in sheet))
    from .window_frame import install_frame_theming

    install_frame_theming()


# Extra rules that give each theme profile its own shape, on top of the shared sheet.
PROFILE_RULES = {
    "terminal": """
    QFrame#taskRow { border:0; border-bottom:1px solid %(line)s; }
    QLabel#heading { letter-spacing:1px; }
    QTabBar::tab:selected { background:%(raised)s; }
    """,
    "paper": """
    QFrame#taskRow { border:0; border-bottom:1px solid %(line)s; }
    QTabBar::tab:selected { background:%(raised)s; }
    QHeaderView::section { font-weight:600; }
    """,
    "studio": """
    QFrame#masthead { background:%(rail)s; }
    QFrame#taskRow { border:1px solid %(line)s; border-left:3px solid %(accent)s; }
    QPushButton:checked { background:%(panel)s; }
    QTabBar::tab { border-radius:7px; }
    """,
    # Nord: flat, quiet surfaces with underlined tabs.
    "arctic": """
    QFrame#masthead { background:%(bg)s; }
    QFrame#taskRow { border:1px solid transparent; background:%(panel)s; }
    QFrame#taskRow:hover { border-color:%(line)s; }
    QTabBar::tab { background:transparent; border:0; border-bottom:2px solid transparent; padding:5px 12px; }
    QTabBar::tab:selected { border-bottom:2px solid %(accent)s; }
    QHeaderView::section { background:%(panel)s; }
    """,
    # Catppuccin: soft pill-shaped controls and roomy rows.
    "pastel": """
    QPushButton,QToolButton { padding:%(pad)spx 10px; }
    QFrame#taskRow { border:1px solid %(line)s; }
    QFrame#focusPanel { border:2px solid %(accent)s; }
    QTabBar::tab { border-radius:9px; margin-right:3px; padding:5px 12px; }
    QLabel#badge,QLabel#count { padding:1px 7px; }
    """,
    # Washi: calm paper. Rows are ruled by hairlines instead of boxed, tabs are underlined
    # and the focus bar carries the accent like a seal at its edge.
    "washi": """
    QFrame#masthead { background:%(panel)s; }
    QFrame#taskRow { border:0; border-bottom:1px solid %(soft_line)s; border-radius:0; background:transparent; }
    QFrame#taskRow:hover { background:%(panel)s; }
    QFrame#focusPanel { background:%(panel)s; border:1px solid %(soft_line)s; border-left:3px solid %(accent)s; }
    QTabBar::tab { background:transparent; border:0; border-bottom:2px solid transparent; padding:5px 12px; }
    QTabBar::tab:selected { border-bottom:2px solid %(accent)s; }
    QLabel#heading { letter-spacing:1px; }
    QLabel#badge,QLabel#count { border-radius:8px; padding:1px 6px; }
    QHeaderView::section { background:%(panel)s; }
    """,
    # Aurora: accents shade from the accent into a second hue; the rail and the focus bar
    # glow faintly, rows float flat until the pointer is over them.
    "aurora": """
    QWidget#navigationRail { background:qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 %(rail)s, stop:1 %(rail_glow)s); }
    QFrame#masthead { background:%(bg)s; }
    QPushButton#accent { background:qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %(accent)s, stop:1 %(glow)s); border:0; }
    QPushButton#accent:hover { background:qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %(accent_hover)s, stop:1 %(glow)s); }
    QFrame#focusPanel { background:qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %(raised)s, stop:1 %(panel)s); border:1px solid %(accent)s; }
    QFrame#homeStat,QFrame#statTile { background:qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 %(raised)s, stop:1 %(panel)s); }
    QFrame#taskRow { border:1px solid transparent; background:%(panel)s; }
    QFrame#taskRow:hover { border-color:%(line)s; }
    QPushButton:checked,QToolButton:checked { background:%(raised)s; }
    QTabBar::tab { background:transparent; border:0; border-bottom:2px solid transparent; padding:5px 12px; }
    QTabBar::tab:selected { border-bottom:2px solid %(glow)s; }
    QScrollBar::handle:hover { background:%(accent)s; }
    """,
    # Ukiyo-e: a real woodblock print behind the pages (ui/scenery.py). Surfaces are see-through
    # paper so the print shows, and text that sits straight on the print (headings, hints, tabs)
    # gets a paper backing, like a print's title cartouche, so it reads over the dark inks. The
    # rail and bands are painted, tabs are underlined in vermilion and headings are set in Mincho
    # with wide spacing.
    "ukiyoe": """
    QWidget#navigationRail { background:transparent; border-right:2px solid %(text)s; }
    QWidget#navigationRail QPushButton { background:transparent; border:1px solid transparent; }
    QWidget#navigationRail QPushButton:hover { background:rgba(255,255,255,30); border-color:rgba(255,255,255,70); }
    QWidget#navigationRail QPushButton:checked { background:rgba(255,255,255,40); border:1px solid %(danger)s; }
    QFrame#masthead,QFrame#utilityBar { background:transparent; border:0; }
    QWidget#workspace { background:%(wash)s; }
    QScrollArea,QScrollArea > QWidget#qt_scrollarea_viewport,QScrollArea > QWidget#qt_scrollarea_viewport > QWidget { background:transparent; }
    QWidget#contextPane { background:%(veil_soft)s; border-right:1px solid %(line)s; }
    QWidget#ticketInspector { background:%(veil_soft)s; border-left:1px solid %(line)s; }
    QFrame#panel,QFrame#postCard,QFrame#statTile,QFrame#homeStat { background:%(veil)s; border:1px solid %(ink_line)s; }
    QFrame#taskRow { background:%(veil)s; border:0; border-bottom:1px solid %(line)s; border-radius:0; }
    QFrame#taskRow:hover { background:%(panel)s; }
    QFrame#focusPanel { background:%(veil)s; border:1px solid %(ink_line)s; border-left:4px solid %(danger)s; }
    QListWidget,QTreeWidget,QTableWidget { background:%(veil)s; border:1px solid %(line)s; }
    QListWidget#ticketLane { background:%(veil_soft)s; }
    QTreeWidget#projectTree { background:transparent; border:0; }
    QListWidget#settingsNavigation { background:%(veil_soft)s; border:0; }
    /* The Assistant's transcript is a paper column the width of its message box; the scroll
       area around it stays see-through so the print shows at the sides. */
    QWidget#assistantTranscript { background:%(veil_soft)s; border-left:1px solid %(soft_line)s; border-right:1px solid %(soft_line)s; }
    /* Fields are paper set into the box they sit in, so they read as part of it. */
    QLineEdit,QPlainTextEdit,QComboBox,QSpinBox,QDateEdit,QTimeEdit,QDateTimeEdit,QToolButton#projectFilter { background:%(veil)s; border:1px solid %(soft_line)s; }
    QFrame#composer { background:%(veil)s; border:1px solid %(soft_line)s; }
    QFrame#codingBanner { background:%(veil)s; border:1px solid %(ink_line)s; border-left:4px solid %(code)s; }
    QLabel#heading,QLabel#ticketHeading { letter-spacing:2px; }
    QLabel#section { letter-spacing:1px; }
    QWidget#pageHeader { background:%(veil)s; border:1px solid %(ink_line)s; border-radius:%(radius)spx; }
    QWidget#pageHeader QLabel#heading { background:transparent; padding:0 4px; }
    QLabel#ticketHeading,QLabel#section { border:1px solid %(ink_line)s; }
    /* A background window holds a page or a block of Home: solid paper with an ink outline. The
       headings and hints inside a window sit on its paper, not on backings of their own. */
    QFrame#pageWindow { background:%(veil)s; border:1px solid %(ink_line)s; border-radius:%(radius)spx; }
    QFrame#panel QLabel#section,QFrame#panel QLabel#ticketHeading,QFrame#panel QLabel#muted,QFrame#panel QLabel#warning,
    QFrame#pageWindow QLabel#section,QFrame#pageWindow QLabel#ticketHeading,QFrame#pageWindow QLabel#muted,QFrame#pageWindow QLabel#warning { background:transparent; border:0; padding:0; }
    QLabel#ticketHeading,QLabel#section,QLabel#muted,QLabel#warning { background:%(veil)s; border-radius:%(radius)spx; padding:0 3px; }
    QPushButton#accent { border:1px solid %(text)s; }
    QTabBar::tab { background:%(veil)s; border:0; border-bottom:2px solid transparent; padding:5px 12px; }
    QTabBar::tab:selected { border-bottom:2px solid %(danger)s; color:%(accent)s; }
    QHeaderView::section { background:%(veil_raised)s; }
    QFrame#userMessage { background:%(veil_raised)s; border-left:3px solid %(danger)s; }
    QStatusBar { background:%(bg)s; }
    """,
    # Editor: monospace identifiers, editor-style tabs and a gutter line on rows.
    "editor": """
    QFrame#masthead { background:%(rail)s; }
    QFrame#taskRow { border:0; border-left:2px solid %(line)s; border-bottom:1px solid %(raised)s; border-radius:0; }
    QFrame#taskRow:hover { border-left-color:%(accent)s; }
    QTabBar::tab { background:%(raised)s; border:0; border-top:2px solid transparent; padding:5px 12px; }
    QTabBar::tab:selected { background:%(panel)s; border-top:2px solid %(accent)s; }
    QLabel#badge,QLabel#count { font-family:"%(mono)s",monospace; }
    """,
}


# Deadlines on the next work day (D-108): an orange that reads on dark and light themes.
DUE_NEXT = ("#f29a4a", "#b0521a")


def due_color(mark):
    """Red for a ticket due today or overdue, orange for the next work day, else muted."""
    if mark in ("overdue", "today"):
        return CURRENT["danger"]
    if mark == "next":
        return DUE_NEXT[0] if is_dark(CURRENT) else DUE_NEXT[1]
    return CURRENT["muted"]


def due_words(mark, due):
    """ "Due today", "Overdue · 12-01", "Due Mon 12-14" or "Due 12-20"."""
    if mark == "today":
        return "Due today"
    if mark == "overdue":
        return "Overdue · " + due[5:]
    if mark == "next":
        return "Due " + date.fromisoformat(due).strftime("%a") + " " + due[5:]
    return "Due " + due[5:]


def icon(name, color=None):
    return qta.icon("fa5s." + name, color=color or CURRENT["muted"])


def app_icon():
    return QIcon(str(files("dayframe").joinpath("resources/dayframe-icon.png")))
