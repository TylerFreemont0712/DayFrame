"""Tickets page: an overview of numbers, charts and the full ticket table, and a ticket page
with the description, comments, screenshots and every detail.

The ticket page reads like a forum thread: the description is the opening post, comments
follow with tracked time and status changes in between, and a composer at the bottom takes
text and pasted screenshots. Editing is explicit (Edit), protected by the unsaved-draft guard.
"""

from __future__ import annotations
import time
from datetime import datetime
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ...core import domain as D
from ...core import reminders as R
from ...core import ticket_stats as S
from ...core import workcodes as WC
from ..code_dialogs import confirm
from ..project_filter import ProjectFilterButton
from ..status import add_status_icons, status_icon
from ..theme import CURRENT as C, due_color, icon
from ..ticket_editor import TicketEditor
from ..views.charts import BarList, ColumnChart, stat_tile
from ..views.current import CurrentRow
from ..views.files import FileList
from ..views.kanban import project_color
from ..views.ticket_thread import MarkdownView, PasteEdit, Thumb, avatar, pending_thumb, prepare_image
from ..widgets import (
    ElidingLabel,
    background_window,
    button,
    column,
    combo,
    counted_list,
    error,
    label,
    panel,
    row,
    scroll,
)

TICKET_COLUMNS = (
    "Ticket",
    "Title",
    "Project",
    "Status",
    "Priority",
    "Assignee",
    "Labels",
    "Due",
    "Estimate",
    "Tracked",
    "Checklist",
    "Comments",
    "Code",
    "Created",
    "Completed",
)
PRIORITY_ORDER = {p: i for i, p in enumerate(D.PRIORITIES)}
SIDEBAR = 300


