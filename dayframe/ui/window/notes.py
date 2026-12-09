"""Notes page: the owner's Obsidian vault inside DayFrame (D-104).

The side pane lists the vault's folders and notes and searches them; the page shows a note
(Markdown, with [[links]] to other notes and ticket keys linked to their tickets), edits it,
or lists search results as short snippets. Tickets can be saved to the vault and found in it,
and, when the owner turns it on, a finished ticket writes its own note. Files are read and
written through integrations/notes.py; nothing here touches the Store's database.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import PurePosixPath
from urllib.parse import quote

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ...core import domain as D
from ...core import kinds as K
from ...integrations import notes as N
from ..theme import icon
from ..widgets import button, column, error, label, panel, row, scroll

INDEX_FILE = "notes-index.db"
RECENT_NOTES = 12
# The side pane lists this many of the most used tags.
SHOWN_TAGS = 40


def note_key(snapshot, ticket):
    """The ticket's key as notes and the assistant write it, such as WRK-1A2B3C."""
    project = next((p for p in snapshot["project"] if p["id"] == ticket["project_id"]), {})
    return project.get("project_key", "T") + "-" + ticket["id"][:6].upper()


def linked_markdown(text, keys):
    """A note body for display: [[links]] point at other notes and ticket keys at tickets."""

    def wiki(match):
        target = match.group(1).strip()
        shown = (match.group(2) or target).strip()
        return "[%s](note:%s)" % (shown, quote(target))

    text = N.WIKILINK.sub(wiki, text)
    for key in keys:
        text = re.sub(r"(?<![\w\[/:-])%s(?![\w-])" % re.escape(key), "[%s](ticket:%s)" % (key, key), text)
    return text


