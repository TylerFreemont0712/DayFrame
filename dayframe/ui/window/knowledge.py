"""Knowledge page: DayFrame's own notes (D-120 to D-127, docs/product/KNOWLEDGE.md).

Every ticket, meeting, working day, week, month, project and person has a note that DayFrame
keeps written (the Brain in core/knowledge.py); the owner's own text sits under it and saves
itself as they type. Notes and references are the owner's alone. The side pane finds notes by
date (Year › Month › Day), by project, by type, by folder or by tag; the search field searches
every note through the index in data/knowledge.py. Writes go through the Store's note
commands like any other record, so notes sync, are backed up and can be undone.
"""

from __future__ import annotations

from datetime import date, timedelta

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QLineEdit,
    QMenu,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ...core import domain as D
from ...core import knowledge as KN
from ...data import knowledge as KD
from ..code_dialogs import confirm
from ..labels import LabelsEditor
from ..theme import icon
from ..views.files import FileList
from ..views.note_editor import NoteEditor, NoteReader, NoteText, names_pattern, reading_markdown
from ..widgets import FormDialog, ask_text, button, column, combo, error, label, panel, row, scroll

VIEWS = (
    ("date", "By date"),
    ("project", "By project"),
    ("type", "By type"),
    ("folder", "Folders"),
    ("tag", "Tags"),
)
TYPE_ICONS = {
    "ticket": "ticket-alt",
    "meeting": "users",
    "daily": "calendar-day",
    "weekly": "calendar-week",
    "monthly": "calendar-alt",
    "project": "folder",
    "person": "user",
    "reference": "bookmark",
    "note": "file-alt",
}
# The order types are listed in By type.
TYPE_ORDER = ("note", "reference", "meeting", "person", "project", "ticket", "daily", "weekly", "monthly")
STATE_NAMES = {**D.STATUS_NAMES, "archived": "Archived", "deleted": "In the Trash", "removed": "Removed"}
SEARCH_RESULTS = 30
HISTORY = 40
PLACEHOLDER = "Write here. [[ links another note, #word tags this one, Ctrl+click follows a link."


def type_icon(kind):
    return icon(TYPE_ICONS.get(kind, "file-alt"))


