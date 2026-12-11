"""Focused settings pages with a shared category menu."""

import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QSize, QTime, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QFormLayout,
    QLineEdit,
    QSpinBox,
    QCheckBox,
    QSystemTrayIcon,
    QPlainTextEdit,
    QAbstractItemView,
    QTimeEdit,
    QLabel,
    QComboBox,
    QGridLayout,
    QMenu,
    QToolButton,
    QFileDialog,
)
from ...code.github import API_URL, TOKEN_PAGE, GitHub, check_api_url
from ...integrations import assistant as AI
from ...integrations import llm
from ...integrations import trace as T
from ...integrations import locforge as LF
from ...integrations import outlook as OL
from ...integrations import skills as SK
from ...integrations import web as WEB
from ...core import preferences as PREFS
from ...core import receipts as RC
from ...core import timezones as TZ
from ...core.palettes import (
    ADVANCED_ROLES,
    CORE_ROLES,
    CUSTOM,
    THEME_IDS,
    THEMES,
    default_scheme,
    palette,
    scheme_colors,
    schemes,
    theme_label,
)
from ..code_dialogs import confirm
from ..color_picker import ColorSwatchButton, PalettePreview
from ..theme import SUGGESTED_MONO_FONTS, SUGGESTED_UI_FONTS, apply_theme, icon, installed_families
from ..widgets import label, button, column, row, panel, scroll, combo, fit_text_width
from ..zone_picker import ZonePicker
from .thinking import caps_text, size_text

WINDOW_SIZES = ((1280, 800), (1440, 900), (1600, 1000))


