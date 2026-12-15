"""Projects page: project tree, Map/Kanban/Details views, sections and filters."""

from __future__ import annotations
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)
from ...core import domain as D
from ...core import map_layout as ML
from ..views.kanban import project_color, TicketList
from ..views.project_map import ProjectMap, UnsortedList
from ..dialogs import SectionDialog
from ..link_dialogs import TicketPickerDialog
from ..project_filter import ProjectFilterButton
from ..status import add_status_icons, status_icon, status_label
from ..theme import CURRENT as C, icon
from ..widgets import ask_text, button, column, combo, FormDialog, label, panel, row, scroll


class ProjectsPage:
    def projects_context(self):
        l = self.context_layout
        l.addWidget(
            row(label("PROJECTS", "section"), None, button("", self.toggle_context, "angle-double-left"))
        )
        l.addWidget(button("All tickets", lambda: self.choose_project(None), "columns"))
        l.addWidget(button("Schedule", lambda: self.navigate("Calendar"), "calendar-alt"))
        l.addWidget(button("Time tracker", lambda: self.navigate("Time"), "clock"))
        l.addWidget(row(label("YOUR PROJECTS", "muted"), None, button("", self.new_project, "plus")))
        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setIndentation(12)
        tree.setObjectName("projectTree")
        tree.setRootIsDecorated(True)
        for p in self.data["project"]:
            if p["archived"]:
                continue
            item = QTreeWidgetItem([p["name"]])
            item.setIcon(0, icon("folder", project_color(p["id"]).name()))
            item.setData(0, Qt.UserRole, ("project", p["id"]))
            tree.addTopLevelItem(item)
            for kind, name, glyph in (
                ("project", "Overview", "th-large"),
                ("milestones", "Milestones", "flag"),
                ("code", "Code", "code"),
            ):
                child = QTreeWidgetItem([name])
                child.setIcon(0, icon(glyph))
                child.setData(0, Qt.UserRole, (kind, p["id"]))
                item.addChild(child)
            item.setExpanded(p["id"] == self.project_id)
        tree.itemClicked.connect(self.context_clicked)
        tree.setContextMenuPolicy(Qt.CustomContextMenu)
        tree.customContextMenuRequested.connect(lambda pos: self.project_menu(tree, pos))
        l.addWidget(tree, 1)

    def project_menu(self, tree, pos):
        """Right-click on a project: open, rename, archive or delete it."""
        item = tree.itemAt(pos)
        if item is None:
            return
        _kind, project_id = item.data(0, Qt.UserRole)
        project = next((p for p in self.data["project"] if p["id"] == project_id), None)
        if not project:
            return
        menu = QMenu(tree)
        menu.addAction(icon("th-large"), "Open", lambda: self.choose_project(project_id))
        menu.addAction(
            icon("pen"), "Rename…", lambda: QTimer.singleShot(0, lambda: self.rename_project(project))
        )
        menu.addSeparator()
        menu.addAction(
            icon("archive"),
            "Archive project",
            lambda: QTimer.singleShot(0, lambda: self.archive_project(project)),
        )
        menu.addAction(
            icon("trash-alt"),
            "Delete project…",
            lambda: QTimer.singleShot(0, lambda: self.delete_project(project_id)),
        )
        menu.exec(tree.viewport().mapToGlobal(pos))

    def rename_project(self, project):
        name = ask_text(self, "Rename project", "Project name", project["name"])
        if name and name.strip() != project["name"]:
            old = project["name"]
            if self.execute("project.save", {"id": project["id"], "name": name.strip()}):
                self.undo_action = lambda: self.execute("project.save", {"id": project["id"], "name": old})

    def archive_project(self, project):
        if self.execute("project.save", {"id": project["id"], "archived": 1}, refresh=False):
            if self.project_id == project["id"]:
                self.project_id = None
                self.project_view = "Kanban"
            self.undo_action = lambda: self.execute("project.save", {"id": project["id"], "archived": 0})
            self.toast.setText("Archived “" + project["name"] + "” · Ctrl+Z to undo")
            self.refresh_page()

    def choose_project(self, project_id):
        if not self.leave_editor():
            return
        self.project_id = project_id
        self.selected = None
        self.project_view = "Map" if project_id else "Kanban"
        self.refresh_page()

    def new_project(self):
        name = ask_text(self, "New project", "Project name")
        if name and self.execute(
            "project.save",
            {"name": name, "project_key": "".join(c for c in name.upper() if c.isalnum())[:6] or "PROJ"},
        ):
            self.refresh()

    def filtered_tickets(self):
        # All tickets leave out the projects unticked under Projects shown.
        hidden = self.hidden_projects()
        result = []
        for t in self.data["ticket"]:
            if t["archived"] or (self.project_id and t["project_id"] != self.project_id):
                continue
            if not self.project_id and t["project_id"] in hidden:
                continue
            if self.filter_status == "open" and t["status"] == "done":
                continue
            if self.filter_status not in ("all", "open") and t["status"] != self.filter_status:
                continue
            if self.filter_label and self.filter_label not in t["labels"]:
                continue
            if (
                self.search_text
                and self.search_text
                not in " ".join(
                    [
                        t["title"],
                        t["description"],
                        *t["labels"],
                        self.ticket_key(t),
                        self.project_name(t["project_id"]),
                    ]
                ).casefold()
            ):
                continue
            result.append(t)
        return result

    def show_projects(self):
        views = (["Map"] if self.project_id else []) + ["Kanban", "Details"]
        if self.project_view not in views:
            self.project_view = "Kanban"
        tabs = QTabBar()
        tabs.setExpanding(False)
        [tabs.addTab(v) for v in views]
        tabs.setCurrentIndex(views.index(self.project_view))
        tabs.currentChanged.connect(lambda index: self.change_project_view(views[index]))
        self.page_header.layout().addWidget(tabs)
        if not self.data["project"]:
            empty, l = panel("Start with a project")
            l.addWidget(label("Create a project or load the example workspace.", "muted"))
            l.addWidget(
                row(
                    button("Create project", self.new_project, "plus", True),
                    button("Load examples", lambda: self.execute("examples.load")),
                )
            )
            self.work_layout.addWidget(empty)
            self.work_layout.addStretch()
            return
        if self.project_view == "Map":
            self.map = ProjectMap(self, self.project_id)
            zoom = label("100%", "muted")
            zoom.setFixedWidth(38)
            if hasattr(self.map, "scaleChanged"):
                self.map.scaleChanged.connect(lambda n: zoom.setText(str(n) + "%"))
            count = len(self.map.unsorted)
            hidden = self.map.hidden_sections()
            tray_button = button(
                "Unsorted (" + str(count) + ")" + (" · " + str(len(hidden)) + " hidden" if hidden else ""),
                None,
                "inbox",
            )
            tray_button.setCheckable(True)
            tray_button.setChecked(getattr(self, "map_unsorted_open", False))
            tray_button.setAccessibleName("Unsorted tickets")
            tray_button.setStyleSheet(
                "color:" + C["danger"] + ";font-weight:700;" if count else "color:" + C["muted"] + ";"
            )
            self.work_layout.addWidget(
                row(
                    button("Section", lambda: self.map.add_section_in_view(), "plus"),
                    button("Rules", self.map_rules, "sliders-h"),
                    button("Ticket", lambda: self.quick_add("ticket"), "plus"),
                    button("Layout", self.map_layout_menu, "th-large"),
                    tray_button,
                    None,
                    button("−", lambda: self.map.zoom_by(1 / 1.15)),
                    zoom,
                    button("+", lambda: self.map.zoom_by(1.15)),
                    button("Fit", self.map.fit, "expand"),
                )
            )
            body, bl = column()
            body_layout = QHBoxLayout()
            body_layout.setContentsMargins(0, 0, 0, 0)
            body_layout.setSpacing(7)
            bl.addLayout(body_layout)
            body_layout.addWidget(self.map, 1)
            drawer, dl = panel("Unsorted · " + str(count))
            drawer.setFixedWidth(220)
            hint = label(
                "Drag a ticket onto the map. Hold over a target for 1.5 seconds, then release to confirm.",
                "muted",
            )
            hint.setWordWrap(True)
            dl.addWidget(hint)
            items = UnsortedList()
            items.setDragEnabled(True)
            items.setWordWrap(True)
            for t in self.map.unsorted:
                item = QListWidgetItem(t["title"])
                item.setData(Qt.UserRole, t["id"])
                item.setToolTip(t["title"])
                items.addItem(item)
            items.itemClicked.connect(lambda item: self.select_ticket(item.data(Qt.UserRole), rebuild=False))
            dl.addWidget(items, 1)
            if not count:
                dl.addWidget(label("Everything is organized.", "muted"))
            if hidden:
                dl.addWidget(label("HIDDEN SECTIONS", "section"))
                shelf = QListWidget()
                shelf.setObjectName("hiddenSections")
                shelf.setAccessibleName("Hidden sections")
                shelf.setWordWrap(True)
                for section, tickets in hidden:
                    item = QListWidgetItem(section["name"] + " · " + str(tickets))
                    item.setData(Qt.UserRole, section["id"])
                    item.setToolTip("Click to show " + section["name"] + " on the map again")
                    shelf.addItem(item)
                shelf.setMaximumHeight(min(160, 26 * len(hidden) + 8))
                shelf.itemClicked.connect(lambda item: self.map.show_section(item.data(Qt.UserRole)))
                dl.addWidget(shelf)
            body_layout.addWidget(drawer)
            drawer.setVisible(getattr(self, "map_unsorted_open", False))

            def toggle_tray(checked):
                self.map_unsorted_open = checked
                drawer.setVisible(checked)

            tray_button.toggled.connect(toggle_tray)
            self.work_layout.addWidget(body, 1)
            legend = label(
                "Drag a header to move a section · drag a card's round handle onto another card and hold 1.5 s "
                "to link · double-click canvas: new section · solid parent/child · dashed dependency · purple "
                "dots sequence · grey dots related",
                "muted",
            )
            legend.setWordWrap(True)
            self.work_layout.addWidget(legend)
            return
        project_filter = ProjectFilterButton(self)
        project_filter.setVisible(not self.project_id)
        status_filter = add_status_icons(
            combo(
                [("all", "All statuses"), ("open", "Open tickets")]
                + [(s, D.STATUS_NAMES[s]) for s in D.STATUSES],
                self.filter_status,
            )
        )
        status_filter.setMaximumWidth(170)
        labels = sorted({v for t in self.data["ticket"] for v in t["labels"]})
        label_filter = combo([("", "Label: All")] + [(v, v) for v in labels], self.filter_label)
        label_filter.setMaximumWidth(140)
        status_filter.currentIndexChanged.connect(
            lambda: self.change_filter("filter_status", status_filter.currentData())
        )
        label_filter.currentIndexChanged.connect(
            lambda: self.change_filter("filter_label", label_filter.currentData())
        )
        self.work_layout.addWidget(
            row(
                project_filter,
                status_filter,
                label_filter,
                None,
                button("From template…", lambda: self.new_from_template(self.project_id), "clone"),
                button("Ticket", lambda: self.quick_add("ticket"), "plus", True),
            )
        )
        tickets = self.filtered_tickets()
        project_keys = {p["id"]: p["project_key"] for p in self.data["project"]}
        keys = {project_keys.get(t["project_id"], "T") for t in tickets}
        if self.project_view == "Kanban":
            board = QWidget()
            lanes = QHBoxLayout(board)
            lanes.setContentsMargins(0, 0, 0, 0)
            lanes.setSpacing(5)
            now = int(time.time() * 1000)
            for status in D.STATUSES:
                col, cl = column(spacing=3)
                group = [t for t in tickets if t["status"] == status]
                older = []
                if status == "done":
                    # A day of finished tickets stays; older ones fold into a badge below.
                    older = [t for t in group if not D.recently_done(t, now)]
                    if not getattr(self, "kanban_older_open", False):
                        group = [t for t in group if D.recently_done(t, now)]
                header = row(
                    status_label(status),
                    label(D.STATUS_NAMES[status], "section"),
                    label(
                        str(len(group) + (0 if getattr(self, "kanban_older_open", False) else len(older))),
                        "count",
                    ),
                    None,
                )
                cl.addWidget(header)
                lst = TicketList(self, status)
                # Narrow enough that all five lanes fit beside the inspector; wide enough for the
                # longest visible project key, the Code badge and the priority dot.
                key_width = max([lst.fontMetrics().horizontalAdvance(k + " · FFFFFF") for k in keys] or [60])
                lst.setMinimumWidth(max(128, min(header.sizeHint().width(), 170), min(key_width + 40, 170)))
                for t in group:
                    item = QListWidgetItem(t["title"])
                    item.setData(Qt.UserRole, t["id"])
                    item.setData(Qt.UserRole + 1, t)
                    blockers = D.blockers_text(self.blockers_of(t), self.ticket_key)
                    item.setToolTip(t["title"] + ("\n\n" + blockers if blockers else ""))
                    lst.addItem(item)
                cl.addWidget(lst, 1)
                if older:
                    cl.addWidget(self.older_done_badge(len(older)))
                lanes.addWidget(col, 1)
            self.work_layout.addWidget(scroll(board), 1)
        else:
            fields = [
                "Ticket",
                "Title",
                "Status",
                "Priority",
                "Due",
                "Estimate",
                "Tracked",
                "Component",
                "Labels",
            ]
            table = QTableWidget(len(tickets), len(fields))
            table.setHorizontalHeaderLabels(fields)
            table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectRows)
            table.setAlternatingRowColors(True)
            table.verticalHeader().hide()
            table.verticalHeader().setDefaultSectionSize(25)
            for r, t in enumerate(tickets):
                values = [
                    self.ticket_key(t),
                    t["title"],
                    D.STATUS_NAMES[t["status"]] + (" · Blocked" if self.blocked(t) else ""),
                    t["priority"],
                    t["due_date"],
                    D.short_time(t["estimate_min"] * 60000),
                    D.short_time(self.tracked_ms(t["id"])),
                    t["component"],
                    ", ".join(t["labels"]),
                ]
                for c, value in enumerate(values[: len(fields)]):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.UserRole, t["id"])
                    if c == 2:
                        item.setIcon(status_icon(t["status"]))
                    table.setItem(r, c, item)
            table.resizeColumnsToContents()
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
            table.cellClicked.connect(lambda r, c: self.select_ticket(table.item(r, 0).data(Qt.UserRole)))
            self.work_layout.addWidget(table, 1)

    def older_done_badge(self, count):
        """The badge under the Complete lane that opens (or folds again) tickets finished more
        than a day ago."""
        shown = getattr(self, "kanban_older_open", False)
        text = "Hide older tickets" if shown else "%d older ticket%s" % (count, "" if count == 1 else "s")
        badge = button(
            text, lambda: QTimer.singleShot(0, self.toggle_older_done), "angle-up" if shown else "history"
        )
        badge.setObjectName("olderTickets")
        badge.setToolTip(
            "Fold away tickets finished more than a day ago"
            if shown
            else "Open the %d ticket%s finished more than a day ago" % (count, "" if count == 1 else "s")
        )
        return badge

    def toggle_older_done(self):
        self.kanban_older_open = not getattr(self, "kanban_older_open", False)
        self.refresh_page()

    def change_project_view(self, view):
        if self.leave_editor():
            self.project_view = view
            self.refresh_page()

    def new_section(self, parent_id=""):
        if not self.project_id:
            return
        if isinstance(parent_id, bool):
            parent_id = ""
        sections = ML.live_sections(self.data["section"], self.project_id)
        d = SectionDialog(self, sections=sections, parent_id=parent_id)
        if d.exec() == QDialog.Accepted:
            self.execute(
                "section.save", {"project_id": self.project_id, "sort_order": len(sections), **d.payload()}
            )

    def new_child_ticket(self, parent):
        if self.leave_editor():
            self.quick_add("ticket", project_id=parent["project_id"], parent_id=parent["id"], more=True)

    def edit_links(self, ticket, kind):
        """Tick a ticket's blockers (blocked_by), the tickets it blocks, or its related tickets.
        Related tickets may be in any project (D-107), listed after this project's own."""
        if not self.leave_editor():
            return
        tickets = [
            t
            for t in self.data["ticket"]
            if (kind == "related" or t["project_id"] == ticket["project_id"]) and not t["archived"]
        ]
        tickets.sort(key=lambda t: t["project_id"] != ticket["project_id"])
        ids = {t["id"] for t in tickets}
        relations = self.data.get("relation", [])
        current = [i for i in D.ticket_links(tickets, relations, ticket["id"], kind) if i in ids]
        choices = [
            (
                t["id"],
                self.ticket_key(t)
                + "  "
                + t["title"]
                + ("  ✓" if t["status"] == "done" else "")
                + (
                    "  · " + self.project_name(t["project_id"])
                    if t["project_id"] != ticket["project_id"]
                    else ""
                ),
            )
            for t in tickets
            if t["id"] != ticket["id"]
        ]
        dialog = TicketPickerDialog(
            self,
            self.ticket_key(ticket),
            kind,
            choices,
            current,
            D.link_conflicts(tickets, ticket["id"], kind),
        )
        if dialog.exec() != QDialog.Accepted:
            return
        chosen = dialog.chosen_ids()
        if set(chosen) == set(current):
            return
        payload = {"ticket_id": ticket["id"], "kind": kind}
        if self.execute("ticket.set_links", {**payload, "other_ids": chosen}):
            self.undo_action = lambda: self.execute("ticket.set_links", {**payload, "other_ids": current})

    def toggle_context(self):
        self.context_collapsed = not self.context_collapsed
        self.refresh_page()

    def change_filter(self, key, value):
        if not self.leave_editor():
            return
        setattr(self, key, value)
        self.refresh_page()

    def context_clicked(self, item, column):
        kind, project_id = item.data(0, Qt.UserRole)
        if kind == "project":
            self.choose_project(project_id)
        elif kind == "milestones":
            self.show_milestones(project_id)
        else:
            self.open_code(project_id=project_id)

    def show_milestones(self, project_id):
        d = FormDialog(self, self.project_name(project_id) + " · Milestones")
        d.resize(470, 360)
        tickets = [
            t
            for t in self.data["ticket"]
            if t["project_id"] == project_id and t["milestone"] and not t["archived"]
        ]
        names = sorted({t["milestone"] for t in tickets})
        if not names:
            d.layout.addWidget(label("Set a milestone on a ticket to group its progress here.", "muted"))
        for name in names:
            group = [t for t in tickets if t["milestone"] == name]
            done = sum(t["status"] == "done" for t in group)
            d.layout.addWidget(
                label(name + " · " + str(done) + "/" + str(len(group)) + " complete", "section")
            )
            bar = QProgressBar()
            bar.setRange(0, len(group))
            bar.setValue(done)
            d.layout.addWidget(bar)
            for ticket in group:
                d.layout.addWidget(label(D.STATUS_NAMES[ticket["status"]] + " · " + ticket["title"], "muted"))
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(d.reject)
        d.set_footer(close)
        d.exec()

    def edit_section(self, section):
        if not self.leave_editor():
            return
        d = SectionDialog(self, section, ML.live_sections(self.data["section"], section["project_id"]))
        if d.exec() == QDialog.Accepted:
            self.execute(
                "section.save", {"id": section["id"], "project_id": section["project_id"], **d.payload()}
            )

    def map_layout_menu(self):
        menu = QMenu(self)
        view = self.map
        menu.addAction("Collapse all", view.collapse_all)
        menu.addAction("Expand all", view.expand_all)
        menu.addAction("Collapse finished sections", view.collapse_finished)
        if view.hidden:
            menu.addAction("Show hidden sections (" + str(len(view.hidden)) + ")", view.show_all_sections)
        menu.addSeparator()
        menu.addAction("Tidy layout", lambda: view.tidy())
        sender = self.sender()
        menu.exec(
            sender.mapToGlobal(sender.rect().bottomLeft())
            if isinstance(sender, QWidget)
            else self.mapToGlobal(self.rect().center())
        )

    def map_rules(self):
        sections = ML.live_sections(self.data["section"], self.project_id)
        if not sections:
            self.new_section()
            return
        menu = QMenu(self)
        for section in sections:
            menu.addAction(
                section["name"]
                + " · "
                + (
                    section["rule_field"] + " = " + section["rule_value"]
                    if section["rule_field"]
                    else "manual"
                ),
                lambda checked=False, s=section: self.edit_section(s),
            )
        sender = self.sender()
        menu.exec(
            sender.mapToGlobal(sender.rect().bottomLeft())
            if isinstance(sender, QWidget)
            else self.mapToGlobal(self.rect().center())
        )