class KnowledgePage:
    knowledge_open = ""
    knowledge_section = ""
    knowledge_query = ""
    knowledge_tag = ""
    knowledge_view = "date"
    # The owner's text is shown rendered (headings, tables, pictures) instead of in the editor.
    knowledge_reading = False
    _brain = None
    _brain_data = None
    _knowledge_index = None

    # The Brain and the index ---------------------------------------------------------------------

    def brain(self):
        """The Brain for the data the window shows, built again when that data changes."""
        if self._brain is None or self._brain_data is not self.data:
            self._brain = KD.brain(self.store, snapshot=self.data)
            self._brain_data = self.data
        return self._brain

    def knowledge_index(self):
        if self._knowledge_index is None:
            self._knowledge_index = KD.Index(self.store.root / KD.INDEX_FILE)
        return self._knowledge_index

    def close_knowledge(self):
        """Store any note text still being typed and close the index (logout, closing)."""
        self.flush_note_editors()
        if self._knowledge_index is not None:
            try:
                self._knowledge_index.close()
            except Exception:  # noqa: BLE001 - a cache file is never worth stopping a logout
                pass
        self._knowledge_index = None
        self._brain = None
        self._brain_data = None

    def knowledge_search(self, query, limit=SEARCH_RESULTS):
        return self.knowledge_reader().search(query, limit)

    def knowledge_reader(self, brain=None):
        return KD.Reader(brain or self.brain(), self.knowledge_index(), self.store.account["id"])

    def assistant_knowledge(self):
        """What the local AI may read of Knowledge (all of it, private notes included), when the
        owner allows it in Settings > Integrations > Knowledge; None otherwise."""
        if not self.data or not self.data["settings"].get("notesAssistant", True):
            return None
        return self.knowledge_reader()

    # Writing ---------------------------------------------------------------------------------------

    def knowledge_write(self, method, payload, refresh=False):
        """Run a note command without rebuilding the page (typing must not lose focus)."""
        try:
            result = self.store.command(method, payload)
        except Exception as exc:  # noqa: BLE001 - shown to the owner
            error(self, exc)
            return None
        self.data = self.store.snapshot()
        if refresh:
            self.refresh_page()
        self.toast.setText("Saved locally")
        return result or True

    def note_editors(self):
        return [e for e in self.findChildren(NoteEditor) if e.pending()]

    def flush_note_editors(self):
        for editor in self.note_editors():
            try:
                editor.flush()
            except RuntimeError:
                pass

    def save_note_text(self, note_id, text):
        return bool(self.knowledge_write("note.save", {"id": note_id, "body": text}))

    def set_note_field(self, note_id, field, value, done=""):
        stored = self.brain().stored.get(note_id)
        before = stored.get(field) if stored else None
        if not self.execute("note.save", {"id": note_id, field: value}):
            return
        if before is not None:
            self.undo_action = lambda: self.execute("note.save", {"id": note_id, field: before})
            self.toast.setText(done + " · Ctrl+Z to undo")
        else:
            self.toast.setText(done)

    # Side pane -------------------------------------------------------------------------------------

    def knowledge_context(self):
        l = self.context_layout
        l.addWidget(
            row(label("KNOWLEDGE", "section"), None, button("", self.toggle_context, "angle-double-left"))
        )
        new = button("New", None, "plus", True)
        menu = QMenu(new)
        menu.addAction(
            icon("inbox"), "Quick note to the Inbox", lambda: QTimer.singleShot(0, self.quick_note)
        )
        menu.addAction(type_icon("note"), "Note", lambda: QTimer.singleShot(0, lambda: self.new_note("note")))
        menu.addAction(
            type_icon("reference"),
            "Reference or how-to",
            lambda: QTimer.singleShot(0, lambda: self.new_note("reference")),
        )
        menu.addAction(
            type_icon("person"),
            "Person or client",
            lambda: QTimer.singleShot(0, lambda: self.new_note("person")),
        )
        templates = menu.addMenu(icon("clipboard"), "From a template")
        templates.aboutToShow.connect(lambda: self.template_menu(templates))
        menu.addSeparator()
        menu.addAction(
            icon("file-import"),
            "Import a Markdown folder…",
            lambda: QTimer.singleShot(0, self.import_markdown_folder),
        )
        new.setMenu(menu)
        today = button(
            "Today", lambda: self.open_note(D.note_id("daily", self.brain().today)), "calendar-day"
        )
        today.setToolTip("Today's note")
        l.addWidget(row(new, today, None))
        inbox = sum(1 for h in self.brain().headers.values() if h["inbox"])
        waiting = self.review_count()
        if inbox or waiting or self.knowledge_mode in ("inbox", "review"):
            for mode, glyph, name, count, tip in (
                ("inbox", "inbox", "Inbox", inbox, "Notes waiting to be filed"),
                ("review", "check-double", "Review", waiting, "Proposals from Claude and the local AI"),
            ):
                # One per line: side by side, the counts would be cut off in a narrow pane.
                entry = button(
                    "%s · %d" % (name, count), lambda _=False, m=mode: self.set_knowledge_mode(m), glyph
                )
                entry.setCheckable(True)
                entry.setChecked(self.knowledge_mode == mode)
                entry.setFlat(True)
                entry.setToolTip(tip)
                entry.setAccessibleName("%s, %d" % (name, count))
                l.addWidget(row(entry, None))
        search = QLineEdit(self.knowledge_query)
        search.setPlaceholderText("Search Knowledge")
        search.setAccessibleName("Search Knowledge")
        search.setClearButtonEnabled(True)
        timer = QTimer(search)
        timer.setSingleShot(True)
        timer.setInterval(350)
        timer.timeout.connect(lambda: self.search_knowledge(search.text()))
        search.textChanged.connect(lambda _: timer.start())
        search.returnPressed.connect(lambda: self.search_knowledge(search.text()))
        l.addWidget(search)
        self.knowledge_search_field = search
        views = combo(list(VIEWS), self.knowledge_view)
        views.setAccessibleName("Arrange notes")
        views.currentIndexChanged.connect(
            lambda _i: QTimer.singleShot(0, lambda: self.set_knowledge_view(views.currentData()))
        )
        l.addWidget(views)
        brain = self.brain()
        pinned = [h for h in brain.headers.values() if h["pinned"]]
        if pinned:
            l.addWidget(label("PINNED", "section"))
            for h in sorted(pinned, key=lambda h: h["title"].casefold())[:8]:
                pin = button(h["title"], lambda _=False, n=h["id"]: self.open_note(n), TYPE_ICONS[h["type"]])
                pin.setStyleSheet("text-align: left")
                pin.setToolTip(h["title"])
                l.addWidget(pin)
        tree = QTreeWidget()
        tree.setObjectName("projectTree")
        tree.setAccessibleName("Notes, " + dict(VIEWS)[self.knowledge_view].lower())
        tree.setHeaderHidden(True)
        tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        tree.setTextElideMode(Qt.ElideRight)
        tree.setIndentation(12)
        current = getattr(self, "knowledge_" + self.knowledge_view + "_tree")(tree, brain)
        if current is not None:
            tree.setCurrentItem(current)
            parent = current.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            QTimer.singleShot(0, lambda: tree.scrollToItem(current))
        tree.itemClicked.connect(lambda item, _column: self.knowledge_item_clicked(item))
        l.addWidget(tree, 1)
        stored = sum(1 for h in brain.headers.values() if h["has_text"])
        summary = label("%d notes · %d with your text" % (len(brain.headers), stored), "muted")
        summary.setWordWrap(True)
        l.addWidget(summary)

    def knowledge_item_clicked(self, item):
        value = item.data(0, Qt.UserRole)
        if not value:
            item.setExpanded(not item.isExpanded())
        elif value.startswith("#"):
            QTimer.singleShot(0, lambda: self.filter_knowledge_by_tag(value[1:]))
        else:
            QTimer.singleShot(0, lambda: self.open_note(value))

    def _note_item(self, h, text=None):
        item = QTreeWidgetItem([text or h["title"]])
        item.setIcon(0, type_icon(h["type"]))
        item.setData(0, Qt.UserRole, h["id"])
        tip = KN.TYPE_NAMES.get(h["type"], "Note") + " · " + h["title"]
        if h["state"]:
            tip += " · " + STATE_NAMES.get(h["state"], h["state"])
        if h["private"]:
            tip += " · private"
        item.setToolTip(0, tip)
        if h["state"] in ("done", "archived", "deleted", "removed"):
            item.setForeground(0, self.palette().placeholderText())
        return item

    def _group_item(self, text, glyph="folder", value=""):
        item = QTreeWidgetItem([text])
        item.setIcon(0, icon(glyph))
        item.setData(0, Qt.UserRole, value)
        return item

    def knowledge_date_tree(self, tree, brain):
        """Year › Month › Day: a month opens its note and lists its weeks and days; a day opens
        its note and lists the notes dated that day. Projects follow, each listing the notes and
        references filed under it whatever their date, then the other undated notes."""
        open_id = self.current_note_id()
        current = None
        project_ids = {h["project_id"] for h in brain.headers.values() if h["type"] == "project"}

        def filed(h):
            return h["type"] in KN.FREE_TYPES and h["project_id"] in project_ids

        dated = {}
        for h in brain.headers.values():
            if h["type"] in ("daily", "weekly", "monthly") or not h["date"] or filed(h):
                continue
            dated.setdefault(h["date"][:10], []).append(h)
        months = sorted(
            {h["date"][:7] for h in brain.headers.values() if h["type"] == "monthly"}, reverse=True
        )
        years = {}
        for month in months:
            year = month[:4]
            if year not in years:
                years[year] = self._group_item(year, "folder")
                tree.addTopLevelItem(years[year])
            month_id = D.note_id("monthly", month)
            month_item = self._note_item(brain.headers[month_id], KN.month_name(month).split()[0])
            years[year].addChild(month_item)
            if month_id == open_id:
                current = month_item
            weeks = sorted(
                (
                    h
                    for h in brain.headers.values()
                    if h["type"] == "weekly"
                    and any(
                        D.note_id("daily", d) in brain.headers and d[:7] == month
                        for d in self._week_days(h["date"])
                    )
                ),
                key=lambda h: h["date"],
                reverse=True,
            )
            days = sorted(
                (h for h in brain.headers.values() if h["type"] == "daily" and h["date"][:7] == month),
                key=lambda h: h["date"],
                reverse=True,
            )
            for h in weeks:
                first = date.fromisoformat(h["date"])
                item = self._note_item(h, "Week of %s %d" % (first.strftime("%b"), first.day))
                month_item.addChild(item)
                if h["id"] == open_id:
                    current = item
            for h in days:
                day = date.fromisoformat(h["date"])
                item = self._note_item(h, "%s %d" % (day.strftime("%a"), day.day))
                month_item.addChild(item)
                if h["id"] == open_id:
                    current = item
                for other in sorted(dated.get(h["date"], []), key=lambda x: x["title"].casefold()):
                    child = self._note_item(other)
                    item.addChild(child)
                    if other["id"] == open_id:
                        current = child
        undated = [
            h
            for h in brain.headers.values()
            if h["type"] not in ("daily", "weekly", "monthly")
            and (filed(h) or not h["date"] or D.note_id("daily", h["date"][:10]) not in brain.headers)
        ]
        # Each project with the notes filed under it, then the other undated notes.
        projects = sorted(
            (h for h in brain.headers.values() if h["type"] == "project"),
            key=lambda h: (h["state"] != "", h["title"].casefold()),
        )
        project_items = {}
        if projects:
            group = self._group_item("Projects", "layer-group")
            tree.addTopLevelItem(group)
            for h in projects:
                item = self._note_item(h)
                group.addChild(item)
                project_items[h["project_id"]] = item
                if h["id"] == open_id:
                    current = item
        rest = [h for h in undated if h["type"] != "project"]
        # Notes and references first (the newest on top), then ticket and meeting notes.
        rest.sort(key=lambda x: (x["date"], x["title"].casefold()), reverse=True)
        rest.sort(key=lambda x: x["type"] not in KN.FREE_TYPES)
        other = None
        for h in rest:
            parent = project_items.get(h["project_id"]) if h["project_id"] else None
            if parent is None:
                if other is None:
                    other = self._group_item("Other notes", "folder-open")
                    tree.addTopLevelItem(other)
                parent = other
            item = self._note_item(h)
            parent.addChild(item)
            if h["id"] == open_id:
                current = item
        if tree.topLevelItemCount():
            tree.topLevelItem(0).setExpanded(True)
            if tree.topLevelItem(0).childCount():
                tree.topLevelItem(0).child(0).setExpanded(True)
        return current

    def _week_days(self, sunday):
        first = date.fromisoformat(sunday)
        return [(first + timedelta(days=i)).isoformat() for i in range(7)]

    def knowledge_project_tree(self, tree, brain):
        """Each project opens its note and lists its tickets' notes (open first) and the notes
        filed under it; notes with no project come last."""
        open_id = self.current_note_id()
        current = None
        by_project = {}
        for h in brain.headers.values():
            if h["type"] in ("ticket", "meeting", "note", "reference") and h["project_id"]:
                by_project.setdefault(h["project_id"], []).append(h)
        projects = [h for h in brain.headers.values() if h["type"] == "project"]
        projects.sort(key=lambda h: (h["state"] != "", h["title"].casefold()))
        for p in projects:
            item = self._note_item(p)
            tree.addTopLevelItem(item)
            if p["id"] == open_id:
                current = item
            notes = by_project.get(p["project_id"], [])
            order = {s: i for i, s in enumerate(D.STATUSES)}
            notes.sort(
                key=lambda h: (
                    h["type"] in ("ticket", "meeting"),
                    h["state"] in ("done", "archived", "deleted", "removed"),
                    order.get(h["state"], 9),
                    -h["updated"],
                )
            )
            finished = None
            for h in notes:
                child = self._note_item(h)
                if h["state"] in ("done", "archived", "deleted", "removed"):
                    if finished is None:
                        finished = self._group_item("Finished and archived", "archive")
                        item.addChild(finished)
                    finished.addChild(child)
                else:
                    item.addChild(child)
                if h["id"] == open_id:
                    current = child
        loose = [
            h for h in brain.headers.values() if h["type"] in ("note", "reference") and not h["project_id"]
        ]
        if loose:
            group = self._group_item("No project", "folder-open")
            tree.addTopLevelItem(group)
            for h in sorted(loose, key=lambda x: x["title"].casefold()):
                child = self._note_item(h)
                group.addChild(child)
                if h["id"] == open_id:
                    current = child
        return current

    def knowledge_type_tree(self, tree, brain):
        open_id = self.current_note_id()
        current = None
        for kind in TYPE_ORDER:
            notes = brain.notes(kind)
            if not notes:
                continue
            group = self._group_item("%s  %d" % (KN.TYPE_NAMES[kind], len(notes)), TYPE_ICONS[kind])
            tree.addTopLevelItem(group)
            if kind in ("note", "reference", "person", "project"):
                notes = sorted(notes, key=lambda h: h["title"].casefold())
            for h in notes:
                child = self._note_item(h)
                group.addChild(child)
                if h["id"] == open_id:
                    current = child
        return current

    def knowledge_folder_tree(self, tree, brain):
        """Notes and references by their folder; the other notes live in the date and project
        views."""
        open_id = self.current_note_id()
        current = None
        folders = {}
        notes = [h for h in brain.headers.values() if h["type"] in KN.FREE_TYPES]
        for h in sorted(notes, key=lambda x: (x["folder"].casefold(), x["title"].casefold())):
            parent = tree.invisibleRootItem()
            parts = [p for p in h["folder"].split("/") if p]
            for i in range(len(parts)):
                path = "/".join(parts[: i + 1])
                if path not in folders:
                    folders[path] = self._group_item(parts[i], "folder")
                    parent.addChild(folders[path])
                parent = folders[path]
            child = self._note_item(h)
            parent.addChild(child)
            if h["id"] == open_id:
                current = child
        if not notes:
            tree.addTopLevelItem(self._group_item("No notes or references yet", "info-circle"))
        tree.expandToDepth(0)
        return current

    def knowledge_tag_tree(self, tree, brain):
        """Tags, nested ones (#client/acme) under their parent, each listing its notes."""
        open_id = self.current_note_id()
        current = None
        items = {}
        for tag, count in sorted(brain.tags(), key=lambda x: x[0].casefold()):
            parts = tag.split("/")
            parent = tree.invisibleRootItem()
            for i in range(len(parts)):
                path = "/".join(parts[: i + 1])
                key = path.casefold()
                if key not in items:
                    items[key] = self._group_item("#" + parts[i], "tag", "#" + path)
                    parent.addChild(items[key])
                parent = items[key]
            parent.setText(0, "#%s  %d" % (parts[-1], count))
            if tag.casefold() == self.knowledge_tag.casefold():
                current = parent
        if not items:
            tree.addTopLevelItem(self._group_item("No tags yet: write #word in a note", "info-circle"))
        if current is None and open_id:
            current = None
        return current

    def set_knowledge_mode(self, mode):
        """Show the Inbox or the Review queue; choosing the one shown goes back to the note."""
        self.flush_note_editors()
        self.knowledge_mode = "" if mode == self.knowledge_mode else mode
        if self.knowledge_mode == "review":
            self.collect_reviews(force=True)
        if self.page != "Knowledge":
            self.navigate("Knowledge")
        else:
            self.refresh_page()

    def set_knowledge_view(self, view):
        if view and view != self.knowledge_view:
            self.knowledge_view = view
            self.refresh_page()

    # Page ------------------------------------------------------------------------------------------

    def current_note_id(self):
        return self.knowledge_open or D.note_id("daily", self.brain().today)

    def show_knowledge(self):
        brain = self.brain()
        header = self.page_header.layout()
        history = getattr(self, "knowledge_history", [])
        if history:
            back = button("", self.knowledge_back, "arrow-left")
            back.setToolTip("Back to " + (brain.headers.get(history[-1], {}).get("title") or "the last note"))
            back.setAccessibleName("Back")
            header.insertWidget(0, back)
        if self.knowledge_mode == "graph":
            self.show_graph()
        elif self.knowledge_mode == "review":
            self.show_review()
        elif self.knowledge_mode == "inbox":
            self.show_inbox()
        elif self.knowledge_query.strip():
            self.knowledge_results()
        elif self.knowledge_tag:
            self.knowledge_tagged()
        else:
            note_id = self.current_note_id()
            if note_id not in brain.headers:
                note_id = D.note_id("daily", brain.today)
                self.knowledge_open = ""
            self.note_view(note_id)

    def note_card(self, h, detail="", snippet="", section=""):
        card = QFrame()
        card.setObjectName("panel")
        card.setCursor(Qt.PointingHandCursor)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(2)
        head = label(h["title"], "section")
        head.setWordWrap(True)
        layout.addWidget(head)
        where = [KN.TYPE_NAMES.get(h["type"], "Note")]
        if h["date"]:
            where.append(h["date"])
        if detail:
            where.append(detail)
        meta = label("  ·  ".join(where), "muted")
        meta.setWordWrap(True)
        layout.addWidget(meta)
        if snippet:
            text = label(snippet)
            text.setWordWrap(True)
            layout.addWidget(text)
        card.setAccessibleName(h["title"])
        card.mousePressEvent = lambda event: QTimer.singleShot(0, lambda: self.open_note(h["id"], section))
        return card

    def knowledge_results(self):
        query = self.knowledge_query.strip()
        try:
            found = self.knowledge_search(query)
        except Exception as exc:  # noqa: BLE001 - an index problem is shown, not raised
            error(self, exc)
            found = []
        brain = self.brain()
        content, body = column(spacing=8)
        body.addWidget(
            row(
                label('%d results for "%s"' % (len(found), query), "muted"),
                None,
                button("Clear", lambda: self.search_knowledge(""), "times"),
            )
        )
        for hit in found:
            h = brain.headers.get(hit["id"])
            if h is None:
                continue
            heading = hit["heading"].split(" > ")
            section = heading[-1] if len(heading) > 1 else ""
            body.addWidget(self.note_card(h, " › ".join(heading[1:]), hit["snippet"], section))
        if not found:
            body.addWidget(label("Nothing matches. Try fewer or shorter words.", "muted"))
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def knowledge_tagged(self):
        brain = self.brain()
        found = brain.notes(tag=self.knowledge_tag)
        content, body = column(spacing=8)
        body.addWidget(
            row(
                label("%d notes tagged #%s" % (len(found), self.knowledge_tag), "muted"),
                None,
                button("All notes", lambda: self.filter_knowledge_by_tag(""), "times"),
            )
        )
        for h in found[:300]:
            others = [t for t in h["tags"] if t.casefold() != self.knowledge_tag.casefold()]
            body.addWidget(self.note_card(h, " ".join("#" + t for t in others[:6])))
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def note_view(self, note_id):
        brain = self.brain()
        note = brain.render(note_id)
        h = note["header"]
        header = self.page_header.layout()
        prefix, _, subject = note_id.partition(":")
        if prefix == "ticket" and subject in brain.tickets and not brain.tickets[subject]["deleted_at"]:
            ticket = brain.tickets[subject]
            if ticket["status"] == "done":
                header.addWidget(button("Draft summary", lambda: self.draft_summary(ticket), "robot"))
            header.addWidget(button("Open ticket", lambda: self.open_ticket_details(subject), "ticket-alt"))
        elif prefix == "project" and subject in brain.projects and not brain.projects[subject]["deleted_at"]:
            header.addWidget(button("Open project", lambda: self.open_project_page(subject), "layer-group"))
        elif prefix == "day":
            header.addWidget(button("Open the day", lambda: self.open_day(subject), "calendar-alt"))
        pin = button("Unpin" if h["pinned"] else "Pin", None, "thumbtack")
        pin.setToolTip("Keep this note at the top of the side pane")
        pin.clicked.connect(
            lambda: self.set_note_field(
                note_id, "pinned", 0 if h["pinned"] else 1, "Unpinned" if h["pinned"] else "Pinned"
            )
        )
        header.addWidget(pin)
        read = button(
            "Edit" if self.knowledge_reading else "Read",
            self.toggle_note_reading,
            "pen" if self.knowledge_reading else "book-open",
        )
        read.setToolTip(
            "Show your notes as formatted text"
            if not self.knowledge_reading
            else "Go back to editing your notes"
        )
        header.addWidget(read)
        graph = button("Graph", lambda: self.open_graph(note_id), "project-diagram")
        graph.setToolTip("The notes linked with this one")
        header.addWidget(graph)
        more = button("", None, "ellipsis-h")
        more.setToolTip("More actions")
        more.setAccessibleName("More actions for this note")
        more.setMenu(self.note_menu(note_id, h))
        header.addWidget(more)
        content, body = column(spacing=8)
        content.setObjectName("noteSheet")
        title = label(note["title"], "heading")
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body.addWidget(title)
        meta = [KN.TYPE_NAMES.get(h["type"], "Note")]
        if h["state"]:
            meta.append(STATE_NAMES.get(h["state"], h["state"]))
        if h["project_id"] and h["type"] != "project":
            meta.append(self.project_name(h["project_id"]))
        if h["folder"]:
            meta.append(h["folder"])
        if h["private"]:
            meta.append("Private: Claude never sees it")
        info = label("  ·  ".join(meta), "muted")
        info.setWordWrap(True)
        body.addWidget(info)
        if h["inbox"]:
            body.addWidget(label("IN THE INBOX", "section"))
            body.addWidget(self.filing_row(note_id))
        if h["tags"]:
            tags = []
            for tag in h["tags"][:12]:
                chip = button("#" + tag, lambda _=False, t=tag: self.filter_knowledge_by_tag(t))
                chip.setFlat(True)
                tags.append(chip)
            body.addWidget(row(*tags, None))
        if note["generated"]:
            body.addWidget(NoteText(note["generated"], self.knowledge_url))
        if note["generated"] or h["type"] not in KN.FREE_TYPES:
            body.addWidget(label("YOUR NOTES", "section"))
        if self.knowledge_reading:
            body.addWidget(self.note_reader_for(note["body"]))
        else:
            editor = self.note_editor_for(note_id, note["body"])
            body.addWidget(editor)
        if not self.knowledge_reading and note["template"] and not note["body"].strip():
            body.addWidget(
                row(
                    button(
                        "Start from the %s template" % ("meeting" if h["type"] == "meeting" else "contact"),
                        lambda: editor.setPlainText(self.note_template_text(h["type"], note["template"])),
                        "clipboard",
                    ),
                    None,
                )
            )
        files = [
            f
            for f in self.data.get("file", [])
            if f["owner_kind"] == "note" and f["owner_id"] == note_id and not f["archived"]
        ]
        add_files = button("Add files…", lambda: self.pick_files("note", note_id, False), "paperclip")
        add_files.setToolTip("Attach files to this note; paste a picture into the text to keep it here too")
        if files:
            body.addWidget(label("FILES", "section"))
            listing = FileList(self, "note", note_id)
            listing.setMaximumHeight(min(220, 46 * len(files) + 8))
            body.addWidget(listing)
        body.addWidget(row(add_files, None))
        links = brain.backlinks(note_id)
        if links:
            body.addWidget(label("LINKED FROM", "section"))
            for source in links[:20]:
                other = brain.headers[source]
                body.addWidget(
                    row(
                        button(
                            other["title"],
                            lambda _=False, s=source: self.open_note(s),
                            TYPE_ICONS[other["type"]],
                        ),
                        None,
                    )
                )
        body.addStretch()
        area = scroll(content, fit_width=True)
        self.work_layout.addWidget(area, 1)
        if self.knowledge_section:
            section = self.knowledge_section
            self.knowledge_section = ""
            QTimer.singleShot(0, lambda: self.scroll_to_section(area, content, section))

    def scroll_to_section(self, area, content, section):
        for view in content.findChildren(NoteText):
            if view.find(section):
                rect = view.cursorRect()
                area.ensureVisible(0, view.mapTo(content, rect.topLeft()).y(), 0, 80)
                return
        for editor in content.findChildren(NoteEditor):
            if editor.find(section):
                rect = editor.cursorRect()
                area.ensureVisible(0, editor.mapTo(content, rect.topLeft()).y(), 0, 80)
                return

    def note_editor_for(self, note_id, text, grow=True, names=None):
        """The owner's own text of a note, saved as they type. names are the people and
        projects its links pick out (every one in the Brain unless given)."""
        if names is None:
            names = [h["title"] for h in self.brain().headers.values() if h["type"] in ("person", "project")]
        editor = NoteEditor(
            text,
            paste_image=lambda image: self.paste_note_image(note_id, image),
            save=lambda value: self.save_note_text(note_id, value),
            open_link=self.knowledge_link,
            titles=lambda: [h["title"] for h in self.brain().headers.values()],
            names=names_pattern(names),
            grow=grow,
        )
        editor.setPlaceholderText(PLACEHOLDER)
        editor.setMinimumHeight(120)
        return editor

    def note_reader_for(self, text):
        """The owner's text rendered for reading; a double click goes back to editing."""
        if not text.strip():
            empty = label("Nothing written yet. Choose Edit to write here.", "muted")
            empty.setWordWrap(True)
            return empty
        brain = self.brain()
        reader = NoteReader(
            reading_markdown(text, brain.resolve),
            self.knowledge_url,
            picture=self.note_picture_path,
        )
        reader.mouseDoubleClickEvent = lambda _event: QTimer.singleShot(0, self.toggle_note_reading)
        return reader

    def note_picture_path(self, file_id):
        try:
            return self.store.file_copy(file_id)
        except Exception:  # noqa: BLE001 - a missing picture shows as an empty space
            return None

    def toggle_note_reading(self):
        self.flush_note_editors()
        self.knowledge_reading = not self.knowledge_reading
        QTimer.singleShot(0, self.refresh_page)

    def note_menu(self, note_id, h):
        menu = QMenu(self)
        free = h["type"] in KN.FREE_TYPES or h["type"] == "person"
        if free:
            menu.addAction(
                icon("pen"), "Rename…", lambda: QTimer.singleShot(0, lambda: self.rename_note(note_id))
            )
        if h["type"] in KN.FREE_TYPES:
            menu.addAction(
                icon("folder"),
                "Move to folder…",
                lambda: QTimer.singleShot(0, lambda: self.move_note(note_id)),
            )
            menu.addAction(
                icon("layer-group"),
                "File under a project…",
                lambda: QTimer.singleShot(0, lambda: self.file_note(note_id)),
            )
        menu.addAction(
            icon("tags"), "Tags…", lambda: QTimer.singleShot(0, lambda: self.edit_note_tags(note_id))
        )
        menu.addAction(
            icon("history"), "History…", lambda: QTimer.singleShot(0, lambda: self.note_history(note_id))
        )
        if h["type"] == "person":
            menu.addAction(
                icon("user-tag"),
                "Other names…",
                lambda: QTimer.singleShot(0, lambda: self.edit_aliases(note_id)),
            )
            menu.addAction(
                icon("compress-alt"),
                "Merge into…",
                lambda: QTimer.singleShot(0, lambda: self.merge_person(note_id)),
            )
        if h["inbox"]:
            menu.addAction(icon("check"), "Filed (out of the Inbox)", lambda: self.mark_filed(note_id))
        elif h["type"] in KN.FREE_TYPES:
            menu.addAction(
                icon("inbox"),
                "Back to the Inbox",
                lambda: self.set_note_field(note_id, "inbox", 1, "In the Inbox"),
            )
        stored = self.brain().stored.get(note_id) or {}
        menu.addAction(
            icon("lock-open" if stored.get("private") else "lock"),
            "Share with Claude again" if stored.get("private") else "Make private",
            lambda: self.set_note_field(
                note_id,
                "private",
                0 if stored.get("private") else 1,
                "Claude can read this note again"
                if stored.get("private")
                else "Private: Claude never sees it",
            ),
        )
        menu.addSeparator()
        menu.addAction(
            icon("copy"),
            "Copy link",
            lambda: QGuiApplication.clipboard().setText("[[" + h["title"] + "]]"),
        )
        menu.addAction(
            icon("copy"),
            "Copy as Markdown",
            lambda: QGuiApplication.clipboard().setText(self.brain().text(note_id) or ""),
        )
        if h["type"] in KN.FREE_TYPES:
            menu.addAction(
                icon("ticket-alt"),
                "Make a ticket",
                lambda: QTimer.singleShot(0, lambda: self.ticket_from_note(note_id)),
            )
        if free and h["stored"]:
            menu.addSeparator()
            menu.addAction(
                icon("trash-alt"),
                "Delete note…",
                lambda: QTimer.singleShot(0, lambda: self.delete_note(note_id)),
            )
        return menu

    # Links -----------------------------------------------------------------------------------------

    def knowledge_url(self, url):
        """A link in a note DayFrame wrote: note:<id> opens a note, web links open outside."""
        from urllib.parse import unquote

        scheme = url.scheme()
        if scheme == "note":
            self.open_note(unquote(url.toString()[5:]))
        elif scheme in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)
        elif scheme == "file" and "/" not in url.path():
            self.open_file(url.path())

    def knowledge_link(self, kind, target):
        """A link followed in the owner's text."""
        if kind == "url":
            QDesktopServices.openUrl(QUrl(target))
            return
        if kind == "file":
            self.open_file(target)
            return
        note_id = self.brain().resolve(target)
        if kind == "key" and note_id and note_id.startswith("ticket:"):
            self.open_ticket_details(note_id.partition(":")[2])
        elif note_id:
            self.open_note(note_id)
        elif kind == "note":
            self.new_note("note", target)
        else:
            self.toast.setText("No note for " + target + " yet")

    # Navigation ------------------------------------------------------------------------------------

    def open_note(self, reference, section=""):
        """Open a note by id, title, ticket key, date or name on the Knowledge page."""
        brain = self.brain()
        note_id = brain.resolve(reference) or self.vault_note(reference)
        if note_id is None:
            self.toast.setText("There is no note called " + str(reference))
            return
        if self.page == "Knowledge":
            self.flush_note_editors()
            current = self.current_note_id()
            if current != note_id and not self.knowledge_query and not self.knowledge_tag:
                history = getattr(self, "knowledge_history", [])
                self.knowledge_history = (history + [current])[-HISTORY:]
        self.knowledge_open = note_id
        self.knowledge_section = section
        self.knowledge_query = ""
        self.knowledge_tag = ""
        self.knowledge_mode = ""
        if self.page != "Knowledge":
            self.navigate("Knowledge")
        else:
            self.refresh_page()

    def vault_note(self, path):
        """The imported note a path in the old Obsidian vault became (references made before
        Knowledge point at vault paths), by its source path or else its file name."""
        brain = self.brain()
        path = str(path or "").replace("\\", "/")
        for note_id, n in brain.stored.items():
            if (n.get("details") or {}).get("source_path") == path and note_id in brain.headers:
                return note_id
        stem = path.rsplit("/", 1)[-1]
        return brain.resolve(stem[:-3] if stem.lower().endswith(".md") else stem) if stem != path else None

    def knowledge_back(self):
        history = getattr(self, "knowledge_history", [])
        if not history:
            return
        self.flush_note_editors()
        self.knowledge_open = history.pop()
        self.knowledge_query = ""
        self.knowledge_tag = ""
        self.refresh_page()

    def search_knowledge(self, text):
        if text == self.knowledge_query:
            return
        self.flush_note_editors()
        self.knowledge_query = text
        self.knowledge_mode = ""
        focus = getattr(self, "knowledge_search_field", None)
        try:
            had_focus = focus is not None and focus.hasFocus()
        except RuntimeError:
            had_focus = False
        if self.page != "Knowledge":
            self.navigate("Knowledge")
        else:
            self.refresh_page()
        field = getattr(self, "knowledge_search_field", None)
        if had_focus and field is not None:
            field.setFocus()
            field.end(False)

    def filter_knowledge_by_tag(self, tag):
        """List the notes with a tag; the tag already listed (or "") shows the open note again."""
        self.flush_note_editors()
        listed = self.page == "Knowledge" and self.knowledge_tag and not self.knowledge_query.strip()
        self.knowledge_tag = "" if listed and tag.casefold() == self.knowledge_tag.casefold() else tag
        self.knowledge_query = ""
        self.knowledge_mode = ""
        if self.knowledge_tag:
            self.knowledge_view = "tag"
        if self.page != "Knowledge":
            self.navigate("Knowledge")
        else:
            self.refresh_page()

    def find_in_knowledge(self, ticket):
        self.knowledge_query = self.brain().key(ticket)
        self.knowledge_tag = ""
        self.navigate("Knowledge")

    def open_ticket_note(self, ticket):
        self.open_note(D.note_id("ticket", ticket["id"]))

    def open_project_page(self, project_id):
        self.project_id = project_id
        self.navigate("Projects")

    def open_day(self, day):
        self.calendar_day = day
        self.navigate("Calendar")

    # Notes the owner makes -------------------------------------------------------------------------

    def new_note(self, kind="note", title=None, text="", open_it=True, fields=None):
        """A note, a reference or a person; returns its id."""
        if title is None:
            prompt = {"person": "Name", "reference": "Title of the reference"}.get(kind, "Title")
            title = ask_text(self, "New " + KN.TYPE_NAMES[kind].lower(), prompt)
            if not title:
                return None
        title = " ".join(title.split())[:200]
        payload = {"title": title, "note_type": kind, "body": text, **(fields or {})}
        if kind == "person":
            key = KN.person_key(title)
            existing = self.brain().resolve(title)
            if existing and existing.startswith("person:"):
                self.open_note(existing)
                return existing
            payload["id"] = D.note_id("person", key)
        elif self.knowledge_view == "folder" and self.knowledge_open:
            open_header = self.brain().headers.get(self.knowledge_open)
            if open_header and open_header["folder"]:
                payload.setdefault("folder", open_header["folder"])
        created = self.knowledge_write("note.save", payload)
        if not created:
            return None
        note_id = created["id"]
        self.undo_action = lambda: self.execute("trash.delete", {"kind": "note", "id": note_id})
        self.toast.setText("New " + KN.TYPE_NAMES[kind].lower() + " · Ctrl+Z moves it to the Trash")
        if open_it:
            self.open_note(note_id)
        return note_id

    def rename_note(self, note_id):
        h = self.brain().headers.get(note_id)
        if not h:
            return
        title = ask_text(self, "Rename", "Title", h["title"])
        if title and title != h["title"]:
            self.set_note_field(note_id, "title", " ".join(title.split())[:200], "Renamed")

    def move_note(self, note_id):
        h = self.brain().headers.get(note_id)
        if not h:
            return
        folders = sorted({x["folder"] for x in self.brain().headers.values() if x["folder"]})
        hint = "Folders such as Work/How-tos, or leave empty."
        if folders:
            hint += " In use: " + ", ".join(folders[:8])
        folder = ask_text(self, "Move to folder", hint, h["folder"])
        if folder is None:
            return
        folder = "/".join(p.strip() for p in folder.replace("\\", "/").split("/") if p.strip())
        if folder != h["folder"]:
            self.set_note_field(note_id, "folder", folder, "Moved to " + (folder or "no folder"))

    def file_note(self, note_id):
        h = self.brain().headers.get(note_id)
        if not h:
            return
        d = FormDialog(self, "File under a project")
        projects = [("", "No project")] + [
            (p["id"], p["name"]) for p in self.data["project"] if not p["archived"] and not p["deleted_at"]
        ]
        box = combo(projects, h["project_id"])
        d.layout.addWidget(label("The note is listed with the project's tickets and on its page."))
        d.layout.addWidget(box)
        d.finish_form()
        if d.exec() == FormDialog.Accepted and box.currentData() != h["project_id"]:
            self.set_note_field(note_id, "project_id", box.currentData() or "", "Filed")

    def edit_note_tags(self, note_id):
        stored = self.brain().stored.get(note_id) or {}
        d = FormDialog(self, "Tags")
        d.resize(420, 200)
        suggestions = [t for t, _n in self.brain().tags()]
        editor = LabelsEditor(", ".join(stored.get("tags") or []), suggestions)
        d.layout.addWidget(editor)
        hint = label(
            "#words in the text count as tags too. Notes tagged #private stay away from Claude.", "muted"
        )
        hint.setWordWrap(True)
        d.layout.addWidget(hint)
        d.finish_form()
        if d.exec() != FormDialog.Accepted:
            return
        editor.commit_pending()
        tags = KN.clean_tags(editor.labels())
        if tags != list(stored.get("tags") or []):
            self.set_note_field(note_id, "tags", tags, "Tags saved")

    def delete_note(self, note_id):
        h = self.brain().headers.get(note_id)
        if not h or not confirm(
            self, "Delete note", "Move the note “" + h["title"] + "” to the Trash?", action="Move to Trash"
        ):
            return
        if self.execute("trash.delete", {"kind": "note", "id": note_id}, refresh=False):
            self.knowledge_open = ""
            self.undo_action = lambda: self.execute("trash.restore", {"kind": "note", "id": note_id})
            self.refresh_page()
            self.toast.setText("Note moved to the Trash · Ctrl+Z puts it back")

    def ticket_from_note(self, note_id):
        """A new ticket that links back to the note."""
        h = self.brain().headers.get(note_id)
        if not h:
            return
        project = (
            h["project_id"]
            or self.project_id
            or next(
                (p["id"] for p in self.data["project"] if not p["archived"] and not p["deleted_at"]), None
            )
        )
        if project is None:
            self.toast.setText("Create a project first")
            return
        created = self.execute(
            "ticket.save",
            {
                "project_id": project,
                "title": h["title"][:200],
                "description": "From the note [[%s]]" % h["title"],
            },
            refresh=False,
        )
        if created:
            self.undo_action = lambda: self.execute("trash.delete", {"kind": "ticket", "id": created["id"]})
            self.toast.setText("Ticket created from the note · Ctrl+Z moves it to the Trash")
            self.open_ticket_details(created["id"])

    # Import (D-120) --------------------------------------------------------------------------------

    def import_markdown_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Import a folder of Markdown notes")
        if not folder:
            return
        snapshot = self.data
        self.toast.setText("Reading the notes…")
        self.run_async(
            lambda: KD.import_plan(folder, snapshot), lambda result: self.confirm_import(folder, *result)
        )

    def confirm_import(self, folder, notes, skipped):
        if not notes:
            self.toast.setText(
                "No Markdown notes to import" + (" (%d skipped)" % len(skipped) if skipped else "")
            )
            return
        appended = sum(1 for n in notes if n.get("append"))
        text = "Import %d notes from %s?" % (len(notes), folder)
        if appended:
            text += " %d of them belong to tickets and are added to those tickets' notes." % appended
        details = "\n".join(path + " (" + reason + ")" for path, reason in skipped[:200])
        if not confirm(
            self,
            "Import notes",
            text,
            details=("Skipped:\n" + details) if details else "",
            warning="The folder is only read; nothing in it is changed or deleted.",
            action="Import",
        ):
            return
        before = self.store.note_texts()
        result = self.execute("note.import", {"notes": notes}, refresh=False)
        if not result:
            return
        restore, seen = [], set()
        for item, note_id in zip(notes, result):
            if note_id in seen:
                continue
            seen.add(note_id)
            restore.append({"id": note_id, "body": before.get(note_id) if item.get("append") else None})
        self.undo_action = lambda: self.execute("note.unimport", {"notes": restore})
        self.knowledge_view = "folder"
        self.knowledge_open = ""
        self.refresh_page()
        self.toast.setText("Imported %d notes · Ctrl+Z takes the import back" % len(notes))

    # Tickets ---------------------------------------------------------------------------------------

    def ticket_notes_panel(self, main, t):
        """The ticket's note on its page: the owner's own text, saved as they type. It reads
        the one record rather than building the whole Brain."""
        note_id = D.note_id("ticket", t["id"])
        stored = self.ticket_note_record(t)
        box, bl = panel()
        actions = [label("Notes", "section"), None]
        if t["status"] == "done":
            summary = button("Draft summary", lambda: self.draft_summary(t), "robot")
            summary.setToolTip("Ask the local AI to summarize the ticket for its note; you apply it")
            actions.append(summary)
        actions.append(button("Open in Knowledge", lambda: self.open_note(note_id), "brain"))
        bl.addWidget(row(*actions))
        if stored.get("summary", "").strip():
            summary = label(stored["summary"].strip())
            summary.setWordWrap(True)
            bl.addWidget(summary)
        projects = [p["name"] for p in self.data["project"] if not p["archived"]]
        editor = self.note_editor_for(note_id, stored.get("body", ""), names=projects)
        editor.setMinimumHeight(90)
        bl.addWidget(editor)
        meeting = any(
            e.get("ticket_id") == t["id"] and e["event_type"] == "meeting" and not e["deleted_at"]
            for e in self.data["event"]
        )
        if meeting and not stored.get("body", "").strip():
            bl.addWidget(
                row(
                    button(
                        "Start from the meeting template",
                        lambda: editor.setPlainText(KN.MEETING_TEMPLATE),
                        "clipboard",
                    ),
                    None,
                )
            )
        main.addWidget(box)

    def draft_summary(self, t):
        """Ask the local AI for a finished ticket's summary; it comes back as a proposal to
        apply (D-125)."""
        if not self.data["settings"].get("notesAssistant", True):
            self.toast.setText("Let the local AI read Knowledge in Settings > Integrations > Knowledge first")
            return
        self.ask_about_ticket(t["id"])
        QTimer.singleShot(
            0,
            lambda: self.send_assistant(
                "Write a short summary of this ticket for its note in Knowledge: what was asked, what "
                "was done, decisions and anything to remember next time, in a few sentences or bullets. "
                "Read its note first (read_note with the ticket key), then propose it with write_note, "
                "append_to the ticket key and summary=true."
            ),
        )

    def ticket_note_record(self, t):
        """The stored note of a ticket ({} when it has none yet)."""
        stored = self.store.read("note", D.note_id("ticket", t["id"]))
        return stored if stored and not stored["archived"] and not stored["deleted_at"] else {}

    def ticket_note_line(self, t):
        """The first line of the owner's note on a ticket, for the inspector."""
        stored = self.ticket_note_record(t)
        return KN.first_line(stored.get("summary") or stored.get("body") or "") if stored else ""
