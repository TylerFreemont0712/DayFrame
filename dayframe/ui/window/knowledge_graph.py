"""Knowledge's third phase (docs/product/KNOWLEDGE.md): the graph of linked notes, and merging
person and client pages, whose other spellings are kept as aliases so they never make a page of
their own again.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox, QDialog

from ...core import knowledge as KN
from ..code_dialogs import confirm
from ..theme import icon
from ..views.note_graph import NoteGraph
from ..widgets import FormDialog, ask_text, button, combo, label

SCOPES = (("note", "Around this note"), ("all", "Everything linked"))
DEPTHS = ((1, "Its links"), (2, "Two steps"))


class KnowledgeGraphMixin:
    knowledge_graph_scope = "note"
    knowledge_graph_depth = 1
    knowledge_graph_center = ""

    # Graph -----------------------------------------------------------------------------------------

    def open_graph(self, note_id=""):
        """Show the graph around a note (the open one when not given)."""
        self.flush_note_editors()
        self.knowledge_graph_center = note_id or self.current_note_id()
        self.knowledge_mode = "graph"
        if self.page != "Knowledge":
            self.navigate("Knowledge")
        else:
            self.refresh_page()

    def set_graph_option(self, field, value):
        setattr(self, field, value)
        self.refresh_page()

    def show_graph(self):
        brain = self.brain()
        center = self.knowledge_graph_center
        if center not in brain.headers:
            center = self.current_note_id()
        scope = self.knowledge_graph_scope
        graph = brain.graph(center if scope == "note" else None, self.knowledge_graph_depth)
        header = self.page_header.layout()
        scopes = combo(SCOPES, scope)
        scopes.setAccessibleName("Which notes")
        scopes.currentIndexChanged.connect(
            lambda _i: QTimer.singleShot(
                0, lambda: self.set_graph_option("knowledge_graph_scope", scopes.currentData())
            )
        )
        header.addWidget(scopes)
        if scope == "note":
            depths = combo(DEPTHS, self.knowledge_graph_depth)
            depths.setAccessibleName("How far")
            depths.currentIndexChanged.connect(
                lambda _i: QTimer.singleShot(
                    0, lambda: self.set_graph_option("knowledge_graph_depth", depths.currentData())
                )
            )
            header.addWidget(depths)
        back = button("Back to the note", lambda: self.leave_graph(center), "file-alt")
        header.addWidget(back)
        title = brain.headers.get(center, {}).get("title", "")
        if not graph["nodes"]:
            self.work_layout.addWidget(
                label("No linked notes yet. Link notes with [[Title]] in your text.", "muted")
            )
            self.work_layout.addStretch()
            return
        caption = (
            "%d notes linked with %s" % (len(graph["nodes"]), title)
            if scope == "note"
            else "%d linked notes" % len(graph["nodes"])
        )
        if graph.get("cut"):
            caption += " (the most linked ones)"
        self.work_layout.addWidget(
            label(caption + " · click a note to open it, scroll to zoom, drag to move", "muted")
        )
        view = NoteGraph(graph)
        view.note_clicked.connect(lambda note_id: QTimer.singleShot(0, lambda: self.leave_graph(note_id)))
        self.work_layout.addWidget(view, 1)
        self.knowledge_graph_view = view

    def leave_graph(self, note_id):
        self.knowledge_mode = ""
        self.open_note(note_id)

    # People ----------------------------------------------------------------------------------------

    def person_titles(self, exclude=""):
        brain = self.brain()
        return sorted(
            (
                (h["title"], h["id"])
                for h in brain.headers.values()
                if h["type"] == "person" and h["id"] != exclude
            ),
            key=lambda x: x[0].casefold(),
        )

    def merge_person(self, note_id):
        """Merge this person or client page into another one."""
        brain = self.brain()
        h = brain.headers.get(note_id)
        others = self.person_titles(note_id)
        if not h or not others:
            self.toast.setText("There is no other person or client page to merge with")
            return
        d = FormDialog(self, "Merge " + h["title"])
        choice = QComboBox()
        choice.setAccessibleName("Merge into")
        choice.setEditable(True)
        choice.setInsertPolicy(QComboBox.NoInsert)
        for title, other in others:
            choice.addItem(icon("user"), title, other)
        d.layout.addWidget(label("Merge into"))
        d.layout.addWidget(choice)
        note = label(
            "%s becomes another name of the page you choose: its notes move there and the name "
            "never makes a page of its own again. Ctrl+Z takes it back." % h["title"],
            "muted",
        )
        note.setWordWrap(True)
        d.layout.addWidget(note)
        d.finish_form()
        if d.exec() != QDialog.Accepted:
            return
        index = choice.findText(choice.currentText())
        if index < 0:
            self.toast.setText("Choose one of the listed pages")
            return
        target = choice.itemData(index)
        self.merge_people(note_id, target)

    def merge_people(self, source, target):
        brain = self.brain()
        payload = {
            "source": source,
            "target": target,
            "source_title": brain.headers[source]["title"],
            "target_title": brain.headers[target]["title"],
        }
        result = self.execute("note.merge", payload, refresh=False)
        if not result:
            return None
        self.undo_action = lambda: self.execute("note.unmerge", result["undo"])
        self.toast.setText("Merged into %s · Ctrl+Z to undo" % payload["target_title"])
        self.knowledge_history = [n for n in getattr(self, "knowledge_history", []) if n != source]
        self.open_note(target)
        return result

    def edit_aliases(self, note_id):
        """Other spellings of a person or client, which open this page instead of making one."""
        brain = self.brain()
        h = brain.headers.get(note_id)
        if not h:
            return
        stored = brain.stored.get(note_id) or {}
        current = (stored.get("details") or {}).get("aliases", [])
        text = ask_text(
            self, "Other names of " + h["title"], "Other names, separated by commas", ", ".join(current)
        )
        if text is None:
            return
        names = []
        for name in text.split(","):
            name = " ".join(name.split())[:100]
            if name and KN.person_key(name) != KN.person_key(h["title"]) and name not in names:
                names.append(name)
        taken = {KN.person_key(n) for n in names} & {
            KN.person_key(other["title"])
            for other in brain.headers.values()
            if other["type"] == "person" and other["id"] != note_id
        }
        if taken and not confirm(
            self,
            "Names of other pages",
            "Some of these names have pages of their own. Use Merge into… to join those pages instead; "
            "keep the names anyway?",
            action="Keep the names",
        ):
            return
        details = {**(stored.get("details") or {}), "aliases": names[:20]}
        if stored:
            self.set_note_field(note_id, "details", details, "Other names saved")
        elif self.execute("note.save", {"id": note_id, "title": h["title"], "details": details}):
            # A page DayFrame made from a name is stored now, under the name it showed.
            self.toast.setText("Other names saved")