class NotesPage:
    notes_query = ""
    notes_open = ""
    # The tag whose notes the page lists (D-111), without #.
    notes_tag = ""
    notes_editing = False
    notes_section = ""
    _notes_vault = None
    _notes_vault_key = None
    notes_error = ""

    # The vault ----------------------------------------------------------------------------

    def notes_vault(self):
        """The vault set in Settings > Integrations > Notes, or None (notes_error says why)."""
        settings = self.data["settings"] if self.data else {}
        key = (
            settings.get("notesVault", ""),
            tuple(settings.get("notesExclude") or ()),
            settings.get("notesFolder", "DayFrame"),
            str(self.store.root),
        )
        if key != self._notes_vault_key:
            self.close_notes_vault()
            self._notes_vault_key = key
            self.notes_error = ""
            if key[0]:
                try:
                    self._notes_vault = N.Vault(key[0], self.store.root / INDEX_FILE, key[1], key[2])
                except (N.NotesError, OSError) as exc:
                    self.notes_error = str(exc)
        return self._notes_vault

    def close_notes_vault(self):
        if self._notes_vault is not None:
            self._notes_vault.close()
        self._notes_vault = None
        self._notes_vault_key = None

    def assistant_vault(self):
        """The vault the local AI may search and read, if the owner allows it."""
        if not self.data or not self.data["settings"].get("notesAssistant", True):
            return None
        return self.notes_vault()

    # Side pane ----------------------------------------------------------------------------

    def notes_context(self):
        l = self.context_layout
        l.addWidget(
            row(label("NOTES", "section"), None, button("", self.toggle_context, "angle-double-left"))
        )
        vault = self.notes_vault()
        if vault is None:
            note = label("Choose your Obsidian vault to see its notes here.", "muted")
            note.setWordWrap(True)
            l.addWidget(note)
            l.addStretch()
            return
        new = button("New note", self.new_note, "plus", True)
        new.setToolTip("A new note in " + (vault.write_folder or "the vault"))
        meeting = button("Meeting note", lambda: self.meeting_note(), "users")
        meeting.setToolTip(
            "A meeting note: date, attendees, agenda, decisions and action items, tagged meeting"
        )
        l.addWidget(new)
        l.addWidget(meeting)
        search = QLineEdit(self.notes_query)
        search.setPlaceholderText("Search notes")
        search.setAccessibleName("Search notes")
        search.setClearButtonEnabled(True)
        timer = QTimer(search)
        timer.setSingleShot(True)
        timer.setInterval(300)
        timer.timeout.connect(lambda: self.search_notes(search.text()))
        search.textChanged.connect(lambda _: timer.start())
        search.returnPressed.connect(lambda: self.search_notes(search.text()))
        l.addWidget(search)
        self.notes_search_field = search
        tree = QTreeWidget()
        tree.setObjectName("projectTree")
        tree.setAccessibleName("Notes in the vault")
        tree.setHeaderHidden(True)
        tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        tree.setTextElideMode(Qt.ElideRight)
        try:
            notes = vault.notes(limit=5000)
        except (N.NotesError, OSError) as exc:
            notes = []
            self.notes_error = str(exc)
        folders = {}
        current = None
        for note in notes:
            parts = PurePosixPath(note["path"]).parts
            parent = tree.invisibleRootItem()
            for i in range(1, len(parts)):
                folder = "/".join(parts[:i])
                if folder not in folders:
                    item = QTreeWidgetItem([parts[i - 1]])
                    item.setIcon(0, icon("folder"))
                    item.setData(0, Qt.UserRole, "")
                    parent.addChild(item)
                    folders[folder] = item
                parent = folders[folder]
            item = QTreeWidgetItem([note["title"]])
            item.setIcon(0, icon("file-alt"))
            item.setData(0, Qt.UserRole, note["path"])
            item.setToolTip(0, note["path"] + "\n" + note["modified"])
            parent.addChild(item)
            if note["path"] == self.notes_open:
                current = item
        tree.expandToDepth(0)
        if current is not None:
            tree.setCurrentItem(current)
            tree.scrollToItem(current)
        tree.itemClicked.connect(
            lambda item, _column: item.data(0, Qt.UserRole)
            and QTimer.singleShot(0, lambda: self.open_note(item.data(0, Qt.UserRole)))
        )
        l.addWidget(tree, 1)
        try:
            tags = vault.tags()[:SHOWN_TAGS]
        except (N.NotesError, OSError):
            tags = []
        if tags:
            l.addWidget(label("TAGS", "section"))
            listing = QListWidget()
            listing.setObjectName("notesTags")
            listing.setAccessibleName("Tags in the vault; choose one to list its notes")
            for tag, count in tags:
                item = QListWidgetItem("#%s  %d" % (tag, count))
                item.setData(Qt.UserRole, tag)
                item.setToolTip("Notes tagged #%s (%d). Choose again to show all notes." % (tag, count))
                listing.addItem(item)
                if tag.casefold() == self.notes_tag.casefold():
                    listing.setCurrentItem(item)
            listing.setMaximumHeight(
                min(160, listing.sizeHintForRow(0) * listing.count() + 2 * listing.frameWidth() + 4)
            )
            listing.itemClicked.connect(
                lambda item: QTimer.singleShot(
                    0, lambda t=item.data(Qt.UserRole): self.filter_notes_by_tag(t)
                )
            )
            l.addWidget(listing)
        stats = vault.stats()
        text = "%d notes" % stats["notes"]
        if stats["skipped"]:
            text += " · %d private items skipped" % stats["skipped"]
        summary = label(text, "muted")
        summary.setWordWrap(True)
        summary.setToolTip(
            "Dot folders, .obsidian and .trash, names with password, secret or credential, and the "
            "folders excluded in Settings are never indexed, shown or sent to the local AI."
        )
        l.addWidget(summary)

    # Page ---------------------------------------------------------------------------------

    def show_notes(self):
        vault = self.notes_vault()
        if vault is None:
            self.notes_setup()
            return
        header = self.page_header.layout()
        refresh = button("", self.refresh_notes_index, "sync-alt")
        refresh.setToolTip("Read the vault again")
        refresh.setAccessibleName("Read the vault again")
        header.addWidget(refresh)
        if self.notes_query.strip():
            self.notes_results(vault)
        elif self.notes_open:
            self.note_view(vault)
        elif self.notes_tag:
            self.notes_tagged(vault)
        else:
            self.notes_home(vault)

    def notes_setup(self):
        card, layout = panel("Your notes")
        for text in (
            "DayFrame can use an Obsidian vault (a folder of Markdown notes) as your notes: browse and "
            "search them here, find them from tickets, save tickets as notes, and let the local AI "
            "search and read them, a few short pieces at a time, so answers stay grounded without "
            "filling its context.",
            "Folders named like passwords, secrets or credentials, dot folders and the folders you "
            "exclude are never indexed or shown. The search index is kept in your DayFrame profile, "
            "not in the vault.",
        ):
            note = label(text, "muted")
            note.setWordWrap(True)
            layout.addWidget(note)
        if self.notes_error:
            problem = label(self.notes_error, "warning")
            problem.setWordWrap(True)
            layout.addWidget(problem)
        layout.addWidget(
            row(button("Choose the vault folder…", self.choose_notes_vault, "folder-open", True), None)
        )
        self.work_layout.addWidget(card)
        self.work_layout.addStretch()

    def choose_notes_vault(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose the Obsidian vault", self.data["settings"]["notesVault"]
        )
        if folder:
            self.execute("settings.save", {"notesVault": folder})

    def refresh_notes_index(self):
        vault = self.notes_vault()
        if vault is None:
            return
        try:
            changed = vault.refresh(force=True)
        except OSError as exc:
            error(self, exc)
            return
        self.toast.setText("Notes are up to date" + (" (%d changed)" % changed if changed else ""))
        self.refresh_page()

    def notes_home(self, vault):
        content, body = column(spacing=8)
        body.addWidget(label("RECENTLY CHANGED", "muted"))
        for note in vault.notes(limit=RECENT_NOTES, recent=True):
            body.addWidget(self.note_card(note["title"], note["path"], note["modified"]))
        if not vault.notes(limit=1):
            body.addWidget(label("The vault has no notes yet. New note starts one.", "muted"))
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def notes_tagged(self, vault):
        try:
            found = vault.notes(limit=500, recent=True, tag=self.notes_tag)
        except (N.NotesError, OSError) as exc:
            error(self, exc)
            found = []
        content, body = column(spacing=8)
        body.addWidget(
            row(
                label("%d notes tagged #%s" % (len(found), self.notes_tag), "muted"),
                None,
                button("All notes", lambda: self.filter_notes_by_tag(""), "times"),
            )
        )
        for note in found:
            others = [t for t in note["tags"] if t.casefold() != self.notes_tag.casefold()]
            detail = note["modified"] + ("  ·  " + " ".join("#" + t for t in others[:6]) if others else "")
            body.addWidget(self.note_card(note["title"], note["path"], detail))
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def filter_notes_by_tag(self, tag):
        """List the notes with a tag on the page; choosing the tag whose list is shown again
        (or "") shows every note."""
        if self.page == "Notes" and self.notes_editing and not self.leave_note_editor():
            return
        listed = (
            self.page == "Notes" and self.notes_tag and not self.notes_open and not self.notes_query.strip()
        )
        self.notes_tag = "" if listed and tag.casefold() == self.notes_tag.casefold() else tag
        self.notes_open = ""
        self.notes_query = ""
        self.notes_editing = False
        if self.page != "Notes":
            self.navigate("Notes")
        else:
            self.refresh_page()

    def note_card(self, title, path, detail="", snippet="", section=""):
        card = QFrame()
        card.setObjectName("panel")
        card.setCursor(Qt.PointingHandCursor)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(2)
        head = label(title, "section")
        head.setWordWrap(True)
        layout.addWidget(head)
        where = label(path + ("  ·  " + detail if detail else ""), "muted")
        where.setWordWrap(True)
        layout.addWidget(where)
        if snippet:
            text = label(snippet)
            text.setWordWrap(True)
            layout.addWidget(text)
        card.setAccessibleName(title)
        card.mousePressEvent = lambda event: QTimer.singleShot(0, lambda: self.open_note(path, section))
        return card

    def notes_results(self, vault):
        try:
            found = vault.search(self.notes_query, limit=20)
        except (N.NotesError, OSError) as exc:
            error(self, exc)
            found = []
        content, body = column(spacing=8)
        body.addWidget(
            row(
                label('%d results for "%s"' % (len(found), self.notes_query.strip()), "muted"),
                None,
                button("Clear", lambda: self.search_notes(""), "times"),
            )
        )
        for hit in found:
            heading = hit["heading"].split(" > ")
            section = heading[-1] if len(heading) > 1 else ""
            body.addWidget(
                self.note_card(hit["title"], hit["path"], " › ".join(heading[1:]), hit["snippet"], section)
            )
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def note_view(self, vault):
        try:
            path, text = vault.text(self.notes_open)
        except (N.NotesError, OSError) as exc:
            self.notes_open = ""
            self.toast.setText(str(exc))
            self.notes_home(vault)
            return
        fields, body_text = N.split_frontmatter(text)
        title = N.note_title(path, fields, body_text)
        header = self.page_header.layout()
        header.addWidget(button("Open in Obsidian", lambda: self.open_in_obsidian(path), "external-link-alt"))
        if not self.notes_editing:
            header.addWidget(button("Edit", lambda: self.edit_note(True), "pen", True))
            header.addWidget(
                button("Make a ticket", lambda: self.ticket_from_note(path, title), "ticket-alt")
            )
        tags = fields.get("tags") or []
        tags = [tags] if isinstance(tags, str) else tags
        where = label(path + ("  ·  #" + "  #".join(tags) if tags else ""), "muted")
        where.setWordWrap(True)
        self.work_layout.addWidget(where)
        if self.notes_editing:
            editor = QPlainTextEdit(text)
            editor.setObjectName("noteEditor")
            editor.setAccessibleName("Note text")
            self.work_layout.addWidget(editor, 1)
            self.note_editor = editor
            self.work_layout.addWidget(
                row(
                    label(
                        "Saved straight to the vault; Ctrl+Z after saving puts the old text back.", "muted"
                    ),
                    None,
                    button("Cancel", lambda: self.edit_note(False), "times"),
                    button("Save", lambda: self.save_note(path, text, editor.toPlainText()), "check", True),
                )
            )
            QShortcut(QKeySequence.Save, editor, lambda: self.save_note(path, text, editor.toPlainText()))
            editor.setFocus()
            return
        keys = [k for k in N.ticket_keys(body_text) if self.ticket_by_key(k)]
        view = QTextBrowser()
        view.setObjectName("noteView")
        view.setAccessibleName("Note")
        view.setOpenLinks(False)
        view.setMarkdown(linked_markdown(body_text, keys))
        view.anchorClicked.connect(lambda url: QTimer.singleShot(0, lambda: self.note_link(url)))
        self.work_layout.addWidget(view, 1)
        if self.notes_section:
            QTimer.singleShot(0, lambda: view.find(self.notes_section))
        links = []
        try:
            links = vault.backlinks(path)
        except N.NotesError:
            pass
        extra = []
        if keys:
            extra.append(label("Tickets:", "muted"))
            for key in keys[:6]:
                ticket = self.ticket_by_key(key)
                extra.append(button(key, lambda _=False, t=ticket: self.open_ticket(t["id"]), "ticket-alt"))
        if links:
            extra.append(label("Linked from:", "muted"))
            for other in links[:6]:
                extra.append(
                    button(PurePosixPath(other).stem, lambda _=False, o=other: self.open_note(o), "file-alt")
                )
        if extra:
            self.work_layout.addWidget(row(*extra, None))

    def note_link(self, url):
        scheme = url.scheme()
        target = url.toString()[len(scheme) + 1 :]
        if scheme == "note":
            from urllib.parse import unquote

            self.open_note(unquote(target))
        elif scheme == "ticket":
            ticket = self.ticket_by_key(target)
            if ticket:
                self.open_ticket(ticket["id"])
        elif scheme in ("http", "https", "mailto", "obsidian"):
            QDesktopServices.openUrl(url)

    def ticket_by_key(self, key):
        """The ticket a key such as WRK-1A2B3C names, if it is here and not deleted."""
        project_key, _, short = key.rpartition("-")
        projects = {p["id"] for p in self.data["project"] if p["project_key"] == project_key}
        return next(
            (
                t
                for t in self.data["ticket"]
                if t["project_id"] in projects and t["id"][:6].upper() == short and not t.get("deleted_at")
            ),
            None,
        )

    # Actions ------------------------------------------------------------------------------

    def search_notes(self, text):
        if text == self.notes_query:
            return
        self.notes_query = text
        focus = getattr(self, "notes_search_field", None)
        had_focus = focus is not None and focus.hasFocus()
        self.refresh_page()
        field = getattr(self, "notes_search_field", None)
        if had_focus and field is not None:
            field.setFocus()
            field.end(False)

    def open_note(self, path, section=""):
        if self.page == "Notes" and self.notes_editing and not self.leave_note_editor():
            return
        self.notes_open = path
        self.notes_section = section
        self.notes_editing = False
        self.notes_query = ""
        if self.page != "Notes":
            self.navigate("Notes")
        else:
            self.refresh_page()

    def leave_note_editor(self):
        editor = getattr(self, "note_editor", None)
        try:
            changed = editor is not None and editor.document().isModified()
        except RuntimeError:
            changed = False
        if not changed:
            return True
        from ..code_dialogs import confirm

        return confirm(
            self, "Leave the note", "Your changes to this note are not saved.", action="Discard changes"
        )

    def edit_note(self, on):
        if not on and not self.leave_note_editor():
            return
        self.notes_editing = on
        self.refresh_page()

    def save_note(self, path, before, after):
        vault = self.notes_vault()
        if vault is None:
            return
        if after == before:
            self.notes_editing = False
            self.refresh_page()
            return
        try:
            vault.write(path, after, expected=before)
        except (N.NotesError, OSError) as exc:
            error(self, exc)
            return
        self.notes_editing = False
        self.undo_action = lambda: self.undo_note_write(path, before, after)
        self.toast.setText("Saved to the vault · Ctrl+Z puts the old text back")
        self.refresh_page()

    def undo_note_write(self, path, before, after):
        vault = self.notes_vault()
        if vault is None:
            return
        try:
            vault.restore(path, before, after)
        except (N.NotesError, OSError) as exc:
            error(self, exc)
            return
        if before is None and self.notes_open == path:
            self.notes_open = ""
        self.toast.setText("Note put back" if before is not None else "Note removed")
        self.refresh_page()

    def new_note(self, title=None, text="", tags=("dayframe",), open_it=True, folder=None, edit=None):
        """Create a note in DayFrame's folder of the vault; returns its path. It opens for
        editing when it starts empty, or when edit says so."""
        vault = self.notes_vault()
        if vault is None:
            self.navigate("Notes")
            return None
        if title is None:
            title, ok = QInputDialog.getText(self, "New note", "Title")
            title = " ".join(title.split())
            if not ok or not title:
                return None
        try:
            path = vault.new_path(title, folder)
            content = vault.compose(title, text, tags)
            vault.write(path, content)
        except (N.NotesError, OSError) as exc:
            error(self, exc)
            return None
        self.undo_action = lambda: self.undo_note_write(path, None, content)
        if open_it:
            self.notes_open = path
            self.notes_query = ""
            self.notes_section = ""
            self.notes_editing = (not text) if edit is None else edit
            if self.page != "Notes":
                self.navigate("Notes")
            else:
                self.refresh_page()
        return path

    def open_in_obsidian(self, path):
        vault = self.notes_vault()
        if vault is None:
            return
        url = "obsidian://open?vault=%s&file=%s" % (quote(vault.root.name), quote(path[: -len(N.SUFFIX)]))
        if not QDesktopServices.openUrl(QUrl(url)):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(vault.root / path)))

    def ticket_from_note(self, path, title):
        """A new ticket that links back to the note."""
        project = self.project_id or next((p["id"] for p in self.data["project"] if not p["archived"]), None)
        if project is None:
            self.toast.setText("Create a project first")
            return
        stem = PurePosixPath(path).stem
        created = self.execute(
            "ticket.save",
            {
                "project_id": project,
                "title": title[:200],
                "description": "From the note [[%s]] (%s)" % (stem, path),
            },
            refresh=False,
        )
        if created:
            self.undo_action = lambda: self.execute("trash.delete", {"kind": "ticket", "id": created["id"]})
            self.toast.setText("Ticket created from the note · Ctrl+Z moves it to the Trash")
            self.open_ticket(created["id"])

    # Tickets and notes --------------------------------------------------------------------

    def find_ticket_in_notes(self, ticket):
        self.notes_query = note_key(self.data, ticket) + " " + ticket["title"]
        self.notes_open = ""
        self.navigate("Notes")

    def ticket_note_text(self, ticket):
        """A ticket as Markdown for the vault: where it stands, its description, checklist,
        details and the time tracked on it."""
        project = self.project_name(ticket["project_id"])
        kind = K.ticket_kind(ticket.get("ticket_type"))
        today = D.day_key(self.data["settings"]["timezone"])
        lines = [
            "- Ticket: " + note_key(self.data, ticket),
            "- Project: " + project,
            "- Kind: " + kind.name,
            "- Stage: "
            + ticket["status"].capitalize()
            + (" · " + ticket["priority"] if ticket.get("priority") else ""),
        ]
        if ticket.get("due_date"):
            lines.append("- Due: " + ticket["due_date"])
        tracked = self.tracked_ms(ticket["id"])
        if tracked:
            lines.append("- Time tracked: " + D.duration(tracked))
        summary = K.summary(kind, ticket, today) if ticket.get("details") else ""
        if summary:
            lines.append("- " + summary)
        if ticket.get("labels"):
            lines.append("- Labels: " + ", ".join(ticket["labels"]))
        text = "\n".join(lines)
        if ticket.get("description", "").strip():
            text += "\n\n## Description\n\n" + ticket["description"].strip()
        if ticket.get("checklist"):
            text += "\n\n## Checklist\n\n" + "\n".join(
                ("- [x] " if c["done"] else "- [ ] ") + c["text"] for c in ticket["checklist"]
            )
        return text

    def save_ticket_note(self, ticket, quiet=False):
        """Write the ticket to the vault: a new note in DayFrame's Tickets folder, or a dated
        update at the end of the one it already has. Returns the note's path."""
        vault = self.notes_vault()
        if vault is None:
            if not quiet:
                self.toast.setText("Choose your notes vault in Settings > Integrations > Notes first")
            return None
        key = note_key(self.data, ticket)
        folder = (vault.write_folder + "/" if vault.write_folder else "") + "Tickets"
        title = key + " " + ticket["title"]
        text = self.ticket_note_text(ticket)
        try:
            existing = next(
                (
                    n["path"]
                    for n in vault.notes(folder, 10000)
                    if PurePosixPath(n["path"]).stem.startswith(key)
                ),
                None,
            )
            if existing:
                stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
                path, before = vault.append(existing, text, "Update " + stamp)
                after = vault.text(path)[1]
            else:
                path = vault.new_path(title, folder)
                # The ticket's labels become the note's tags, so notes sort like tickets (D-111).
                after = vault.compose(title, text, ["dayframe", "ticket"] + list(ticket.get("labels") or []))
                vault.write(path, after)
                before = None
        except (N.NotesError, OSError) as exc:
            if not quiet:
                error(self, exc)
            return None
        if not quiet:
            self.undo_action = lambda: self.undo_note_write(path, before, after)
            self.toast.setText("Saved to notes: " + path + " · Ctrl+Z takes it back")
        return path

    def meeting_note(self, ticket=None):
        """A new meeting note (D-111) from the template: date, attendees, agenda, notes,
        decisions and action items, tagged meeting, naming the ticket when there is one."""
        vault = self.notes_vault()
        if vault is None:
            self.toast.setText("Choose your notes vault in Settings > Integrations > Notes first")
            return None
        now = datetime.now()
        default = "Meeting " + now.strftime("%Y-%m-%d") + (" " + ticket["title"] if ticket else "")
        title, ok = QInputDialog.getText(self, "Meeting note", "Title", text=default)
        title = " ".join(title.split())
        if not ok or not title:
            return None
        lines = ["- Date: " + now.strftime("%Y-%m-%d %H:%M"), "- Attendees: "]
        tags = ["dayframe", "meeting"]
        if ticket:
            lines.append("- Ticket: " + note_key(self.data, ticket) + " " + ticket["title"])
            tags += list(ticket.get("labels") or [])
        lines += [
            "",
            "## Agenda",
            "",
            "- ",
            "",
            "## Notes",
            "",
            "",
            "## Decisions",
            "",
            "- ",
            "",
            "## Action items",
            "",
            "- [ ] ",
        ]
        return self.new_note(title, "\n".join(lines), tags, edit=True)

    def auto_notes(self, before, after):
        """Notes for tickets that were just finished, when the owner turned that on."""
        if not after or not after["settings"].get("notesAuto") or not before:
            return
        done = {t["id"] for t in before["ticket"] if t["status"] == "done"}
        finished = [
            t
            for t in after["ticket"]
            if t["status"] == "done" and t["id"] not in done and not t["archived"] and not t.get("deleted_at")
        ]
        if not finished or self.notes_vault() is None:
            return
        saved = [p for p in (self.save_ticket_note(t, quiet=True) for t in finished[:20]) if p]
        if saved:
            self.toast.setText(
                "Finished: saved %s to notes" % ("a note" if len(saved) == 1 else "%d notes" % len(saved))
            )

    # Assistant proposals -------------------------------------------------------------------

    def apply_note_proposal(self, p):
        """Write a note the local AI proposed; returns the undo plan."""
        vault = self.notes_vault()
        if vault is None:
            raise N.NotesError("No notes folder is set up.")
        payload = p["payload"]
        if p["method"] == "notes.write":
            vault.write(payload["path"], payload["text"])
            path, before = payload["path"], None
        else:
            path, before = vault.append(payload["path"], payload["text"], payload.get("heading", ""))
        after = vault.text(path)[1]
        if (before and len(before) > 200_000) or len(after) > 400_000:
            return None
        return {
            "method": "notes.restore",
            "kind": "note",
            "id": path,
            "payload": {"path": path, "before": before, "after": after},
        }

    def undo_note_proposal(self, plan):
        vault = self.notes_vault()
        if vault is None:
            raise N.NotesError("No notes folder is set up.")
        payload = plan["payload"]
        vault.restore(payload["path"], payload["before"], payload["after"])