def swatch(colors, size=16):
    """Small icon showing a scheme's background beside its accent."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.fillRect(0, 0, size // 2, size, QColor(colors["bg"]))
    painter.fillRect(size // 2, 0, size - size // 2, size, QColor(colors["accent"]))
    painter.setPen(QColor(colors["line"]))
    painter.drawRect(0, 0, size - 1, size - 1)
    painter.end()
    return QIcon(pixmap)


def font_choices(suggested):
    """("", "Theme default") first, then installed suggestions, then every other installed family."""
    installed = installed_families()
    first = [installed[name.casefold()] for name in suggested if name.casefold() in installed]
    rest = sorted((name for name in installed.values() if name not in first), key=str.casefold)
    return [("", "Theme default")] + [(name, name) for name in dict.fromkeys(first + rest)]


def font_combo(suggested, current):
    box = combo(font_choices(suggested))
    for index in range(1, box.count()):
        if box.itemData(index) in suggested:
            box.setItemData(index, QFont(box.itemData(index)), Qt.FontRole)
    if current and box.findData(current) < 0:
        box.addItem(current + " (not installed)", current)
    box.setCurrentIndex(max(0, box.findData(current or "")))
    box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(16)
    box.setMaxVisibleItems(18)
    return box


def read_field(widget):
    if isinstance(widget, ZonePicker):
        return widget.zone()
    if isinstance(widget, QCheckBox):
        return widget.isChecked()
    if isinstance(widget, QPlainTextEdit):
        return widget.toPlainText()
    if isinstance(widget, QTimeEdit):
        return widget.time().toString("HH:mm")
    if isinstance(widget, QComboBox):
        return widget.currentData()
    if isinstance(widget, QSpinBox):
        return widget.value()
    return widget.text()


def write_field(widget, value):
    if value is None:
        return
    if isinstance(widget, ZonePicker):
        widget.set_zone(value)
    elif isinstance(widget, QCheckBox):
        widget.setChecked(bool(value))
    elif isinstance(widget, QPlainTextEdit):
        widget.setPlainText(value)
    elif isinstance(widget, QTimeEdit):
        widget.setTime(QTime.fromString(value, "HH:mm"))
    elif isinstance(widget, QComboBox):
        index = widget.findData(value)
        if index >= 0:
            widget.setCurrentIndex(index)
    elif isinstance(widget, QSpinBox):
        widget.setValue(value)
    else:
        widget.setText(value)


def mcp_command(root):
    """The command that starts DayFrame's MCP server for this profile, and the folder holding
    the dayframe package, which Python must be able to import it from."""
    python = sys.executable
    if getattr(sys, "frozen", False):
        python = "python"
    checkout = str(Path(__file__).resolve().parents[3])
    return [python, "-m", "dayframe.notes_mcp", "--data-dir", str(root)], checkout


def quoted(part):
    return '"' + part + '"' if " " in part else part


class SettingsPanel(QWidget):
    SECTIONS = (
        (
            "view",
            "View",
            "desktop",
            "Adjust text size, spacing, panel sizes, your time zone and world clocks.",
        ),
        ("theme", "Theme", "palette", "Choose the theme, colors, corners and fonts of DayFrame."),
        ("data", "Local data", "database", "Back up your workspace, load example projects or start over."),
        (
            "sync",
            "Sync",
            "sync-alt",
            "Connect this device to your private LAN hub, review conflicts and connect GitHub.",
        ),
        (
            "integrations",
            "Integrations",
            "plug",
            "Notifications and reminders, meetings from Outlook, receipts, translation with LocForge and the "
            "local AI.",
        ),
        ("account", "Account", "user", "Manage your local password and sign-in."),
    )

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setObjectName("settingsPanel")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.navigation = QListWidget()
        self.navigation.setObjectName("settingsNavigation")
        self.navigation.setAccessibleName("Settings sections")
        self.navigation.setFixedWidth(168)
        self.navigation.setIconSize(QSize(16, 16))
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.pages = QStackedWidget()
        self.pages.setMinimumWidth(0)
        self.pages.setMaximumWidth(820)
        self.fields = {}
        self.section_items = {}
        layout.addWidget(self.navigation)
        layout.addWidget(self.pages, 1)
        layout.addStretch()
        for key, title, glyph, description in self.SECTIONS:
            item = QListWidgetItem(icon(glyph), title)
            item.setSizeHint(QSize(0, max(40, self.navigation.fontMetrics().height() + 24)))
            item.setData(Qt.UserRole, key)
            item.setToolTip(description)
            self.navigation.addItem(item)
            self.section_items[key] = item
            content, body = column(margins=1, spacing=12)
            body.addWidget(label(title, "captureHeading"))
            hint = label(description, "muted")
            hint.setWordWrap(True)
            body.addWidget(hint)
            getattr(self, "build_" + key)(body)
            body.addStretch()
            for hint in content.findChildren(QLabel):
                if len(hint.text()) > 60:
                    hint.setWordWrap(True)
            page = scroll(content)
            page.setObjectName("settings-" + key)
            page.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.pages.addWidget(page)
        self.navigation.currentRowChanged.connect(self.select_section)
        index = next(
            (i for i, section in enumerate(self.SECTIONS) if section[0] == window.settings_section), 0
        )
        self.navigation.setCurrentRow(index)

    def select_section(self, index):
        if index < 0:
            return
        self.pages.setCurrentIndex(index)
        self.window.settings_section = self.SECTIONS[index][0]

    def form(self, body, title):
        card, layout = panel(title)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setSpacing(8)
        layout.addLayout(form)
        body.addWidget(card)
        return layout, form

    def field(self, form, title, key, widget):
        widget.setAccessibleName(title)
        self.fields[key] = widget
        form.addRow(title, widget)
        return widget

    def spin(self, form, title, key, value, bounds, step, suffix=""):
        box = self.field(form, title, key, QSpinBox())
        box.setRange(*bounds)
        box.setSingleStep(step)
        box.setSuffix(suffix)
        box.setValue(value)
        return box

    # View ---------------------------------------------------------------------------------

    def build_view(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Text and spacing")
        self.spin(form, "Text size", "textScale", settings["textScale"], PREFS.TEXT_SCALE, 5, "%")
        self.spin(
            form, "Heading size", "headingScale", settings["headingScale"], PREFS.HEADING_SCALE, 10, "%"
        )
        self.field(form, "Density", "density", combo(PREFS.DENSITIES, settings["density"]))
        layout.addWidget(
            label(
                "90% is the standard text size. Density changes the padding inside controls and lists.",
                "muted",
            )
        )
        layout, form = self.form(body, "Panels and window")
        self.spin(form, "Projects pane", "sidebarWidth", settings["sidebarWidth"], (140, 280), 10, " px")
        self.spin(
            form, "Ticket inspector", "inspectorWidth", settings["inspectorWidth"], (240, 420), 10, " px"
        )
        sizes = [
            button("%d × %d" % size, lambda checked=False, s=size: self.resize_window(*s), "expand")
            for size in WINDOW_SIZES
        ]
        sizes.append(button("Maximize", self.window.showMaximized, "expand-arrows-alt"))
        for widget in sizes:
            widget.setAccessibleName("Window size " + widget.text())
        form.addRow("Window size", row(*sizes[:2], None))
        form.addRow("", row(*sizes[2:], None))
        layout.addWidget(label("Window sizes apply immediately and are limited to your screen.", "muted"))
        layout, form = self.form(body, "Date and time")
        zone = self.field(form, "Time zone", "timezone", ZonePicker(settings["timezone"]))
        self.zone_now = label("", "muted")
        form.addRow("", self.zone_now)
        zone.currentIndexChanged.connect(self.show_zone_time)
        zone.editTextChanged.connect(self.show_zone_time)
        clocks = list(settings.get("worldClocks", [])) + [""] * PREFS.MAX_WORLD_CLOCKS
        for index in range(PREFS.MAX_WORLD_CLOCKS):
            self.field(
                form, "World clock %d" % (index + 1), "worldClock%d" % index, ZonePicker(clocks[index], True)
            )
        layout.addWidget(
            label(
                "The time zone sets the calendar, deadlines and daily totals. World clocks show the "
                "current time in other places in the bottom bar. Type a city or a UTC offset to search.",
                "muted",
            )
        )
        self.show_zone_time()
        body.addWidget(row(button("Apply view settings", self.apply_view, "check", True), None))

    def show_zone_time(self):
        zone = self.fields["timezone"].zone()
        self.zone_now.setText("Now: " + TZ.describe(zone) if PREFS.valid_zone(zone) else "Unknown time zone")

    def resize_window(self, width, height):
        screen = self.window.screen().availableGeometry()
        self.window.showNormal()
        self.window.resize(min(width, screen.width() - 20), min(height, screen.height() - 40))

    def apply_view(self):
        clocks = [self.fields["worldClock%d" % index].zone() for index in range(PREFS.MAX_WORLD_CLOCKS)]
        self.save_preferences(
            {
                "density": self.fields["density"].currentData(),
                "textScale": self.fields["textScale"].value(),
                "headingScale": self.fields["headingScale"].value(),
                "sidebarWidth": self.fields["sidebarWidth"].value(),
                "inspectorWidth": self.fields["inspectorWidth"].value(),
                "timezone": self.fields["timezone"].zone(),
                "worldClocks": list(dict.fromkeys(zone for zone in clocks if zone)),
            }
        )

    # Theme --------------------------------------------------------------------------------

    def build_theme(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Visual style")
        theme = self.field(
            form, "Theme", "theme", combo([(key, theme_label(key)) for key in THEME_IDS], settings["theme"])
        )
        self.field(form, "Corners", "cornerRadius", combo(PREFS.CORNER_STYLES, settings["cornerRadius"]))
        layout.addWidget(
            label(
                "Each theme has its own fonts, shapes and surfaces. System follows your OS appearance when applied.",
                "muted",
            )
        )
        # Each theme remembers its own scheme and custom colors, so switching themes never loses a choice.
        self.pending_colors = dict(settings.get("themeColors", {}))
        self.pending_custom = {k: dict(v) for k, v in settings.get("customColors", {}).items()}
        layout, form = self.form(body, "Colors")
        self.color_title = layout.itemAt(0).widget()
        self.color_form = form
        self.color_scheme = self.field(form, "Color scheme", "themeColor", QComboBox())
        self.color_hint = label("", "muted")
        layout.addWidget(self.color_hint)
        self.preview = PalettePreview()
        layout.addWidget(self.preview)
        self.build_custom_editor(layout)
        theme.currentIndexChanged.connect(self.show_color_schemes)
        self.color_scheme.currentIndexChanged.connect(self.remember_color_scheme)
        layout, form = self.form(body, "Fonts")
        self.field(form, "Interface", "fontFamily", font_combo(SUGGESTED_UI_FONTS, settings["fontFamily"]))
        self.field(
            form, "Headings", "headingFamily", font_combo(SUGGESTED_UI_FONTS, settings["headingFamily"])
        )
        self.field(
            form, "Numbers and clocks", "monoFamily", font_combo(SUGGESTED_MONO_FONTS, settings["monoFamily"])
        )
        layout.addWidget(
            label(
                "Theme default uses the theme's own font, falling back to an installed one. "
                "Suggested fonts are listed first when they are installed.",
                "muted",
            )
        )
        self.show_color_schemes()
        body.addWidget(row(button("Apply theme", self.apply_theme_settings, "palette", True), None))

    def build_custom_editor(self, layout):
        self.custom_editor, editor = column(spacing=6)
        editor.addWidget(label("Custom colors", "section"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        self.role_buttons = {}
        self.role_values = {}
        for index, (role, title) in enumerate(CORE_ROLES):
            self._color_row(grid, index // 2, (index % 2) * 3, role, title)
        grid.setColumnMinimumWidth(2, 24)
        grid.setColumnStretch(5, 1)
        editor.addLayout(grid)
        start = QToolButton()
        start.setText("Start from a scheme")
        start.setPopupMode(QToolButton.InstantPopup)
        start.setIcon(icon("fill-drip"))
        start.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.start_menu = QMenu(start)
        start.setMenu(self.start_menu)
        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("Advanced colors")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setArrowType(Qt.RightArrow)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        editor.addWidget(row(start, self.advanced_toggle, None))
        self.advanced, advanced = column(spacing=4)
        advanced.addWidget(
            label("Override individual elements. Automatic follows the matching main color above.", "muted")
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        self.reset_buttons = {}
        for index, (role, title, _) in enumerate(ADVANCED_ROLES):
            self._color_row(grid, index, 0, role, title, resettable=True)
        advanced.addLayout(grid)
        self.advanced.setVisible(False)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        editor.addWidget(self.advanced)
        layout.addWidget(self.custom_editor)

    def _color_row(self, grid, line, column_, role, title, resettable=False):
        def swatches():
            colors = self.current_palette()
            return [(name, colors[key]) for key, name in CORE_ROLES]

        picker = ColorSwatchButton("#000000", title, swatches)
        picker.colorPicked.connect(lambda color, r=role: self.set_custom_color(r, color))
        self.role_buttons[role] = picker
        grid.addWidget(label(title), line, column_)
        grid.addWidget(picker, line, column_ + 1)
        if resettable:
            # Only advanced rows show their value ("Automatic" or the chosen color).
            value = label("", "muted")
            self.role_values[role] = value
            grid.addWidget(value, line, column_ + 2)
            reset = button("", lambda checked=False, r=role: self.reset_custom_color(r), "undo")
            reset.setObjectName("iconOnly")
            reset.setToolTip("Use automatic color")
            reset.setAccessibleName("Reset " + title)
            self.reset_buttons[role] = reset
            grid.addWidget(reset, line, column_ + 3)
            grid.setColumnMinimumWidth(column_ + 2, 70)
            grid.setColumnStretch(column_ + 4, 1)
        else:
            picker.setToolTip(title)

    def _toggle_advanced(self, checked):
        self.advanced.setVisible(checked)
        self.advanced_toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)

    def chosen_theme(self):
        return self.fields["theme"].currentData()

    def current_palette(self):
        theme = self.chosen_theme()
        if theme not in THEMES:
            return palette("graphite")
        scheme = self.pending_colors.get(theme) or default_scheme(theme)
        return palette(theme, scheme, self.pending_custom.get(theme))

    def show_color_schemes(self):
        """List the color schemes of the theme currently chosen in the Theme box."""
        theme = self.chosen_theme()
        options = schemes(theme)
        chosen = self.pending_colors.get(theme) or (default_scheme(theme) if options else None)
        scheme = self.color_scheme
        scheme.blockSignals(True)
        scheme.clear()
        for key, name in options:
            scheme.addItem(swatch(scheme_colors(theme, key)), name, key)
        if options:
            scheme.insertSeparator(scheme.count())
            scheme.addItem(swatch(palette(theme, CUSTOM, self.pending_custom.get(theme))), "Custom…", CUSTOM)
        scheme.setCurrentIndex(scheme.findData(chosen))
        scheme.blockSignals(False)
        self.color_form.setRowVisible(scheme, bool(options))
        self.preview.setVisible(bool(options))
        if options:
            self.color_title.setText(theme_label(theme) + " colors")
            self.color_hint.setText(
                "Changes only the colors of the "
                + theme_label(theme)
                + " theme. Each theme remembers its own choice. Choose Custom… to pick every color yourself."
            )
            self.start_menu.clear()
            for key, name in options:
                self.start_menu.addAction(
                    swatch(scheme_colors(theme, key)), name, lambda k=key: self.seed_custom(k, replace=True)
                )
        else:
            self.color_title.setText("Colors")
            self.color_hint.setText(
                "System uses Paper in a light OS appearance and Graphite in a dark one, "
                "each with the color scheme chosen for that theme."
            )
        self.refresh_custom_editor()

    def remember_color_scheme(self):
        key = self.color_scheme.currentData()
        theme = self.chosen_theme()
        if key is None:
            return
        previous = self.pending_colors.get(theme) or default_scheme(theme)
        if key == CUSTOM and theme not in self.pending_custom:
            # A new custom palette starts from the scheme that was selected before.
            self.seed_custom(previous if previous != CUSTOM else default_scheme(theme))
        self.pending_colors[theme] = key
        self.refresh_custom_editor()

    def seed_custom(self, scheme, replace=False):
        theme = self.chosen_theme()
        colors = scheme_colors(theme, scheme)
        # Starting over from a scheme also clears advanced overrides.
        self.pending_custom[theme] = {role: colors[role] for role, _ in CORE_ROLES}
        if replace:
            self.pending_colors[theme] = CUSTOM
            self.color_scheme.blockSignals(True)
            self.color_scheme.setCurrentIndex(self.color_scheme.findData(CUSTOM))
            self.color_scheme.blockSignals(False)
            self.refresh_custom_editor()

    def set_custom_color(self, role, color):
        theme = self.chosen_theme()
        if theme not in self.pending_custom:
            self.seed_custom(default_scheme(theme))
        self.pending_custom[theme][role] = color
        self.refresh_custom_editor()

    def reset_custom_color(self, role):
        self.pending_custom.get(self.chosen_theme(), {}).pop(role, None)
        self.refresh_custom_editor()

    def refresh_custom_editor(self):
        theme = self.chosen_theme()
        custom = theme in THEMES and self.pending_colors.get(theme) == CUSTOM
        self.custom_editor.setVisible(custom)
        colors = self.current_palette()
        self.preview.set_colors(colors)
        saved = self.pending_custom.get(theme, {})
        for role, picker in self.role_buttons.items():
            picker.set_color(colors[role])
            if role in self.reset_buttons:
                self.role_values[role].setText(colors[role] if role in saved else "Automatic")
                self.reset_buttons[role].setEnabled(role in saved)
        index = self.color_scheme.findData(CUSTOM)
        if index >= 0:
            self.color_scheme.setItemIcon(index, swatch(palette(theme, CUSTOM, saved)))

    def apply_theme_settings(self):
        self.save_preferences(
            {
                "theme": self.chosen_theme(),
                "themeColors": dict(self.pending_colors),
                "customColors": {k: dict(v) for k, v in self.pending_custom.items()},
                "cornerRadius": self.fields["cornerRadius"].currentData(),
                "fontFamily": self.fields["fontFamily"].currentData() or "",
                "headingFamily": self.fields["headingFamily"].currentData() or "",
                "monoFamily": self.fields["monoFamily"].currentData() or "",
            }
        )

    # Saving -------------------------------------------------------------------------------

    def save_preferences(self, patch):
        # Rebuilding themed widgets must not discard entries or color drafts on the other pages.
        values = {key: read_field(widget) for key, widget in self.fields.items()}
        drafts = (dict(self.pending_colors), {k: dict(v) for k, v in self.pending_custom.items()})
        advanced_open = self.advanced_toggle.isChecked()
        if not self.window.execute("settings.save", patch, refresh=False):
            return
        apply_theme(self.window.data["settings"])
        self.window.build_shell()
        self.window.refresh()
        panel_ = self.window.settings_panel
        panel_.pending_colors, panel_.pending_custom = drafts
        for key, value in values.items():
            widget = panel_.fields.get(key)
            if widget is not None and key != "themeColor":
                write_field(widget, value)
        panel_.show_color_schemes()
        panel_.advanced_toggle.setChecked(advanced_open)

    # Local data, sync and account ----------------------------------------------------------

    def build_data(self, body):
        card, layout = panel("Database backup")
        path = label("SQLite storage: " + str(self.window.store.root / "timemanager.db"), "muted")
        path.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        layout.addWidget(path)
        layout.addWidget(row(button("Back up database", self.window.backup, "database"), None))
        layout.addWidget(
            label(
                "Backups contain your project data and password verifier. Protect them with your disk or backup encryption.",
                "muted",
            )
        )
        body.addWidget(card)
        card, layout = panel("Example workspace")
        layout.addWidget(label("Add example projects and tickets to explore DayFrame.", "muted"))
        layout.addWidget(
            row(button("Load example workspace", lambda: self.window.execute("examples.load")), None)
        )
        body.addWidget(card)
        card, layout = panel("Demo workspace")
        layout.addWidget(
            label(
                "A larger sample with eight projects, about ninety tickets with history, comments and "
                "screenshots, three weeks of tracked time, scheduled work and events. Use it in an empty "
                "workspace to explore the statistics and views.",
                "muted",
            )
        )
        layout.addWidget(
            row(button("Load demo workspace", lambda: self.window.execute("demo.load"), "flask"), None)
        )
        body.addWidget(card)
        card, layout = panel("Clear workspace")
        note = label(
            "Start over with an empty workspace. Every project, ticket, event, time entry, comment and "
            "repository connection on this device is deleted; your account and preferences stay. A full "
            "backup is saved first, and you are asked to confirm.",
            "muted",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addWidget(row(button("Clear workspace…", self.window.clear_workspace, "trash-alt"), None))
        body.addWidget(card)

    def build_sync(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Private LAN connection")
        url = self.field(form, "Hub address", "syncUrl", QLineEdit(settings.get("syncUrl", "")))
        url.setPlaceholderText("https://linux-hub:47831")
        fingerprint = self.field(
            form, "Certificate fingerprint", "syncFingerprint", QLineEdit(settings.get("syncFingerprint", ""))
        )
        fingerprint.setPlaceholderText("SHA-256 of the trusted hub certificate")
        for key, title in (("password", "Account password"), ("setupToken", "Private setup token")):
            widget = self.field(form, title, key, QLineEdit())
            widget.setEchoMode(QLineEdit.Password)
        layout.addWidget(
            label(
                "Use Connect for an existing hub account; Publish creates this account on your private hub.",
                "muted",
            )
        )
        layout.addWidget(
            row(
                button("Connect", lambda: self.connect_hub(False), "link"),
                button("Publish account to hub", lambda: self.connect_hub(True), "upload"),
                None,
            )
        )
        card, layout = panel("Synchronization")
        enabled = QCheckBox("Automatically sync while the app is open")
        enabled.setChecked(settings.get("syncEnabled", False))
        enabled.toggled.connect(
            lambda value: self.window.execute("settings.save", {"syncEnabled": value}, refresh=False)
        )
        layout.addWidget(enabled)
        layout.addWidget(row(button("Sync now", self.window.sync_now, "sync-alt"), None))
        layout.addWidget(
            label(
                self.window.sync.state.get("error")
                or "Credentials use the OS keyring when available; otherwise they last for this session.",
                "muted",
            )
        )
        body.addWidget(card)
        self.build_github(body, settings)
        conflicts = self.window.data["conflicts"]
        if conflicts:
            self.section_items["sync"].setText(f"Sync ({len(conflicts)})")
            card, layout = panel("Sync conflicts · " + str(len(conflicts)))
            for conflict in conflicts:
                details = label(
                    conflict["kind"]
                    + " · "
                    + conflict["entity_id"][:8]
                    + " · "
                    + ", ".join(conflict["fields"])
                )
                details.setWordWrap(True)
                review = button(
                    "Review conflict", lambda checked=False, c=conflict: self.window.review_conflict(c)
                )
                review.setAccessibleName(
                    "Review " + conflict["kind"] + " conflict " + conflict["entity_id"][:8]
                )
                layout.addWidget(row(details, review))
            body.addWidget(card)

    def build_github(self, body, settings):
        layout, form = self.form(body, "GitHub")
        token = self.field(form, "Access token", "githubToken", QLineEdit())
        token.setEchoMode(QLineEdit.Password)
        token.setPlaceholderText("ghp_… or github_pat_…")
        api = self.field(
            form, "API address", "githubApiUrl", QLineEdit(settings.get("githubApiUrl") or API_URL)
        )
        api.setPlaceholderText(API_URL)
        user = settings.get("githubUser", "")
        connected = bool(user and self.window.github_token())
        self.github_status = label(
            "Connected as " + user if connected else "No GitHub token saved on this device.",
            "section" if connected else "muted",
        )
        layout.addWidget(self.github_status)
        layout.addWidget(
            label(
                "DayFrame uses the token for pull requests, issues, checks, releases and merges on the "
                "Code page. A classic token needs the repo scope (add workflow to change Actions files); "
                "a fine-grained token needs read and write access to Contents, Pull requests and Issues "
                "on your repositories. The token is kept in the OS credential store, never in the "
                "database, backups or sync. Git push and pull keep using git's own credentials.",
                "muted",
            )
        )
        remove = button("Remove token", self.remove_github_token, "trash-alt")
        remove.setEnabled(bool(self.window.github_token()))
        layout.addWidget(
            row(
                button("Save and test", self.save_github_token, "check", True),
                remove,
                button(
                    "Create a token on GitHub",
                    lambda: QDesktopServices.openUrl(QUrl(TOKEN_PAGE)),
                    "external-link-alt",
                ),
                None,
            )
        )

    def save_github_token(self):
        token = self.fields["githubToken"].text().strip() or self.window.github_token()
        try:
            api = check_api_url(self.fields["githubApiUrl"].text().strip() or API_URL)
        except ValueError as exc:
            self.github_status.setText(str(exc))
            return
        if not token:
            self.github_status.setText("Paste a token first.")
            return
        self.fields["githubToken"].clear()
        self.github_status.setText("Checking the token with GitHub…")
        window = self.window
        store = self.token_store()

        def work():
            viewer = GitHub(token, api).viewer()
            return {"viewer": viewer, "remembered": store.set(token)}

        def done(result):
            window.set_github_token(token)
            viewer = result["viewer"]
            window.execute(
                "settings.save", {"githubUser": viewer["login"], "githubApiUrl": api}, refresh=False
            )
            where = (
                "in the OS credential store"
                if result["remembered"]
                else "for this session only (no secure credential store)"
            )
            scopes = " · scopes: " + viewer["scopes"] if viewer.get("scopes") else ""
            window.toast.setText("GitHub connected as " + viewer["login"] + ", token saved " + where)
            if window.page == "Settings" and getattr(window, "settings_panel", None) is self:
                self.github_status.setText("Connected as " + viewer["login"] + scopes)

        window.run_async(work, done)

    def token_store(self):
        self.window.github_token()
        return self.window.github_tokens

    def remove_github_token(self):
        if not confirm(
            self.window,
            "Remove GitHub token",
            "Remove the GitHub token from this device? The Code page stops reaching GitHub until you add one again. "
            "Revoke it on GitHub as well if you no longer use it.",
            action="Remove",
        ):
            return
        self.token_store().delete()
        self.window.set_github_token(None)
        self.window.execute("settings.save", {"githubUser": ""}, refresh=False)
        self.github_status.setText("No GitHub token saved on this device.")
        self.window.toast.setText("GitHub token removed")

    def connect_hub(self, publish):
        params = {
            "url": self.fields["syncUrl"].text().strip(),
            "fingerprint": self.fields["syncFingerprint"].text().strip(),
            "password": self.fields["password"].text(),
            "setupToken": self.fields["setupToken"].text(),
        }
        self.fields["password"].clear()
        self.fields["setupToken"].clear()
        self.window.run_async(
            lambda: self.window.sync.publish(params) if publish else self.window.sync.connect(params),
            self.window.sync_finished,
        )

    # Integrations ---------------------------------------------------------------------------

    def time_field(self, form, title, key, value):
        edit = self.field(form, title, key, QTimeEdit(QTime.fromString(value or "00:00", "HH:mm")))
        edit.setDisplayFormat("HH:mm")
        fit_text_width(edit, "88:88", 36)
        return edit

    def build_integrations(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Notifications")
        reminders = self.field(form, "", "notifyReminders", QCheckBox("Remind me about events and deadlines"))
        reminders.setChecked(settings["notifyReminders"])
        desktop = self.field(form, "", "notifyDesktop", QCheckBox("Show desktop notifications"))
        desktop.setChecked(settings["notifyDesktop"])
        self.time_field(form, "All-day items", "allDayReminderAt", settings["allDayReminderAt"])
        quiet = self.field(form, "", "quietHours", QCheckBox("Quiet hours: no desktop notifications"))
        quiet.setChecked(bool(settings["quietStart"] and settings["quietEnd"]))
        start = self.time_field(form, "From", "quietStart", settings["quietStart"] or "22:00")
        end = self.time_field(form, "To", "quietEnd", settings["quietEnd"] or "07:00")
        for widget in (start, end):
            widget.setEnabled(quiet.isChecked())
            quiet.toggled.connect(widget.setEnabled)
        notes = [
            "Reminders are off for every event and deadline until you choose Remind me on it. "
            "All-day events and deadlines remind at the time above. Reminders missed while DayFrame "
            "was closed show once when it opens, for up to a day.",
            "During quiet hours reminders still collect under the bell. Notification history stays on "
            "this device and is never synced.",
        ]
        if not QSystemTrayIcon.isSystemTrayAvailable():
            notes.append("This desktop has no notification area, so reminders appear under the bell only.")
        for text in notes:
            layout.addWidget(label(text, "muted"))
        body.addWidget(
            row(
                button("Apply notification settings", self.apply_notifications, "check", True),
                button("Send a test notification", self.window.send_test_notification, "bell"),
                None,
            )
        )

        if OL.available():
            self.build_outlook(body)
        self.build_receipts(body)
        self.build_translation(body)
        self.build_knowledge(body)
        self.build_local_ai(body)

    def build_outlook(self, body):
        """Meetings from classic Outlook (D-119): on or off, booking ended meetings, and how
        the last read went."""
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Meetings from Outlook")
        enabled = self.field(form, "", "outlookImport", QCheckBox("Import meetings from classic Outlook"))
        enabled.setChecked(settings["outlookImport"])
        book = self.field(
            form,
            "",
            "outlookAutoBook",
            QCheckBox("Book ended meetings whose codes the rules decide"),
        )
        book.setChecked(settings["outlookAutoBook"])
        state = label(self.window.outlook_state or "Not read yet since DayFrame opened.", "muted")
        state.setObjectName("outlookState")
        state.setWordWrap(True)
        layout.addWidget(state)
        for text in (
            "While DayFrame is open it reads classic Outlook's calendar every 15 minutes, from this "
            "week's Sunday to four weeks ahead. It reads each meeting's title, times, place and "
            "categories only, never its message, attendees or join link, and signs in nowhere. A "
            "closed Outlook is started in the background and closed again. The new Outlook cannot be "
            "read this way.",
            "Each meeting becomes a Meeting ticket in the Calendar project, or joins an event you "
            "already entered for it. Labels that book work codes join it when the title names them "
            "(ACME in “[ACME] Review”) or they are among its Outlook categories, and a meeting "
            "with the same title as earlier ones gets their codes. Outlook's changes follow unless "
            "you changed that field yourself; a cancelled meeting still to come goes to the Trash.",
            "A meeting that ended this week goes on the timesheet by itself when its labels, "
            "project or earlier meetings decide both codes; the others wait in Book past events, "
            "or the local AI can propose their codes as cards you apply. Booked meetings come out "
            "of General work's fill.",
        ):
            layout.addWidget(label(text, "muted"))
        body.addWidget(
            row(
                button("Apply Outlook settings", self.apply_outlook, "check", True),
                button("Import now", lambda: self.window.import_meetings(), "sync-alt"),
                None,
            )
        )
        body.addWidget(
            row(button("Ask the local AI about the rest", self.window.ask_about_meetings, "robot"), None)
        )

    def apply_outlook(self):
        turned_on = (
            self.fields["outlookImport"].isChecked() and not self.window.data["settings"]["outlookImport"]
        )
        self.save_preferences(
            {
                "outlookImport": self.fields["outlookImport"].isChecked(),
                "outlookAutoBook": self.fields["outlookAutoBook"].isChecked(),
            }
        )
        if turned_on:
            self.window.import_meetings()

    def build_receipts(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Receipts for 楽楽精算")
        enabled = self.field(form, "", "receiptsEnabled", QCheckBox("Show the Receipts page"))
        enabled.setChecked(settings["receiptsEnabled"])
        address = self.field(form, "楽楽精算 address", "rakurakuUrl", QLineEdit(settings["rakurakuUrl"]))
        address.setPlaceholderText("https://… (your company's 楽楽精算 sign-in page)")
        categories = self.field(
            form, "Categories", "receiptCategories", QPlainTextEdit("\n".join(settings["receiptCategories"]))
        )
        categories.setPlaceholderText("One per line, matching your company's 楽楽精算 categories")
        categories.setFixedHeight(76)
        self.field(
            form,
            "Dates copy as",
            "receiptDateSeparator",
            combo(RC.DATE_SEPARATORS, settings["receiptDateSeparator"]),
        )
        order = QListWidget()
        order.setAccessibleName("Copy all fields")
        order.setDragDropMode(QAbstractItemView.InternalMove)
        chosen = settings["receiptCopyOrder"]
        for key in chosen + [k for k, _ in RC.COPY_FIELDS if k not in chosen]:
            item = QListWidgetItem(RC.COPY_NAMES[key])
            item.setData(Qt.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if key in chosen else Qt.Unchecked)
            order.addItem(item)
        order.setFixedHeight(min(9, order.count()) * (order.sizeHintForRow(0) + 2) + 6)
        self.receipt_copy_order = order
        form.addRow("Copy all", order)
        for text in (
            "Copy all puts the ticked fields on the clipboard in this order, separated by tabs. Drag to reorder.",
            "Receipts and their files stay on this device: they are never synced, and only you remove them. "
            "DayFrame never signs in to, fills in or reads 楽楽精算. It opens the address above in your "
            "browser, copies text and offers files for drag and drop; you submit by hand.",
        ):
            layout.addWidget(label(text, "muted"))
        body.addWidget(row(button("Apply receipt settings", self.apply_receipts, "check", True), None))

    def build_translation(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Translation with LocForge")
        default = LF.default_folder()
        folder = QLineEdit(settings["locforgeFolder"])
        folder.setPlaceholderText(default or "The folder with LocForge's .venv")
        folder.setAccessibleName("LocForge folder")
        self.fields["locforgeFolder"] = folder
        form.addRow(
            "LocForge folder",
            row(
                folder,
                button("Browse…", lambda: self.browse_folder(folder, "LocForge folder"), "folder-open"),
            ),
        )
        workspace = QLineEdit(settings["locforgeWorkspace"])
        workspace.setPlaceholderText("The workspace folder inside it")
        workspace.setAccessibleName("LocForge workspace")
        self.fields["locforgeWorkspace"] = workspace
        form.addRow(
            "Workspace",
            row(
                workspace,
                button("Browse…", lambda: self.browse_folder(workspace, "LocForge workspace"), "folder-open"),
            ),
        )
        actor = self.field(
            form, "Your name in LocForge", "locforgeActor", QLineEdit(settings["locforgeActor"])
        )
        actor.setPlaceholderText(LF.actor_for(self.window.data["account"]["username"]))
        self.locforge_note = label("", "muted")
        self.locforge_note.setWordWrap(True)
        self.locforge_note.hide()
        layout.addWidget(self.locforge_note)
        for text in (
            "The Translate page keeps translation jobs and runs LocForge's command line for them: "
            "import, Translate, QA and export. LocForge stays a separate program with its own "
            "database; lines are edited in its own window.",
            "Each job records its LocForge project, document and progress, so your other devices "
            "see where it stands. The folders are kept on this device only.",
        ):
            layout.addWidget(label(text, "muted"))
        body.addWidget(
            row(
                button("Apply translation settings", self.apply_translation, "check", True),
                button("Check LocForge", self.check_translation, "plug"),
                None,
            )
        )

    def build_knowledge(self, body):
        """Knowledge (D-120 to D-127): what the local AI may read, which tags make a note private,
        the one-time import of a Markdown folder, and how Claude reaches the notes."""
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Knowledge")
        reads = self.field(
            form,
            "",
            "notesAssistant",
            QCheckBox("Let the local AI read Knowledge (private notes too)"),
        )
        reads.setChecked(settings["notesAssistant"])
        summaries = self.field(
            form,
            "",
            "knowledgeSummaries",
            QCheckBox("Draft a summary when a ticket is finished"),
        )
        summaries.setChecked(settings["knowledgeSummaries"])
        summaries.setToolTip(
            "Only while the local AI is in use (the Assistant has found its model loaded); the "
            "draft waits in Knowledge > Review until you apply it."
        )
        private = QLineEdit(", ".join(settings["knowledgePrivateTags"]))
        private.setPlaceholderText("private")
        private.setAccessibleName("Private tags")
        private.setToolTip("Notes with one of these tags are private: Claude never sees them.")
        self.fields["knowledgePrivateTags"] = private
        form.addRow("Private tags", private)
        command, checkout = mcp_command(self.window.store.root)
        for text in (
            "Every ticket, meeting, working day, week, month, project and person has a note in "
            "Knowledge that DayFrame keeps up to date; your own text sits under it.",
            "Claude reads Knowledge through DayFrame's MCP server, without private notes and without "
            "text that looks like a password or key. Add it to Claude Code or Claude Desktop with "
            "the command below; it works while DayFrame is open or closed. What Claude proposes "
            "waits in Knowledge > Review until you apply it.",
        ):
            note = label(text, "muted")
            note.setWordWrap(True)
            layout.addWidget(note)
        shown = QLineEdit(" ".join(quoted(part) for part in command) + "   (PYTHONPATH=" + checkout + ")")
        shown.setReadOnly(True)
        shown.setAccessibleName("MCP server command")
        layout.addWidget(shown)
        if getattr(sys, "frozen", False):
            note = label(
                "The server runs from a source checkout of DayFrame with its Python, not from the "
                "packaged program.",
                "warning",
            )
            note.setWordWrap(True)
            layout.addWidget(note)
        layout.addWidget(
            row(
                button("Copy Claude setup", lambda: self.copy_mcp_setup(command, checkout), "copy"),
                button("Import a Markdown folder…", self.window.import_markdown_folder, "file-import"),
                None,
            )
        )
        body.addWidget(row(button("Apply Knowledge settings", self.apply_knowledge, "check", True), None))

    def apply_knowledge(self):
        tags = [t.strip().lstrip("#") for t in self.fields["knowledgePrivateTags"].text().split(",")]
        self.save_preferences(
            {
                "notesAssistant": self.fields["notesAssistant"].isChecked(),
                "knowledgeSummaries": self.fields["knowledgeSummaries"].isChecked(),
                "knowledgePrivateTags": [t for t in dict.fromkeys(tags) if t][:20],
            }
        )

    def copy_mcp_setup(self, command, checkout):
        server = {"command": command[0], "args": command[1:], "env": {"PYTHONPATH": checkout}}
        setup = {"mcpServers": {"dayframe": server}}
        QGuiApplication.clipboard().setText(json.dumps(setup, indent=2))
        self.window.toast.setText("Copied the MCP server setup for Claude")

    def browse_folder(self, edit, title):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose the " + title, edit.text() or edit.placeholderText()
        )
        if folder:
            edit.setText(folder)

    def translation_values(self):
        return {
            "locforgeFolder": self.fields["locforgeFolder"].text().strip(),
            "locforgeWorkspace": self.fields["locforgeWorkspace"].text().strip(),
            "locforgeActor": self.fields["locforgeActor"].text().strip(),
        }

    def apply_translation(self):
        self.window.locforge_status = None
        self.window.locforge_checked = 0.0
        self.save_preferences(self.translation_values())

    def check_translation(self):
        values = self.translation_values()
        actor = values["locforgeActor"] or LF.actor_for(self.window.data["account"]["username"])
        try:
            lf = LF.LocForge(values["locforgeFolder"], values["locforgeWorkspace"], actor)
        except ValueError as exc:
            self.locforge_note.setText(str(exc))
            self.locforge_note.show()
            return
        self.locforge_note.setText("Checking LocForge in " + str(lf.folder) + "…")
        self.locforge_note.show()
        panel_ = self

        def work():
            try:
                return {"ok": True, **lf.check()}
            except LF.LocForgeError as exc:
                return {"ok": False, "error": str(exc)}

        def done(status):
            try:
                if status["ok"]:
                    names = [p["name"] for p in status["projects"]]
                    text = "LocForge %s · workspace %s · projects: %s." % (
                        status["version"],
                        status["workspace"],
                        ", ".join(names) or "none yet",
                    )
                else:
                    text = status["error"]
                panel_.locforge_note.setText(text)
            except RuntimeError:
                pass  # the settings page was rebuilt meanwhile

        self.window.run_async(work, done, guard=False)

    def build_local_ai(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Local AI")
        address = self.field(form, "Address", "aiUrl", QLineEdit(settings["aiUrl"]))
        address.setPlaceholderText(llm.DEFAULT_URL)
        model = QComboBox()
        model.setEditable(True)
        model.setAccessibleName("Model")
        model.lineEdit().setPlaceholderText("The model LLMLauncher has loaded")
        if settings["aiModel"]:
            model.addItem(settings["aiModel"])
        model.setCurrentText(settings["aiModel"])
        self.ai_model = model
        form.addRow("Model", model)
        folder = self.field(form, "LLMLauncher folder", "aiLauncher", QLineEdit(settings["aiLauncher"]))
        default = llm.launcher_folder("")
        folder.setPlaceholderText(str(default) if default else "The folder with launcher.pyw")
        self.ai_state = label("", "muted")
        self.ai_state.setWordWrap(True)
        self.ai_state.hide()
        layout.addWidget(self.ai_state)
        for text in (
            "The Assistant page talks to the model LLMLauncher runs on this computer. Only addresses on "
            "this computer are accepted, so the model never sends work data anywhere. Leave the model "
            "empty to use the one already loaded.",
            "The assistant reads your workspace freely. Every change it suggests waits for you to apply "
            "it, and conversations stay on this device.",
        ):
            layout.addWidget(label(text, "muted"))
        self.ai_supports = label("", "muted")
        self.ai_supports.setObjectName("aiSupports")
        self.ai_supports.setWordWrap(True)
        layout.addWidget(self.ai_supports)
        self.show_ai_supports()
        body.addWidget(
            row(
                button("Apply local AI settings", self.apply_local_ai, "check", True),
                button("Check connection", self.check_local_ai, "plug"),
                None,
            )
        )
        body.addWidget(
            row(
                button("Check what it supports", self.check_ai_supports, "clipboard-check"),
                button("Start LLMLauncher", self.start_local_ai, "play"),
                None,
            )
        )
        self.build_ai_thinking(body)
        self.build_ai_permissions(body)
        self.build_ai_skills(body)
        self.build_ai_web(body)

    def build_ai_permissions(self, body):
        """What the assistant may do without asking (D-128)."""
        settings = self.window.data["settings"]
        layout, form = self.form(body, "What the assistant may do")
        changes = self.field(form, "", "aiAutoApply", QCheckBox("Make changes without asking, with Undo"))
        changes.setChecked(settings["aiAutoApply"])
        shots = self.field(form, "", "aiScreenshots", QCheckBox("Take screenshots of this computer's screen"))
        shots.setChecked(settings["aiScreenshots"])
        layout.addWidget(
            label(
                "Notes, tickets, projects, comments, events and work blocks it writes are saved when its "
                "answer ends; each one's card and Ctrl+Z undo them. Deleting or removing anything, time "
                "and the timesheet, work codes, the timer, commands and coding changes always wait for "
                "you to apply them. Screenshots go only to the local model, and into a note or comment "
                "when it puts them there; DayFrame steps aside while one of its screen is taken.",
                "muted",
            )
        )
        body.addWidget(
            row(button("Apply assistant permissions", self.apply_ai_permissions, "check", True), None)
        )

    def build_ai_skills(self, body):
        """Skills (D-129): on or off, the folder they come from and the ones found there."""
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Assistant skills")
        used = self.field(form, "", "aiSkills", QCheckBox("Let the assistant use skills"))
        used.setChecked(settings["aiSkills"])
        found = SK.find(self.window.skill_folders())
        names = label(
            ", ".join(s["name"] + ("" if s["source"] == "DayFrame" else " (yours)") for s in found)
            or "No skills found.",
        )
        names.setObjectName("aiSkillNames")
        names.setWordWrap(True)
        form.addRow("Skills", names)
        layout.addWidget(
            label(
                "A skill is a folder holding a SKILL.md, in the Agent Skills format: a name and a "
                "description at the top, then instructions, with any reference files beside it. Add "
                "your own, or skills from others, to the skills folder; one with the same name as "
                "DayFrame's replaces it. Each answer is told only the names and descriptions of the "
                "few skills that fit what you asked, and the assistant reads a skill's instructions "
                "only when it needs them, so skills cost little room. Scripts in skills are not run.",
                "muted",
            )
        )
        body.addWidget(
            row(
                button("Apply skills settings", self.apply_ai_skills, "check", True),
                button("Open skills folder", self.open_skills_folder, "folder-open"),
                None,
            )
        )

    def apply_ai_skills(self):
        self.save_preferences({"aiSkills": self.fields["aiSkills"].isChecked()})

    def open_skills_folder(self):
        folder = self.window.skills_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.window.toast.setText("The skills folder could not be made: " + str(exc))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve())))

    def apply_ai_permissions(self):
        self.save_preferences(
            {
                "aiAutoApply": self.fields["aiAutoApply"].isChecked(),
                "aiScreenshots": self.fields["aiScreenshots"].isChecked(),
            }
        )

    def build_ai_web(self, body):
        """Web access for the assistant (D-114): on or off, the search engine and its settings."""
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Assistant web access")
        allowed = self.field(
            form, "", "aiWeb", QCheckBox("Let the assistant search the web and read public pages")
        )
        allowed.setChecked(settings["aiWeb"])
        self.field(form, "Search with", "aiSearchEngine", combo(WEB.ENGINES, settings["aiSearchEngine"]))
        searx = self.field(form, "SearXNG address", "aiSearchUrl", QLineEdit(settings["aiSearchUrl"]))
        searx.setPlaceholderText("http://192.168.1.5:8888 (optional)")
        key = self.field(form, "Brave Search key", "aiSearchKey", QLineEdit())
        key.setEchoMode(QLineEdit.Password)
        account = self.window.store.account["id"]
        key.setPlaceholderText("Saved in the OS keyring" if WEB.search_key(account) else "Optional API key")
        layout.addWidget(
            label(
                "Search queries and the pages the assistant reads go to those sites, so it is told to keep "
                "workplace details out of searches, and queries naming a work code or ticket key are "
                "refused. It reads public addresses only, never this computer or the local network, "
                "honours robots.txt and treats page text as information, not instructions. Without a "
                "Brave Search key or a SearXNG server it searches Wikipedia and DuckDuckGo's instant "
                "answers. The key stays in the OS credential store, never in the database or sync.",
                "muted",
            )
        )
        forget = self.forget_key = button("Forget key", self.forget_search_key, "trash-alt")
        forget.setEnabled(bool(WEB.search_key(account)))
        body.addWidget(row(button("Apply web settings", self.apply_ai_web, "check", True), forget, None))

    def apply_ai_web(self):
        typed = self.fields["aiSearchKey"].text().strip()
        if typed:
            try:
                kept = WEB.save_search_key(self.window.store.account["id"], typed)
            except WEB.WebError as exc:
                self.window.toast.setText(str(exc))
                return
            if not kept:
                self.window.toast.setText("No secure OS keyring is available, so the key was not saved")
                return
            self.fields["aiSearchKey"].clear()
        self.save_preferences(
            {
                "aiWeb": self.fields["aiWeb"].isChecked(),
                "aiSearchEngine": self.fields["aiSearchEngine"].currentData(),
                "aiSearchUrl": self.fields["aiSearchUrl"].text().strip(),
            }
        )

    def forget_search_key(self):
        WEB.save_search_key(self.window.store.account["id"], "")
        self.fields["aiSearchKey"].setPlaceholderText("Optional API key")
        self.forget_key.setEnabled(False)
        self.window.toast.setText("Forgot the Brave Search key")

    def build_ai_thinking(self, body):
        settings = self.window.data["settings"]
        layout, form = self.form(body, "Assistant thinking")
        self.field(
            form,
            "Default thinking",
            "aiThinking",
            combo(T.LEVELS, settings["aiThinking"]),
        )
        self.field(
            form,
            "Show thinking",
            "aiThinkingDisplay",
            combo(PREFS.AI_DISPLAYS, settings["aiThinkingDisplay"]),
        )
        keep = self.field(
            form, "", "aiKeepThinking", QCheckBox("Keep each answer's full thinking and tool data")
        )
        keep.setChecked(settings["aiKeepThinking"])
        inspector = self.field(
            form, "", "aiInspector", QCheckBox("Inspector: keep what the latest answers sent and received")
        )
        inspector.setChecked(settings["aiInspector"])
        inspector.setToolTip(
            "Keeps the system message, the conversation sent, the tool list and the server's raw "
            "responses of the latest 5 answers, with full thinking kept, for Inspect on an answer's "
            "Copy menu. Turning it off removes what it kept."
        )
        self.field(
            form,
            "Remove thinking after",
            "aiThinkingDays",
            combo(PREFS.AI_THINKING_DAYS, settings["aiThinkingDays"]),
        )
        self.ai_kept = label("", "muted")
        self.ai_kept.setWordWrap(True)
        layout.addWidget(self.ai_kept)
        self.show_kept_thinking()
        layout.addWidget(
            label(
                "Thinking stays on this device and can quote your work. Removing it keeps the "
                "conversations, their answers and the folded summaries.",
                "muted",
            )
        )
        self.ai_remove_age = combo(
            ((7, "1 week"), (30, "1 month"), (90, "3 months"), (365, "1 year"), (0, "any age")), 30
        )
        self.ai_remove_age.setAccessibleName("Age of the thinking to remove")
        layout.addWidget(
            row(
                label("Remove thinking older than", "muted"),
                self.ai_remove_age,
                button("Remove…", self.remove_old_thinking, "trash-alt"),
                None,
            )
        )
        body.addWidget(row(button("Apply thinking settings", self.apply_ai_thinking, "check", True), None))

    def show_kept_thinking(self):
        size = self.window.store.runs_size()
        self.ai_kept.setText(
            "Thinking kept on this device: %s." % size_text(size) if size else "No thinking is kept yet."
        )

    def show_ai_supports(self):
        window = self.window
        caps = window.ai_caps()
        self.ai_supports.setText(
            "What the local server supports: "
            + caps_text(caps, AI.levels(caps) if caps.get("probed") else None)
        )

    def check_ai_supports(self):
        self.ai_supports.setText("Checking what the local server supports… this takes up to a minute.")
        panel_ = self

        def done(caps):
            try:
                if caps.get("error"):
                    panel_.ai_supports.setText(caps["error"])
                else:
                    panel_.ai_supports.setText(
                        "What the local server supports: " + caps_text(caps, AI.levels(caps))
                    )
            except RuntimeError:
                pass  # the settings page was rebuilt meanwhile

        if not self.window.probe_ai(self.window.ai_model(), done):
            self.ai_supports.setText("A check is already running; look again in a minute.")

    def apply_ai_thinking(self):
        inspector = self.fields["aiInspector"].isChecked()
        was = self.window.data["settings"]["aiInspector"]
        self.save_preferences(
            {
                "aiThinking": self.fields["aiThinking"].currentData(),
                "aiThinkingDisplay": self.fields["aiThinkingDisplay"].currentData(),
                "aiKeepThinking": self.fields["aiKeepThinking"].isChecked(),
                "aiThinkingDays": self.fields["aiThinkingDays"].currentData(),
                "aiInspector": inspector,
            }
        )
        if was and not self.window.data["settings"]["aiInspector"]:
            self.window.store.drop_inspected(keep=0)

    def remove_old_thinking(self):
        days = self.ai_remove_age.currentData()
        now = int(time.time() * 1000)
        before = now - days * 86_400_000 if days else now + 1
        older = "older than " + self.ai_remove_age.currentText() if days else "of every answer"
        if not confirm(
            self.window,
            "Remove thinking",
            "Remove the kept thinking %s from this device? Conversations, answers and their folded "
            "summaries stay." % older,
            action="Remove",
        ):
            return
        removed = self.window.store.remove_runs(before=before)
        self.show_kept_thinking()
        self.window.toast.setText(
            "Removed the thinking of %d answer%s" % (removed, "" if removed == 1 else "s")
        )

    def ai_note(self, text):
        self.ai_state.setText(text)
        self.ai_state.setVisible(bool(text))

    def local_ai_values(self):
        return {
            "aiUrl": self.fields["aiUrl"].text().strip() or llm.DEFAULT_URL,
            "aiModel": self.ai_model.currentText().strip(),
            "aiLauncher": self.fields["aiLauncher"].text().strip(),
        }

    def apply_local_ai(self):
        self.window.assistant_status = None
        self.window.assistant_checked = 0.0
        self.save_preferences(self.local_ai_values())

    def check_local_ai(self):
        values = self.local_ai_values()
        try:
            client = llm.Client(values["aiUrl"], values["aiModel"])
        except ValueError as exc:
            self.ai_note(str(exc))
            return
        self.ai_note("Checking " + client.url + "…")
        panel_ = self

        def done(status):
            try:
                if status["running"]:
                    names = status["models"]
                    typed = panel_.ai_model.currentText()
                    panel_.ai_model.clear()
                    panel_.ai_model.addItems(names)
                    panel_.ai_model.setCurrentText(typed or status["model"])
                    panel_.ai_note(
                        "Connected. Models: "
                        + (", ".join(names) or "none listed")
                        + (". Using " + status["model"] + "." if status["model"] else ".")
                    )
                else:
                    panel_.ai_note(status["error"])
            except RuntimeError:
                pass  # the settings page was rebuilt meanwhile

        self.window.run_async(client.status, done, guard=False)

    def start_local_ai(self):
        try:
            llm.start_launcher(self.fields["aiLauncher"].text().strip())
        except (ValueError, OSError) as exc:
            self.ai_note(str(exc))
            return
        self.ai_note("Starting LLMLauncher… check the connection in a few seconds.")

    def apply_receipts(self):
        order = self.receipt_copy_order
        keys = [
            order.item(i).data(Qt.UserRole)
            for i in range(order.count())
            if order.item(i).checkState() == Qt.Checked
        ]
        lines = self.fields["receiptCategories"].toPlainText().splitlines()
        categories = list(dict.fromkeys(line.strip() for line in lines if line.strip()))
        self.save_preferences(
            {
                "receiptsEnabled": self.fields["receiptsEnabled"].isChecked(),
                "rakurakuUrl": self.fields["rakurakuUrl"].text().strip(),
                "receiptCategories": categories,
                "receiptDateSeparator": self.fields["receiptDateSeparator"].currentData(),
                "receiptCopyOrder": keys,
            }
        )

    def apply_notifications(self):
        quiet = self.fields["quietHours"].isChecked()
        self.save_preferences(
            {
                "notifyReminders": self.fields["notifyReminders"].isChecked(),
                "notifyDesktop": self.fields["notifyDesktop"].isChecked(),
                "allDayReminderAt": read_field(self.fields["allDayReminderAt"]),
                "quietStart": read_field(self.fields["quietStart"]) if quiet else "",
                "quietEnd": read_field(self.fields["quietEnd"]) if quiet else "",
            }
        )
        self.window.update_tray()

    def build_account(self, body):
        card, layout = panel("Local account")
        layout.addWidget(label("Signed in as " + self.window.data["account"]["username"], "section"))
        layout.addWidget(
            row(
                button("Change local password", self.window.change_local_password, "key"),
                button("Log out", self.window.logout, "sign-out-alt"),
                None,
            )
        )
        body.addWidget(card)