def when(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M") if ms else ""


def ago(ms):
    if not ms:
        return ""
    minutes = int((time.time() * 1000 - ms) // 60000)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return str(minutes) + " min ago"
    if minutes < 48 * 60:
        return str(minutes // 60) + " h ago"
    if minutes < 60 * 24 * 60:
        return str(minutes // 1440) + " days ago"
    return datetime.fromtimestamp(ms / 1000).strftime("%b %d, %Y")


def hours(ms):
    return D.short_time(ms)


def axis_hours(value):
    """Axis tick for a value already in hours."""
    return ("%g" % round(value, 1)) + "h" if value else "0"


class SortItem(QTableWidgetItem):
    """Table cell that sorts by a hidden key (numbers, dates) rather than its text."""

    def __init__(self, text, key):
        super().__init__(text)
        self.key = key

    def __lt__(self, other):
        if isinstance(other, SortItem):
            return self.key < other.key
        return super().__lt__(other)


class TicketsPage:
    # State and navigation -------------------------------------------------------------------

    def tickets_state(self):
        if not hasattr(self, "tickets_view"):
            self.tickets_view = "Overview"
            self.tickets_ticket = None
            self.tickets_quick = "open"
            self.tickets_project = None
            self.tickets_status = "any"
            self.tickets_priority = "any"
            self.tickets_search = ""
            # A chart mark's tickets, listed under the charts (double-click on a chart).
            self.tickets_drill = None
            self.tickets_drill_scroll = False
            self.tickets_sort = (-1, Qt.AscendingOrder)
            self.ticket_editing = False
            self.ticket_editor = None
            self.ticket_composer = None
            self.ticket_drafts = {}
            self.ticket_pending = {}
            self.post_editing = None

    def open_ticket_details(self, ticket_id):
        """Show one ticket's full page, from any view."""
        if not self.leave_editor():
            return
        self.tickets_state()
        self.tickets_ticket = ticket_id
        self.tickets_view = "Details"
        self.ticket_editing = False
        self.post_editing = None
        self.page = "Tickets"
        self.selected = None
        self.refresh_page()

    def tickets_context(self):
        self.tickets_state()
        l = self.context_layout
        l.addWidget(
            row(label("TICKETS", "section"), None, button("", self.toggle_context, "angle-double-left"))
        )
        for view, glyph in (
            ("Overview", "chart-bar"),
            ("Current", "tasks"),
            ("Details", "file-alt"),
            ("Trash", "trash-alt"),
        ):
            b = button(view, lambda checked=False, v=view: self.change_tickets_view(v), glyph)
            b.setCheckable(True)
            b.setChecked(self.tickets_view == view)
            l.addWidget(b)
        l.addWidget(label("VIEWS", "muted"))
        tickets = [t for t in self.data["ticket"] if not t["archived"]]
        hidden = self.hidden_projects()
        counted = self.shown_tickets(tickets) if not self.tickets_project else tickets
        by_id = {t["id"]: t for t in self.data["ticket"]}
        today = D.day_key(self.data["settings"]["timezone"])
        week_start = D.day_bounds(S.P.sunday(today).isoformat(), self.data["settings"]["timezone"])[0]
        views = counted_list(
            [
                (key, title, len(S.quick_filter(key, counted, by_id, today, week_start)))
                for key, title in S.QUICK_VIEWS
            ],
            self.tickets_quick,
            "Ticket views",
        )
        views.itemClicked.connect(lambda item: self.choose_tickets_view(item.data(Qt.UserRole)))
        l.addWidget(views)
        l.addWidget(label("PROJECTS", "muted"))
        entries = [(None, "All projects", None, icon("layer-group"))]
        for p in self.data["project"]:
            if p["archived"]:
                continue
            count = sum(t["project_id"] == p["id"] and t["status"] != "done" for t in tickets)
            # A hidden project keeps its row, so its tickets are one click away (Projects shown).
            mark = icon("eye-slash") if p["id"] in hidden else icon("folder", project_color(p["id"]).name())
            entries.append((p["id"], p["name"], count, mark))
        projects = counted_list(entries, self.tickets_project, "Filter by project", grow=True)
        for index in range(projects.count()):
            item = projects.item(index)
            if item.data(Qt.UserRole) in hidden:
                item.setToolTip("Hidden from All projects · click to show its tickets")
        projects.itemClicked.connect(lambda item: self.choose_tickets_project(item.data(Qt.UserRole)))
        l.addWidget(projects, 1)
        l.addWidget(ProjectFilterButton(self))

    def change_tickets_view(self, view):
        if self.tickets_view != view and self.leave_editor():
            self.tickets_view = view
            self.tickets_drill = None
            self.ticket_editing = False
            QTimer.singleShot(0, self.refresh_page)

    def choose_tickets_view(self, key):
        if self.leave_editor():
            self.tickets_quick = key
            self.tickets_drill = None
            if self.tickets_view == "Details":
                self.tickets_view = "Overview"
            QTimer.singleShot(0, self.refresh_page)

    def choose_tickets_project(self, project_id):
        if self.leave_editor():
            self.tickets_project = project_id
            self.tickets_drill = None
            if self.tickets_view == "Details":
                self.tickets_view = "Overview"
            QTimer.singleShot(0, self.refresh_page)

    def show_tickets(self):
        self.tickets_state()
        views = ["Overview", "Current", "Details", "Trash"]
        tabs = QTabBar()
        tabs.setExpanding(False)
        for view in views:
            tabs.addTab(view)
        tabs.setCurrentIndex(views.index(self.tickets_view))
        tabs.currentChanged.connect(lambda index: self.change_tickets_view(views[index]))
        self.page_header.layout().addWidget(
            button("From template…", lambda: self.new_from_template(self.tickets_project), "clone")
        )
        self.page_header.layout().addWidget(
            button("New ticket", lambda: self.quick_add("ticket"), "plus", True)
        )
        self.page_header.layout().addWidget(tabs)
        if not self.data["project"]:
            empty, l = panel("No tickets yet")
            l.addWidget(
                label("Create a project and its tickets, or load the demo workspace in Settings.", "muted")
            )
            self.work_layout.addWidget(empty)
            self.work_layout.addStretch()
            return
        if self.tickets_view == "Trash":
            self.work_layout.addWidget(self.trash_view(), 1)
        elif self.tickets_view == "Details":
            self.tickets_details()
        elif self.tickets_view == "Current":
            self.tickets_current()
        else:
            self.tickets_overview()

    # Current ----------------------------------------------------------------------------------

    def tickets_current(self):
        """The tickets being worked on, in review, waiting and up next, with their progress."""
        zone = self.data["settings"]["timezone"]
        today = D.day_key(zone)
        by_id = {t["id"]: t for t in self.data["ticket"]}
        timer = next((x for x in self.data["timer"] if x["id"] == "active"), None)
        running = timer["ticket_id"] if timer and timer["start_at"] else ""
        # Event tickets show only while someone works on them (D-110).
        tickets = [
            t
            for t in self.data["ticket"]
            if not t["archived"] and (not D.parked_event(t) or t["id"] == running)
        ]
        if self.tickets_project:
            tickets = [t for t in tickets if t["project_id"] == self.tickets_project]
        else:
            tickets = self.shown_tickets(tickets, keep=running)
        if self.tickets_search:
            needle = self.tickets_search.casefold()
            tickets = [t for t in tickets if needle in self.ticket_haystack(t)]
        groups = S.current_groups(tickets, by_id, today, running)
        page, pl = column(spacing=8)
        search = QLineEdit(self.tickets_search)
        search.setPlaceholderText("Filter by key, title, label or description")
        search.setAccessibleName("Filter current tickets")
        search.setClearButtonEnabled(True)
        search.setMaximumWidth(320)

        def apply(text):
            self.tickets_search = text
            QTimer.singleShot(250, lambda: self.tickets_search == text and self.refresh_page())

        search.textChanged.connect(apply)
        scope = self.tickets_scope()
        hidden = self.hidden_projects() if not self.tickets_project else set()
        tracked_today = sum(
            min(e["end_at"], int(time.time() * 1000)) - e["start_at"]
            for e in self.data["entry"]
            if D.day_key(zone, e["start_at"]) == today
            and (
                (by_id.get(e["ticket_id"]) or {}).get("project_id") == self.tickets_project
                if self.tickets_project
                else (by_id.get(e["ticket_id"]) or {}).get("project_id") not in hidden
            )
        )
        summary = (
            " · ".join("%d %s" % (len(groups[key]), name.lower()) for key, name, _ in S.CURRENT_GROUPS)
            + " · "
            + D.short_time(tracked_today)
            + " tracked today"
        )
        pl.addWidget(
            row(label(scope, "section"), label(summary, "muted"), None, ProjectFilterButton(self), search)
        )
        for key, name, hint in S.CURRENT_GROUPS:
            items = groups[key]
            pl.addWidget(
                row(label(name, "section"), label(str(len(items)), "count"), label(hint, "muted"), None)
            )
            if not items:
                pl.addWidget(label("Nothing here.", "muted"))
                continue
            for t in items[:40]:
                pl.addWidget(CurrentRow(self, t, today, running == t["id"]))
            if len(items) > 40:
                pl.addWidget(label("+ %d more in the Overview table" % (len(items) - 40), "muted"))
        pl.addStretch()
        self.work_layout.addWidget(background_window(scroll(page, fit_width=True)), 1)
        if self.tickets_search:
            search.setFocus()
            search.setCursorPosition(len(self.tickets_search))

    # Overview -------------------------------------------------------------------------------

    def visible_tickets(self, include_search=False):
        tickets = [t for t in self.data["ticket"] if not t["archived"]]
        by_id = {t["id"]: t for t in self.data["ticket"]}
        zone = self.data["settings"]["timezone"]
        today = D.day_key(zone)
        week_start = D.day_bounds(S.P.sunday(today).isoformat(), zone)[0]
        result = S.quick_filter(self.tickets_quick, tickets, by_id, today, week_start)
        if self.tickets_project:
            result = [t for t in result if t["project_id"] == self.tickets_project]
        else:
            result = self.shown_tickets(result)
        if self.tickets_drill:
            result = S.chart_tickets(self.tickets_drill["spec"], result, self.data["entry"], zone)
        if self.tickets_status != "any":
            result = [t for t in result if t["status"] == self.tickets_status]
        if self.tickets_priority != "any":
            result = [t for t in result if t["priority"] == self.tickets_priority]
        if include_search and self.tickets_search:
            needle = self.tickets_search.casefold()
            result = [t for t in result if needle in self.ticket_haystack(t)]
        return result

    def tickets_scope(self):
        """The heading for the projects shown: one project, or All projects and how many are hidden."""
        if self.tickets_project:
            return self.project_name(self.tickets_project)
        hidden = len(self.hidden_projects())
        return "All projects" + (" · %d hidden" % hidden if hidden else "")

    def ticket_haystack(self, t):
        return " ".join(
            [
                self.ticket_key(t),
                t["title"],
                t["description"],
                self.project_name(t["project_id"]),
                *t["labels"],
            ]
        ).casefold()

    def tickets_overview(self):
        zone = self.data["settings"]["timezone"]
        today = D.day_key(zone)
        now = int(time.time() * 1000)
        snapshot = dict(self.data)
        hidden = self.hidden_projects()
        if self.tickets_project or hidden:

            def inside(project_id):
                return (
                    project_id == self.tickets_project if self.tickets_project else project_id not in hidden
                )

            snapshot = {
                **self.data,
                "ticket": [t for t in self.data["ticket"] if inside(t["project_id"])],
                "entry": [
                    e
                    for e in self.data["entry"]
                    if inside((self.find_ticket(e["ticket_id"]) or {}).get("project_id"))
                ],
            }
        stats = S.overview(snapshot, today, zone, now)
        page, pl = column(spacing=10)
        pl.addWidget(
            row(
                label(self.tickets_scope(), "section"),
                label("week of " + stats["week_start"], "muted"),
                None,
                ProjectFilterButton(self),
            )
        )
        tiles = QGridLayout()
        tiles.setSpacing(8)

        def change(now_value, before, unit=str, up_is_good=True):
            if now_value == before:
                return "same as last week", None
            arrow = "▲ " if now_value > before else "▼ "
            return arrow + unit(abs(now_value - before)) + " vs last week", (now_value > before) == up_is_good

        done_delta, done_good = change(stats["completed_week"], stats["completed_last_week"])
        time_delta, time_good = change(stats["tracked_week"], stats["tracked_last_week"], hours)
        cycle = "—" if stats["cycle_days"] is None else ("%.1f days" % stats["cycle_days"])
        for index, (title, value, delta, good, hint) in enumerate(
            (
                (
                    "Open tickets",
                    str(stats["open"]),
                    "",
                    None,
                    str(stats["active"]) + " in progress or review",
                ),
                ("Completed this week", str(stats["completed_week"]), done_delta, done_good, ""),
                ("Created this week", str(stats["created_week"]), "", None, "new tickets since Sunday"),
                ("Overdue", str(stats["overdue"]), "", None, "open tickets past their due date"),
                ("Due in 7 days", str(stats["due_soon"]), "", None, "open tickets due soon"),
                ("Blocked", str(stats["blocked"]), "", None, "waiting on unfinished prerequisites"),
                ("Tracked this week", hours(stats["tracked_week"]), time_delta, time_good, ""),
                ("Cycle time", cycle, "", None, "median, created to completed, last 30 days"),
            )
        ):
            tile = stat_tile(title, value, delta, good, hint)
            if title == "Overdue" and stats["overdue"]:
                tile.findChildren(QWidget)[1].setStyleSheet("color:" + C["danger"] + ";")
            tiles.addWidget(tile, index // 4, index % 4)
        pl.addLayout(tiles)
        charts = QGridLayout()
        charts.setSpacing(8)

        def chart_panel(title, subtitle, widget):
            box, bl = panel()
            bl.addWidget(row(label(title, "section"), label(subtitle, "muted"), None))
            bl.addWidget(widget, 1)
            return box

        day_label = lambda d: d[5:].replace("-", "/")  # noqa: E731

        def listed(chart, pick):
            """Double-clicking a mark lists the tickets behind it: pick(slot, series) gives the
            filter spec and the caption that names it."""
            chart.activated.connect(lambda *index: self.open_chart_tickets(*pick(*index)))
            return chart

        days = stats["completed_days"]
        completed = listed(
            ColumnChart(
                [d for d, _ in days],
                [("Completed", [n for _, n in days])],
                slot_text=day_label,
            ),
            lambda slot, _series: (
                ("completed_day", days[slot][0]),
                "Completed on " + day_label(days[slot][0]),
            ),
        )
        charts.addWidget(chart_panel("Completed per day", "last 14 days", completed), 0, 0)
        days = stats["tracked_days"]
        tracked = listed(
            ColumnChart(
                [d for d, _ in days],
                # Plotted in hours so the axis gets round ticks (2h, 4h and so on).
                [("Tracked", [ms / 3_600_000 for _, ms in days])],
                value_text=lambda h: hours(h * 3_600_000),
                slot_text=day_label,
                axis_text=axis_hours,
            ),
            lambda slot, _series: (
                ("tracked_day", days[slot][0]),
                "Tracked on " + day_label(days[slot][0]),
            ),
        )
        charts.addWidget(chart_panel("Tracked time per day", "last 14 days", tracked), 0, 1)
        weeks = stats["weekly"]
        weekly = listed(
            ColumnChart(
                [w for w, _, _ in weeks],
                [
                    ("Created", [c for _, c, _ in weeks]),
                    ("Completed", [d for _, _, d in weeks]),
                ],
                slot_text=day_label,
            ),
            lambda slot, series: (
                ("created_week" if series == 0 else "completed_week", weeks[slot][0]),
                ("Created" if series == 0 else "Completed") + " in the week of " + day_label(weeks[slot][0]),
            ),
        )
        charts.addWidget(chart_panel("Created and completed", "per week, Sunday start", weekly), 0, 2)
        stages = stats["by_status"]
        by_stage = listed(
            BarList(stages),
            lambda row, _series=None: (("status", S.OPEN_STAGES[row]), "Stage: " + stages[row][0]),
        )
        charts.addWidget(chart_panel("Open by stage", "", by_stage), 1, 0)
        projects = stats["by_project"][:7]
        project_ids = stats["by_project_ids"]
        by_project = listed(
            BarList(projects),
            lambda row, _series=None: (
                ("open_project", project_ids[row]),
                "Open in " + projects[row][0],
            ),
        )
        charts.addWidget(chart_panel("Open by project", "", by_project), 1, 1)
        efforts = stats["effort"]
        effort_ids = stats["effort_ids"]
        effort = listed(
            BarList(
                [(name, (estimate, tracked)) for name, (estimate, tracked) in efforts],
                value_text=hours,
                series=("Estimate", "Tracked"),
            ),
            lambda row, _series=None: (
                ("project", effort_ids[row]),
                efforts[row][0] + ", all tickets",
            ),
        )
        charts.addWidget(chart_panel("Estimate and tracked", "by project", effort), 1, 2)
        for column_index in range(3):
            charts.setColumnStretch(column_index, 1)
        pl.addLayout(charts)
        table = self.ticket_table_panel()
        pl.addWidget(table)
        area = scroll(page)
        self.work_layout.addWidget(background_window(area), 1)
        if self.tickets_drill_scroll:
            # A chart's list opens at the table under the charts, filtered to what was clicked.
            self.tickets_drill_scroll = False
            QTimer.singleShot(0, lambda: area.ensureWidgetVisible(table))

    def open_chart_tickets(self, spec, caption):
        """List the tickets behind a chart mark in the table under the charts. The quick view,
        stage, priority and search reset so the list shows every ticket the mark counts."""
        self.tickets_drill = {"spec": spec, "caption": caption}
        self.tickets_quick = "all"
        self.tickets_status = "any"
        self.tickets_priority = "any"
        self.tickets_search = ""
        self.tickets_view = "Overview"
        self.tickets_drill_scroll = True
        # Deferred: the chart that was double-clicked is rebuilt by the refresh.
        QTimer.singleShot(0, self.refresh_page)

    def clear_chart_tickets(self):
        self.tickets_drill = None
        QTimer.singleShot(0, self.refresh_page)

    def ticket_table_panel(self):
        box, bl = panel()
        tickets = self.visible_tickets()
        quick = dict(S.QUICK_VIEWS)[self.tickets_quick]
        search = QLineEdit(self.tickets_search)
        search.setPlaceholderText("Search keys, titles, labels, descriptions…")
        search.setAccessibleName("Search tickets")
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(200)
        status = add_status_icons(
            combo([("any", "Any stage")] + [(s, D.STATUS_NAMES[s]) for s in D.STATUSES], self.tickets_status)
        )
        priority = combo(
            [("any", "Any priority")] + [(p, p.title()) for p in D.PRIORITIES], self.tickets_priority
        )
        count = label(str(len(tickets)), "count")
        drill = self.tickets_drill
        title = label("Tickets · " + (drill["caption"] if drill else quick), "section")
        head = [title, count, None]
        if drill:
            head.append(button("Show all", self.clear_chart_tickets, "times"))
        bl.addWidget(row(*head, search, status, priority))
        table = QTableWidget(len(tickets), len(TICKET_COLUMNS))
        table.setObjectName("ticketTable")
        table.setAccessibleName("Tickets")
        table.setHorizontalHeaderLabels(TICKET_COLUMNS)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(lambda pos: self.ticket_table_menu(table, pos))
        QShortcut(
            QKeySequence.Delete, table, lambda: self.delete_table_tickets(table), context=Qt.WidgetShortcut
        )
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(25)
        table.setMinimumHeight(420)
        today = D.day_key(self.data["settings"]["timezone"])
        comments = {}
        for post in self.data.get("post", []):
            if not post["archived"]:
                comments[post["ticket_id"]] = comments.get(post["ticket_id"], 0) + 1
        user = self.data["account"]["username"]
        for r, t in enumerate(tickets):
            done = sum(bool(s["done"]) for s in t["checklist"])
            tracked = self.tracked_ms(t["id"])
            overdue = t["due_date"] and t["due_date"] < today and t["status"] != "done"
            due = self.due_mark(t)
            cells = [
                (self.ticket_key(t), self.ticket_key(t)),
                (t["title"], t["title"].casefold()),
                (self.project_name(t["project_id"]), self.project_name(t["project_id"]).casefold()),
                (
                    D.STATUS_NAMES[t["status"]] + (" · blocked" if self.blocked(t) else ""),
                    D.STATUSES.index(t["status"]),
                ),
                (t["priority"].title(), PRIORITY_ORDER[t["priority"]]),
                ("You (" + user + ")", user),
                (", ".join(t["labels"]), ", ".join(t["labels"])),
                (
                    (
                        t["due_date"]
                        + (
                            " · overdue"
                            if overdue
                            else " · today"
                            if due == "today"
                            else " · next work day"
                            if due == "next"
                            else ""
                        )
                    )
                    if t["due_date"]
                    else "",
                    t["due_date"] or "9999",
                ),
                (hours(t["estimate_min"] * 60000), t["estimate_min"]),
                (hours(tracked) if tracked else "", tracked),
                (
                    "%d/%d" % (done, len(t["checklist"])) if t["checklist"] else "",
                    (done / len(t["checklist"])) if t["checklist"] else -1,
                ),
                (str(comments.get(t["id"], "")), comments.get(t["id"], 0)),
                (str(self.changeset_count(t["id"]) or ""), self.changeset_count(t["id"])),
                (when(t["created_at"])[:10], t["created_at"]),
                (when(t["completed_at"])[:10], t["completed_at"]),
            ]
            for c, (text, key) in enumerate(cells):
                item = SortItem(text, key)
                item.setData(Qt.UserRole, t["id"])
                if c == 1:
                    item.setToolTip(t["title"])
                if c == 3:
                    item.setIcon(status_icon(t["status"]))
                if c == 7 and due:
                    item.setForeground(QColor(due_color(due)))
                table.setItem(r, c, item)
        table.setSortingEnabled(True)
        column_index, order = self.tickets_sort
        if column_index >= 0:
            table.sortItems(column_index, order)
        table.horizontalHeader().sortIndicatorChanged.connect(
            lambda c, o: setattr(self, "tickets_sort", (c, o))
        )
        table.resizeColumnsToContents()
        header = table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        table.setColumnWidth(1, max(220, table.columnWidth(1)))
        table.cellDoubleClicked.connect(
            lambda r, c: self.open_ticket_details(table.item(r, 0).data(Qt.UserRole))
        )
        table.cellClicked.connect(
            lambda r, c: setattr(self, "tickets_ticket", table.item(r, 0).data(Qt.UserRole))
        )

        def apply_search(text):
            self.tickets_search = text
            needle = text.casefold().strip()
            shown = 0
            for r in range(table.rowCount()):
                ticket = self.find_ticket(table.item(r, 0).data(Qt.UserRole))
                hidden = bool(needle) and needle not in self.ticket_haystack(ticket)
                table.setRowHidden(r, hidden)
                shown += not hidden
            count.setText(str(shown))

        search.textChanged.connect(apply_search)
        apply_search(self.tickets_search)
        status.currentIndexChanged.connect(
            lambda: self.set_ticket_filter("tickets_status", status.currentData())
        )
        priority.currentIndexChanged.connect(
            lambda: self.set_ticket_filter("tickets_priority", priority.currentData())
        )
        bl.addWidget(table)
        bl.addWidget(
            label("Double-click a ticket to open its page. Click a column heading to sort.", "muted")
        )
        self.ticket_table = table
        return box

    def template_values(self, t):
        """Blanks a template can take from an existing ticket."""
        details = t.get("details") or {}
        people = details.get("with") or details.get("requester") or []
        return {
            "document": t["title"],
            "subject": details.get("subject") or t["title"],
            "client": details.get("client", "") or (people[0] if people else ""),
            "person": people[0] if people else details.get("client", ""),
            "title": t["title"],
        }

    def table_tickets(self, table):
        rows = sorted({index.row() for index in table.selectedIndexes()})
        return [t for t in (self.find_ticket(table.item(r, 0).data(Qt.UserRole)) for r in rows) if t]

    def ticket_table_menu(self, table, pos):
        picked = self.table_tickets(table)
        if not picked:
            return
        menu = QMenu(table)
        if len(picked) == 1:
            t = picked[0]
            menu.addAction(
                icon("external-link-alt"), "Open ticket page", lambda: self.open_ticket_details(t["id"])
            )
            menu.addAction(icon("columns"), "Show on the board", lambda: self.open_ticket(t["id"]))
            menu.addSeparator()
        menu.addAction(
            icon("trash-alt"),
            "Delete %d tickets…" % len(picked) if len(picked) > 1 else "Delete ticket…",
            lambda: QTimer.singleShot(0, lambda: self.delete_table_tickets(table, picked)),
        )
        menu.exec(table.viewport().mapToGlobal(pos))

    def delete_table_tickets(self, table, picked=None):
        """Delete the selected tickets together, after one confirmation; Ctrl+Z restores all."""
        picked = picked or self.table_tickets(table)
        if not picked:
            return
        if len(picked) == 1:
            self.delete_ticket(picked[0])
            return
        if not confirm(
            self,
            "Delete tickets",
            "Move %d tickets and their child tickets to the Trash?" % len(picked),
            warning="They disappear from every view and from your other devices after they sync. "
            "Restore them from the Trash, or press Ctrl+Z right away.",
            action="Delete",
        ):
            return
        done = []
        for t in picked:
            if t["deleted_at"] or any(t["id"] in r["tickets"] for r in done):
                continue
            try:
                done.append(self.store.command("trash.delete", {"kind": "ticket", "id": t["id"]}))
            except ValueError as exc:
                error(self, exc)
                break

        def undo():
            for result in reversed(done):
                self.store.command("trash.restore", {"kind": "ticket", "id": result["id"]})
            self.refresh()
            self.toast.setText("Restored %d tickets" % len(done))

        self.undo_action = undo
        self.toast.setText("Moved %d tickets to the Trash · Ctrl+Z to undo" % len(done))
        self.refresh()

    def set_ticket_filter(self, key, value):
        setattr(self, key, value)
        QTimer.singleShot(0, self.refresh_page)

    # Ticket page ----------------------------------------------------------------------------

    def tickets_details(self):
        tickets = sorted(
            [t for t in self.data["ticket"] if not t["archived"]],
            key=lambda t: (t["status"] == "done", self.ticket_key(t)),
        )
        ticket = self.find_ticket(self.tickets_ticket) if self.tickets_ticket else None
        if not ticket or ticket["archived"]:
            ticket = next(
                (t for t in self.visible_tickets() if t["status"] != "done"), tickets[0] if tickets else None
            )
        if not ticket:
            self.work_layout.addWidget(label("No tickets yet.", "muted"))
            self.work_layout.addStretch()
            return
        self.tickets_ticket = ticket["id"]
        order = [t["id"] for t in self.visible_tickets()] or [t["id"] for t in tickets]
        position = order.index(ticket["id"]) if ticket["id"] in order else -1
        picker = QComboBox()
        picker.setEditable(True)
        picker.setInsertPolicy(QComboBox.NoInsert)
        picker.setAccessibleName("Go to ticket")
        for t in tickets:
            picker.addItem(self.ticket_key(t) + "  " + t["title"], t["id"])
        picker.setCurrentIndex(max(0, picker.findData(ticket["id"])))
        picker.completer().setFilterMode(Qt.MatchContains)
        picker.completer().setCompletionMode(QCompleter.PopupCompletion)
        picker.setMinimumWidth(320)
        picker.activated.connect(lambda index: self.open_ticket_details(picker.itemData(index)))
        previous = button("", lambda: self.open_ticket_details(order[position - 1]), "chevron-left")
        following = button(
            "", lambda: self.open_ticket_details(order[(position + 1) % len(order)]), "chevron-right"
        )
        previous.setEnabled(position > 0)
        following.setEnabled(0 <= position < len(order) - 1)
        previous.setToolTip("Previous ticket in the current view")
        following.setToolTip("Next ticket in the current view")
        where = label(
            ("%d of %d in %s" % (position + 1, len(order), dict(S.QUICK_VIEWS)[self.tickets_quick]))
            if position >= 0
            else "",
            "muted",
        )
        self.work_layout.addWidget(row(picker, previous, following, where, None))
        body = QWidget()
        layout = QHBoxLayout(body)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(12)
        main = QVBoxLayout()
        main.setSpacing(10)
        side = QVBoxLayout()
        side.setSpacing(10)
        layout.addLayout(main, 1)
        side_widget = QWidget()
        side_widget.setFixedWidth(SIDEBAR)
        side_widget.setLayout(side)
        layout.addWidget(side_widget, 0, Qt.AlignTop)
        self.ticket_header(main, ticket)
        if self.ticket_editing:
            self.ticket_edit_form(main, ticket)
        else:
            self.ticket_opening_post(main, ticket)
            self.ticket_checklist(main, ticket)
        self.ticket_activity(main, ticket)
        self.ticket_composer_card(main, ticket)
        main.addStretch()
        self.ticket_sidebar(side, ticket)
        side.addStretch()
        self.work_layout.addWidget(scroll(body), 1)
        self.install_ticket_drafts(ticket)

    def ticket_header(self, main, t):
        card = QFrame()
        card.setObjectName("postCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.setSpacing(6)
        project = ElidingLabel(self.project_name(t["project_id"]), "badge")
        project.setMaximumWidth(180)
        actions = [
            button("Edit", self.start_ticket_edit, "pen", not self.ticket_editing),
            button(
                "Track",
                lambda: self.execute("timer.action", {"action": "start", "ticket_id": t["id"]}),
                "play",
            ),
            button("Schedule", lambda: self.schedule_ticket(t), "calendar-plus"),
            button("Code", lambda: self.open_code(t["id"]), "code"),
            button("Ask", lambda: QTimer.singleShot(0, lambda: self.ask_about_ticket(t["id"])), "robot"),
        ]
        actions[-1].setToolTip("Ask the Assistant about this ticket: its comments, files and time")
        actions[0].setEnabled(not self.ticket_editing)
        if t["status"] == "done":
            actions.append(button("Reopen", lambda: self.set_ticket_status(t, "ready"), "undo"))
        else:
            actions.append(button("Complete", lambda: self.set_ticket_status(t, "done"), "check"))
        more = button("", None, "ellipsis-h")
        more.setToolTip("More actions")
        menu = QMenu(self)
        menu.addAction(icon("columns"), "Show on the board", lambda: self.open_ticket(t["id"]))
        menu.addAction(
            icon("copy"), "Copy ticket key", lambda: QGuiApplication.clipboard().setText(self.ticket_key(t))
        )
        menu.addAction(icon("plus"), "Create child ticket", lambda: self.new_child_ticket(t))
        menu.addAction(
            icon("sitemap"),
            "Add follow-ups from a template…",
            lambda: QTimer.singleShot(
                0, lambda: self.new_from_template(parent_ticket=t, values=self.template_values(t))
            ),
        )
        menu.addAction(
            icon("bookmark"),
            "Save as template…",
            lambda: QTimer.singleShot(0, lambda: self.save_as_template(t)),
        )
        menu.addAction(
            icon("book"), "Save to notes", lambda: QTimer.singleShot(0, lambda: self.save_ticket_note(t))
        )
        menu.addAction(
            icon("search"),
            "Find in notes",
            lambda: QTimer.singleShot(0, lambda: self.find_ticket_in_notes(t)),
        )
        menu.addAction(
            icon("users"), "Meeting note…", lambda: QTimer.singleShot(0, lambda: self.meeting_note(t))
        )
        menu.addSeparator()
        menu.addAction(icon("archive"), "Archive ticket…", lambda: self.archive_from_page(t))
        menu.addAction(
            icon("trash-alt"), "Delete ticket…", lambda: QTimer.singleShot(0, lambda: self.delete_ticket(t))
        )
        more.setMenu(menu)
        cl.addWidget(row(label(self.ticket_key(t), "badge"), project, None, *actions, more))
        heading = label(t["title"], "ticketHeading")
        heading.setWordWrap(True)
        heading.setTextInteractionFlags(Qt.TextSelectableByMouse)
        heading.setAccessibleName("Ticket title")
        cl.addWidget(heading)
        status = button(D.STATUS_NAMES[t["status"]])
        status.setIcon(status_icon(t["status"]))
        status.setObjectName("statusButton")
        status.setToolTip("Change status")
        status_menu = QMenu(self)
        for value in D.STATUSES:
            action = status_menu.addAction(
                status_icon(value), D.STATUS_NAMES[value], lambda v=value: self.set_ticket_status(t, v)
            )
            action.setCheckable(True)
            action.setChecked(value == t["status"])
        status.setMenu(status_menu)
        chips = [status, label(t["priority"].title() + " priority", "count")]
        chips += [label(name, "badge") for name in t["labels"][:6]]
        note = self.blocked_note(t)
        if note:
            chips.append(label("Blocked by a prerequisite" if note == "Blocked" else note, "warning"))
        cl.addWidget(row(*chips, None))
        meta = ["Opened by " + self.data["account"]["username"]]
        if t["created_at"]:
            meta.append(when(t["created_at"]) + " (" + ago(t["created_at"]) + ")")
        if t["completed_at"]:
            meta.append("completed " + when(t["completed_at"]))
        cl.addWidget(label(" · ".join(meta), "muted"))
        main.addWidget(card)

    def ticket_opening_post(self, main, t):
        card, cl = self.post_frame(self.data["account"]["username"], "opened this ticket", t["created_at"])
        cl.addWidget(MarkdownView(t["description"], "No description yet. Use Edit to describe the work."))
        images = [
            a
            for a in self.data.get("attachment", [])
            if a["ticket_id"] == t["id"] and not a["post_id"] and not a["archived"]
        ]
        if images:
            cl.addWidget(self.thumb_grid(images))
        main.addWidget(card)

    def post_frame(self, author, action, moment, tools=()):
        card = QFrame()
        card.setObjectName("postCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 9, 12, 10)
        cl.setSpacing(6)
        stamp = label(ago(moment), "muted")
        stamp.setToolTip(when(moment))
        cl.addWidget(
            row(avatar(author), label(author, "section"), label(action, "muted"), stamp, None, *tools)
        )
        return card, cl

    def thumb_grid(self, images):
        holder = QWidget()
        grid = QGridLayout(holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        for index, image in enumerate(images):
            grid.addWidget(Thumb(self, image), index // 3, index % 3, Qt.AlignLeft)
        grid.setColumnStretch(3, 1)
        return holder

    def ticket_checklist(self, main, t):
        if not t["checklist"]:
            return
        box, bl = panel()
        done = sum(bool(s["done"]) for s in t["checklist"])
        bar = QProgressBar()
        bar.setRange(0, len(t["checklist"]))
        bar.setValue(done)
        bar.setFormat("%v of %m done")
        bar.setMaximumHeight(14)
        bl.addWidget(row(label("Checklist", "section"), bar, None))
        for index, step in enumerate(t["checklist"]):
            check = QCheckBox(step["text"])
            check.setChecked(bool(step["done"]))
            check.toggled.connect(lambda value, i=index: self.toggle_step(t, i, value))
            bl.addWidget(check)
        main.addWidget(box)

    def toggle_step(self, t, index, value):
        steps = [dict(s) for s in t["checklist"]]
        steps[index]["done"] = bool(value)
        QTimer.singleShot(0, lambda: self.execute("ticket.save", {"id": t["id"], "checklist": steps}))

    def ticket_activity(self, main, t):
        posts = [p for p in self.data.get("post", []) if p["ticket_id"] == t["id"] and not p["archived"]]
        images = {}
        for a in self.data.get("attachment", []):
            if a["ticket_id"] == t["id"] and a["post_id"] and not a["archived"]:
                images.setdefault(a["post_id"], []).append(a)
        zone = self.data["settings"]["timezone"]
        days = {}
        for e in self.data["entry"]:
            if e["ticket_id"] == t["id"]:
                key = D.day_key(zone, e["start_at"])
                total, count, first = days.get(key, (0, 0, e["start_at"]))
                days[key] = (total + e["end_at"] - e["start_at"], count + 1, min(first, e["start_at"]))
        items = [("post", p["created_at"], p) for p in posts]
        items += [("time", first, (key, total, count)) for key, (total, count, first) in days.items()]
        if t["completed_at"]:
            items.append(("done", t["completed_at"], None))
        items.sort(key=lambda item: item[1] or 0)
        sessions = sum(count for _, count, _ in days.values())
        main.addWidget(
            row(
                label("Activity", "section"),
                label(str(len(posts)) + " comments", "count"),
                label(str(sessions) + " time sessions", "count"),
                None,
            )
        )
        for kind, moment, value in items:
            if kind == "post":
                main.addWidget(self.post_card(t, value, images.get(value["id"], [])))
            elif kind == "time":
                key, total, count = value
                note = label(
                    "⏱  Tracked "
                    + hours(total)
                    + " on "
                    + key
                    + (" in %d sessions" % count if count > 1 else ""),
                    "muted",
                )
                note.setContentsMargins(14, 0, 0, 0)
                main.addWidget(note)
            else:
                note = label("✔  Marked complete · " + when(moment), "muted")
                note.setContentsMargins(14, 0, 0, 0)
                main.addWidget(note)
        if not posts:
            main.addWidget(label("No comments yet. Start the discussion below.", "muted"))

    def post_card(self, t, post, images):
        edit = button("", lambda: self.start_post_edit(post["id"]), "pen")
        edit.setObjectName("iconOnly")
        edit.setToolTip("Edit comment")
        edit.setAccessibleName("Edit comment")
        delete = button("", lambda: self.delete_post(post), "trash-alt")
        delete.setObjectName("iconOnly")
        delete.setToolTip("Delete comment")
        delete.setAccessibleName("Delete comment")
        action = "commented" + (" · edited " + ago(post["edited_at"]) if post["edited_at"] else "")
        card, cl = self.post_frame(post["author"] or "you", action, post["created_at"], (edit, delete))
        if self.post_editing == post["id"]:
            editor = QPlainTextEdit(post["body"])
            editor.setAccessibleName("Edit comment text")
            editor.setMinimumHeight(90)
            cl.addWidget(editor)
            save = button(
                "Save comment", lambda: self.save_post_edit(post, editor.toPlainText()), "save", True
            )
            cl.addWidget(row(None, button("Cancel", self.cancel_post_edit), save))
            self.post_editor = editor
        else:
            cl.addWidget(MarkdownView(post["body"]))
        if images:
            cl.addWidget(self.thumb_grid(images))
        return card

    def ticket_composer_card(self, main, t):
        card = QFrame()
        card.setObjectName("postCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 9, 12, 10)
        cl.setSpacing(6)
        cl.addWidget(row(avatar(self.data["account"]["username"]), label("Add a comment", "section"), None))
        composer = PasteEdit()
        composer.setObjectName("composer")
        composer.setAccessibleName("Comment")
        composer.setPlaceholderText(
            "Write a comment… Markdown works. Paste or drop a screenshot to attach it. Ctrl+Enter posts."
        )
        composer.setPlainText(self.ticket_drafts.get(t["id"], ""))
        composer.setMinimumHeight(80)
        composer.setMaximumHeight(150)
        composer.textChanged.connect(lambda: self.ticket_drafts.__setitem__(t["id"], composer.toPlainText()))
        composer.imagePasted.connect(lambda image, name: self.attach_image(t, image, name))
        cl.addWidget(composer)
        pending = self.ticket_pending.get(t["id"], [])
        if pending:
            strip = QWidget()
            sl = QHBoxLayout(strip)
            sl.setContentsMargins(0, 0, 0, 0)
            sl.setSpacing(8)
            for index, (attachment, pixmap) in enumerate(pending):
                sl.addWidget(
                    pending_thumb(
                        self, attachment, pixmap, lambda checked=False, i=index: self.drop_pending(t, i)
                    )
                )
            sl.addStretch()
            cl.addWidget(strip)
        post = button("Comment", lambda: self.post_comment(t), "paper-plane", True)
        cl.addWidget(
            row(
                button("Attach image…", lambda: self.pick_image(t), "image"),
                button("Paste screenshot", lambda: self.paste_image(t), "paste"),
                label(str(len(pending)) + " image(s) ready" if pending else "", "muted"),
                None,
                post,
            )
        )
        QShortcut(QKeySequence("Ctrl+Return"), composer, activated=lambda: self.post_comment(t))
        self.ticket_composer = composer
        main.addWidget(card)

    def ticket_code_rows(self, t):
        """("PJCD", "P100  Name (the project)") and the 業務CD a session on this ticket books
        when it has no codes of its own; nothing while the library is empty."""
        if not self.data.get("workcode"):
            return []
        found = WC.defaults(self.data, t["id"])
        library = WC.all_codes(self.data)
        rows = []
        for key, name in (("pj", "PJCD"), ("task", "業務CD")):
            code = library.get(found[key])
            rows.append(
                (
                    name,
                    WC.label(code)
                    + (
                        ""
                        if found[key + "_from"] == "ticket"
                        else "  (from " + WC.SOURCE_TEXT[found[key + "_from"]] + ")"
                    )
                    if code
                    else "Not set",
                )
            )
        return rows

    def ticket_sidebar(self, side, t):
        self.ticket_event_panel(side, t)
        box, bl = panel("Details")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        today = D.day_key(self.data["settings"]["timezone"])
        tracked = self.tracked_ms(t["id"])
        user = self.data["account"]["username"]
        rows = [
            ("Status", D.STATUS_NAMES[t["status"]]),
            ("Priority", t["priority"].title()),
            ("Project", self.project_name(t["project_id"])),
            ("Assignee", "You (" + user + ")"),
            ("Labels", ", ".join(t["labels"]) or "—"),
            ("Component", t["component"] or "—"),
            ("Milestone", t["milestone"] or "—"),
            (
                "Due",
                (t["due_date"] or "—")
                + (" · overdue" if t["due_date"] and t["due_date"] < today and t["status"] != "done" else ""),
            ),
            (
                "Reminders",
                ", ".join(R.describe(m, all_day=True) for m in sorted(t.get("reminders") or []))
                if t["due_date"]
                else "",
            ),
            ("Estimate", hours(t["estimate_min"] * 60000)),
            ("Tracked", hours(tracked)),
            *self.ticket_code_rows(t),
            ("Created", when(t["created_at"]) or "—"),
            ("Completed", when(t["completed_at"]) or "—"),
            ("Pinned", "Yes" if t["pinned"] else "No"),
        ]
        rows = [(name, value) for name, value in rows if name != "Reminders" or value]
        for index, (name, value) in enumerate(rows):
            grid.addWidget(label(name, "muted"), index, 0, Qt.AlignTop)
            shown = label(value)
            shown.setWordWrap(True)
            if name == "Assignee":
                shown.setToolTip("Assigning to other people arrives with Team workspaces.")
            grid.addWidget(shown, index, 1)
        grid.setColumnStretch(1, 1)
        bl.addLayout(grid)
        if t["estimate_min"]:
            bar = QProgressBar()
            bar.setRange(0, int(t["estimate_min"]))
            bar.setValue(min(int(t["estimate_min"]), int(tracked / 60000)))
            bar.setFormat("%d%% of estimate used" % round(100 * tracked / (t["estimate_min"] * 60000)))
            bar.setMaximumHeight(14)
            bl.addWidget(bar)
        side.addWidget(box)
        box, bl = panel("Relations")
        parent = self.find_ticket(t.get("parent_id")) if t.get("parent_id") else None
        children = [o for o in self.data["ticket"] if o.get("parent_id") == t["id"] and not o["archived"]]
        prerequisites = [self.find_ticket(x) for x in t["dependencies"] if self.find_ticket(x)]
        dependents = [o for o in self.data["ticket"] if t["id"] in o["dependencies"] and not o["archived"]]
        related = [
            self.find_ticket(x)
            for x in D.ticket_links(self.data["ticket"], self.data.get("relation", []), t["id"], "related")
            if self.find_ticket(x) and not self.find_ticket(x)["archived"]
        ]
        any_link = False
        for title, records in (
            ("Parent", [parent] if parent else []),
            ("Children", children),
            ("Depends on", prerequisites),
            ("Blocks", dependents),
            ("Related", related),
        ):
            if not records:
                continue
            any_link = True
            bl.addWidget(label(title, "muted"))
            for other in records:
                link = button(
                    ("✓ " if other["status"] == "done" else "")
                    + self.ticket_key(other)
                    + "  "
                    + other["title"],
                    lambda checked=False, i=other["id"]: self.open_ticket_details(i),
                )
                link.setObjectName("rowTitle")
                link.setToolTip(other["title"] + " · " + D.STATUS_NAMES[other["status"]])
                bl.addWidget(link)
        if not any_link:
            bl.addWidget(label("No parent, children, dependencies or related tickets.", "muted"))
        links = button("Edit links")
        menu = QMenu(links)
        for text, kind in (("Blockers…", "blocked_by"), ("Blocks…", "blocks"), ("Related…", "related")):
            # Deferred: saving rebuilds this page, and with it this button and menu.
            menu.addAction(
                text, lambda checked=False, k=kind: QTimer.singleShot(0, lambda: self.edit_links(t, k))
            )
        links.setMenu(menu)
        links.setToolTip("Choose this ticket's blockers, the tickets it blocks, or related tickets")
        bl.addWidget(links)
        side.addWidget(box)
        box, bl = panel("Schedule")
        blocks = sorted(
            (b for b in self.data["block"] if b["ticket_id"] == t["id"] and b["date"] >= today),
            key=lambda b: (b["date"], b["start_time"]),
        )
        for b in blocks[:5]:
            entry = button(
                b["date"] + "  " + b["start_time"] + "–" + b["end_time"],
                lambda checked=False, x=b: self.schedule_ticket(t, self.store.read("block", x["id"])),
                "calendar-alt",
            )
            entry.setObjectName("rowTitle")
            bl.addWidget(entry)
        if not blocks:
            bl.addWidget(label("No upcoming work scheduled.", "muted"))
        entries = [e for e in self.data["entry"] if e["ticket_id"] == t["id"]]
        bl.addWidget(label(str(len(entries)) + " time sessions · " + hours(tracked), "muted"))
        bl.addWidget(row(button("Schedule work", lambda: self.schedule_ticket(t), "calendar-plus"), None))
        side.addWidget(box)
        self.ticket_files_panel(side, t)
        self.ticket_references_panel(side, t)
        repo = self.code_repo(t["project_id"])
        if repo:
            box, bl = panel("Code")
            changesets = [
                c for c in self.data["changeset"] if c["ticket_id"] == t["id"] and not c["archived"]
            ]
            bl.addWidget(
                label(repo["name"] + (" · " + repo["github_repo"] if repo["github_repo"] else ""), "muted")
            )
            for c in changesets[:5]:
                bl.addWidget(label("▣ " + c["title"] + (" · " + c["branch"] if c["branch"] else ""), "muted"))
            if not changesets:
                bl.addWidget(label("No changesets yet.", "muted"))
            bl.addWidget(row(button("Open in Code", lambda: self.open_code(t["id"]), "code"), None))
            side.addWidget(box)

    def ticket_files_panel(self, side, t):
        box, bl = panel("Files")
        local = QCheckBox("Keep new files on this device only")
        local.setChecked(self.files_device_only)
        local.setToolTip(
            "Files added while this is ticked are never sent to the sync hub or other devices.\n"
            "Use it for work documents and receipts that must stay on this computer."
        )
        local.toggled.connect(self.toggle_files_device_only)
        files = FileList(self, "ticket", t["id"], local.isChecked)
        bl.addWidget(files)
        bl.addWidget(local)
        bl.addWidget(
            row(
                button(
                    "Add files…", lambda: self.pick_files("ticket", t["id"], local.isChecked()), "paperclip"
                ),
                None,
            )
        )
        side.addWidget(box)

    # Editing ----------------------------------------------------------------------------------

    def ticket_edit_form(self, main, t):
        box, bl = panel("Edit ticket")
        editor = TicketEditor(self, t, wide=True)
        bl.addWidget(editor)
        bl.addWidget(
            row(
                None,
                button("Cancel", self.cancel_ticket_edit),
                button("Save ticket", self.save_ticket_edit, "save", True),
            )
        )
        self.ticket_editor = editor
        main.addWidget(box)

    def install_ticket_drafts(self, t):
        """Unsaved edits and comment drafts are protected like the other editors."""

        def reader():
            changes = self.ticket_editor.payload() if self.ticket_editing and self.ticket_editor else {}
            text = self.ticket_composer.toPlainText().strip() if self.ticket_composer else ""
            post_text = getattr(self, "post_editor", None)
            return changes or text or self.ticket_pending.get(t["id"]) or (self.post_editing and post_text)

        def save():
            if self.ticket_editing and self.ticket_editor and self.ticket_editor.payload():
                return self.save_ticket_edit()
            if self.ticket_composer and (
                self.ticket_composer.toPlainText().strip() or self.ticket_pending.get(t["id"])
            ):
                return self.post_comment(t)
            return True

        self.draft_reader = reader
        self.draft_save = save

    def start_ticket_edit(self):
        self.ticket_editing = True
        self.release_drafts()
        QTimer.singleShot(0, self.refresh_page)

    def cancel_ticket_edit(self):
        self.ticket_editing = False
        self.ticket_editor = None
        self.release_drafts()
        QTimer.singleShot(0, self.refresh_page)

    def save_ticket_edit(self):
        t = self.ticket_editor.ticket
        try:
            changes = self.ticket_editor.payload()
            if changes:
                self.store.command("ticket.save", {"id": t["id"], **changes})
        except Exception as exc:
            error(self, exc)
            return False
        self.ticket_editing = False
        self.ticket_editor = None
        self.release_drafts()
        self.refresh()
        self.toast.setText("Saved locally")
        return True

    def release_drafts(self):
        self.draft_reader = None
        self.draft_save = None

    # Comments and screenshots -----------------------------------------------------------------

    def attach_image(self, t, image, name="screenshot.png"):
        try:
            prepared = prepare_image(image, name)
        except ValueError as exc:
            error(self, exc)
            return
        pixmap = QPixmap.fromImage(image)
        attachment = {"id": "", **prepared}
        self.ticket_pending.setdefault(t["id"], []).append((attachment, pixmap))
        self.release_drafts()
        QTimer.singleShot(0, self.refresh_page)

    def pick_image(self, t):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Attach images", "", "Images (*.png *.jpg *.jpeg *.bmp *.gif)"
        )
        for path in files:
            self.attach_image(t, QImage(path), path.replace("\\", "/").rsplit("/", 1)[-1])

    def paste_image(self, t):
        image = QGuiApplication.clipboard().image()
        if image.isNull():
            self.toast.setText("The clipboard has no image. Take a screenshot first, then paste.")
            return
        self.attach_image(t, image, "pasted-screenshot.png")

    def drop_pending(self, t, index):
        pending = self.ticket_pending.get(t["id"], [])
        if 0 <= index < len(pending):
            pending.pop(index)
        self.release_drafts()
        QTimer.singleShot(0, self.refresh_page)

    def post_comment(self, t):
        text = (self.ticket_composer.toPlainText() if self.ticket_composer else "").strip()
        pending = self.ticket_pending.get(t["id"], [])
        if not text and not pending:
            self.toast.setText("Write a comment or attach a screenshot first")
            return False
        body = text or (
            "Attached a screenshot." if len(pending) == 1 else "Attached %d screenshots." % len(pending)
        )
        now = int(time.time() * 1000)
        attachments = [{k: v for k, v in a.items() if k != "id"} | {"created_at": now} for a, _ in pending]
        payload = {
            "post": {
                "ticket_id": t["id"],
                "body": body,
                "author": self.data["account"]["username"],
                "created_at": now,
            },
            "attachments": attachments,
        }
        try:
            self.store.command("post.capture", payload)
        except Exception as exc:
            error(self, exc)
            return False
        self.ticket_drafts.pop(t["id"], None)
        self.ticket_pending.pop(t["id"], None)
        self.release_drafts()
        self.refresh()
        self.toast.setText("Comment posted")
        return True

    def start_post_edit(self, post_id):
        if self.leave_editor():
            self.post_editing = post_id
            QTimer.singleShot(0, self.refresh_page)

    def cancel_post_edit(self):
        self.post_editing = None
        self.release_drafts()
        QTimer.singleShot(0, self.refresh_page)

    def save_post_edit(self, post, text):
        if not text.strip():
            self.toast.setText("A comment needs some text")
            return
        self.post_editing = None
        self.release_drafts()
        self.execute("post.save", {"id": post["id"], "body": text, "edited_at": int(time.time() * 1000)})

    def delete_post(self, post):
        if confirm(
            self,
            "Delete comment",
            "Delete this comment and its screenshots? Ctrl+Z restores it.",
            action="Delete",
        ):
            self.release_drafts()
            if self.execute("post.save", {"id": post["id"], "archived": 1}):
                self.undo_action = lambda: self.execute("post.save", {"id": post["id"], "archived": 0})
                self.toast.setText("Comment deleted · Ctrl+Z to undo")

    def archive_from_page(self, t):
        if confirm(
            self,
            "Archive ticket",
            "Archive " + self.ticket_key(t) + "? It leaves the boards and lists; its history is kept.",
            action="Archive",
        ):
            self.release_drafts()
            if self.execute("ticket.save", {"id": t["id"], "archived": 1}):
                self.undo_action = lambda: self.execute("ticket.save", {"id": t["id"], "archived": 0})
                self.tickets_ticket = None
