"""Translate page: the editor's modes, the Scene view and character profiles (D-138).

The line panel offers four ways to work on the same translation, F3 to F6: Text (the editor
alone), Chips (reorder and swap the translation's words), Align (link source and target spans;
saved links feed the phrase table) and Box (the line in its game text box, with breaks to drag).
Every mode writes back into the one translation editor as an undoable edit, so Approve, Keep
draft, the checks and the preview work the same in all of them, and a mode refreshes after the
editor's check delay when the text is typed.

The Scene view replaces the line list with the current scene read as a script. Character
profiles are kept on the Termbase tab's Characters view, opened from a speaker's name, and shown
with each of their lines.
"""

from __future__ import annotations

import contextlib

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...translate.errors import TranslateError
from ...translate.preview import BREAK_TOKENS, break_token, remove_breaks
from ..code_dialogs import confirm
from ..labels import CUSTOM_COLORS, label_color
from ..views.align import AlignView
from ..views.box_editor import BoxEditor
from ..views.chips import ChipsView
from ..views.script import ScriptView
from ..widgets import FormDialog, ask_text, button, combo, error, label, panel, row, scroll
from .translate_preview import box_key
from .translate_review import fit_rows, table

MODES = (("text", "Text", "F3"), ("chips", "Chips", "F4"), ("align", "Align", "F5"), ("box", "Box", "F6"))
VIEWS = (("lines", "Lines"), ("scene", "Scene"))
TERM_VIEWS = (("terms", "Terms"), ("characters", "Characters"))
FIRST_PERSON = ("俺", "僕", "私", "あたし", "わたくし", "わし", "拙者", "うち", "自分", "おいら")
REGISTERS = ("polite", "casual", "rough", "feminine", "elderly", "formal", "childlike", "archaic")
PRONOUNS = ("he/him", "she/her", "they/them")
BOX_DEFAULT = {"columns": 32, "lines": 3}
BREAK_NAMES = {"\n": "a line break", "\\n": "\\n", "<br>": "<br>", "<br/>": "<br/>", "<br />": "<br />"}


def speaker_colours(profiles, names):
    """Each speaker's colour: the profile's own, or one of the label colours by name."""
    chosen = {p["name"].casefold(): p["colour"] for p in profiles if p.get("colour")}
    return {name: chosen.get(name.casefold()) or label_color(name) for name in names if name}


def profile_summary(profile):
    parts = [profile[k] for k in ("first_person", "register", "pronouns") if profile.get(k)]
    text = profile["name"] + (" · " + " · ".join(parts) if parts else "")
    if profile.get("voice"):
        text += ". " + profile["voice"]
    return text


class TranslateModes:
    translate_mode = "text"
    translate_view = "lines"
    translate_term_view = "terms"

    # The modes bar -----------------------------------------------------------------------------

    def mode_bar(self, box, bundle, target):
        """Text, Chips, Align and Box above the translation, with F3 to F6 while the panel has focus."""
        self.__dict__["_mode"] = state = {"bundle": bundle, "target": target, "buttons": {}, "refresh": None}
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        for key, name, keys in MODES:
            choose = button(name, lambda _=False, k=key: self.set_translate_mode(k), None)
            choose.setCheckable(True)
            choose.setChecked(key == self.translate_mode)
            choose.setToolTip("%s mode (%s)" % (name, keys))
            choose.setAccessibleName("%s mode" % name)
            state["buttons"][key] = choose
            layout.addWidget(choose)
            shortcut = QShortcut(QKeySequence(keys), box)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda k=key: self.set_translate_mode(k))
        layout.addStretch()
        return bar

    def mode_holder(self):
        state = self.__dict__["_mode"]
        holder = QWidget()
        state["layout"] = QVBoxLayout(holder)
        state["layout"].setContentsMargins(0, 0, 0, 0)
        self.fill_mode()
        return holder

    def set_translate_mode(self, mode):
        self.translate_mode = mode
        state = self.__dict__.get("_mode")
        if not state or "layout" not in state:
            return
        for key, choose in state["buttons"].items():
            choose.setChecked(key == mode)
        self.fill_mode()

    def fill_mode(self):
        state = self.__dict__["_mode"]
        layout = state["layout"]
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()  # it would paint until the event loop deletes it
                item.widget().deleteLater()
        # Text mode gives the editor its full height; the others need the room for their view.
        state["target"].setMaximumHeight(160 if self.translate_mode == "text" else 72)
        state["refresh"] = None
        build = {"chips": self.chips_panel, "align": self.align_panel, "box": self.box_panel}.get(
            self.translate_mode
        )
        if build is not None:
            layout.addWidget(build(state, state["target"].toPlainText()))

    def update_mode(self, text):
        """The editor calls this after its checks, so the open mode follows the text as typed."""
        state = self.__dict__.get("_mode")
        if state and state.get("refresh"):
            with contextlib.suppress(RuntimeError):  # the panel went away with its line
                state["refresh"](text)

    def put_text(self, text):
        """Write ``text`` into the translation editor as one edit Ctrl+Z can undo."""
        state = self.__dict__.get("_mode")
        if not state:
            return
        target = state["target"]
        cursor = target.textCursor()
        cursor.beginEditBlock()
        cursor.select(QTextCursor.Document)
        cursor.insertText(text)
        cursor.endEditBlock()

    def alignment_for(self, segment_id, text, fresh=False):
        wb = self.workbench()
        try:
            return wb.alignment(segment_id, text, fresh=fresh)
        except TranslateError:
            return None

    # Chips -------------------------------------------------------------------------------------

    def chips_panel(self, state, text):
        segment_id = state["bundle"]["segment"]["id"]
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 2, 0, 2)
        view = ChipsView(edit=self.edit_chip)
        view.alternatives = lambda index: self.chip_alternatives(segment_id, view, index)
        view.changed.connect(self.put_text)
        state["chips"] = view

        def refresh(current):
            found = self.alignment_for(segment_id, current)
            if found is not None:
                view.set_line(
                    found["source_units"], found["target_units"], found["links"], found["target_lang"]
                )

        state["refresh"] = refresh
        refresh(text)
        layout.addWidget(view)
        hint = label("Drag a chip to move it · double-click to edit · right-click for alternatives", "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return frame

    def chip_alternatives(self, segment_id, view, index):
        for src, tgt, _how in view.pairs:
            if index in tgt:
                start = min(view.source[i]["start"] for i in src)
                end = max(view.source[i]["end"] for i in src)
                try:
                    return self.workbench().alternatives(segment_id, start, end)
                except TranslateError:
                    return []
        return []

    def edit_chip(self, text):
        return ask_text(self, "Edit chip", "Text:", text)

    # Align -------------------------------------------------------------------------------------

    def align_panel(self, state, text):
        segment_id = state["bundle"]["segment"]["id"]
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 6, 0, 2)
        view = AlignView()
        area = QScrollArea()
        area.setFrameShape(QFrame.NoFrame)
        area.setWidget(view)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        status = label("", "muted")
        status.setWordWrap(True)
        save = button("Save alignment", None, "link", True)
        save.setToolTip("Keep these links: their phrase pairs join the phrase table")
        again = button("Propose again", None, "redo")
        forget = button("Forget saved", None, "unlink")
        state["align"] = view

        def refresh(current, fresh=False):
            found = self.alignment_for(segment_id, current, fresh)
            if found is None or not current.strip():
                view.set_line(found["source_units"] if found else [], [], [])
                status.setText("Type a translation to align it with the source.")
                save.setEnabled(False)
            else:
                view.set_line(found["source_units"], found["target_units"], found["links"])
                save.setEnabled(True)
                if found["saved"]:
                    status.setText("Saved: its phrase pairs are in the phrase table.")
                elif found["stale"]:
                    status.setText("You saved links for an earlier translation; these are proposed afresh.")
                else:
                    status.setText(
                        "Proposed from the glossary, the phrase table and your approved lines. "
                        "Save to teach the phrase table."
                    )
                forget.setEnabled(found["has_saved"])
            area.setFixedHeight(view.height() + area.horizontalScrollBar().sizeHint().height() + 2)

        view.linksChanged.connect(lambda _links: status.setText("Changed: save to keep these links."))
        save.clicked.connect(lambda: self.save_line_alignment(segment_id, state, view, refresh))
        again.clicked.connect(lambda: refresh(state["target"].toPlainText(), True))
        forget.clicked.connect(lambda: self.forget_line_alignment(segment_id, state, refresh))
        state["refresh"] = refresh
        refresh(text)
        layout.addWidget(area)
        legend = label(
            "Drag across units on one side, then on the other, to link them; right-click to unlink. "
            "Accent lines come from the glossary, red ones are forms it says not to use, and dashed ones "
            "are guesses from your approved lines.",
            "muted",
        )
        legend.setWordWrap(True)
        layout.addWidget(legend)
        layout.addWidget(status)
        layout.addWidget(row(save, again, forget, None))
        return frame

    def save_line_alignment(self, segment_id, state, view, refresh):
        text = state["target"].toPlainText()
        try:
            saved = self.workbench().save_alignment(segment_id, text, view.links)
        except TranslateError as exc:
            error(self, exc)
            return
        pairs = sum(1 for link in saved["links"] if link[4] != "same")
        self.toast.setText("Alignment saved: %d phrase pair%s" % (pairs, "" if pairs == 1 else "s"))
        refresh(text)

    def forget_line_alignment(self, segment_id, state, refresh):
        try:
            self.workbench().clear_alignment(segment_id)
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Saved alignment forgotten")
        refresh(state["target"].toPlainText())

    # Box ---------------------------------------------------------------------------------------

    def box_size(self, document_id):
        """The document's text box (columns × lines, 0 lines for any), or a common game box."""
        with self.workbench().db.read() as db:
            found = db.setting(box_key(document_id))
        if not found:
            return dict(BOX_DEFAULT)
        return {
            "columns": int(found.get("columns") or BOX_DEFAULT["columns"]),
            "lines": int(found.get("lines") or 0),
        }

    def save_box_size(self, document_id, columns, lines):
        wb = self.workbench()
        value = {"columns": int(columns), "lines": int(lines)}
        with wb.db.write() as db:
            db.set_setting(box_key(document_id), value)
        preview = self.__dict__.get("_preview")
        if preview:
            preview["inputs"]["box"] = value
            text = preview["text"]
            preview["text"] = None
            self.update_preview(text)

    def box_panel(self, state, text):
        seg = state["bundle"]["segment"]
        size = self.box_size(seg["document_id"])
        brk = break_token(seg["source"])
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 2, 0, 2)
        columns = QSpinBox()
        columns.setRange(4, 200)
        columns.setValue(size["columns"])
        columns.setAccessibleName("Box width in half-width columns")
        columns.setToolTip("Half-width columns: a Japanese character takes two")
        columns.setMaximumWidth(80)
        lines = QSpinBox()
        lines.setRange(0, 30)
        lines.setSpecialValueText("any")
        lines.setValue(size["lines"])
        lines.setAccessibleName("Lines the box holds")
        lines.setMaximumWidth(80)
        editor = BoxEditor()
        area = QScrollArea()
        area.setFrameShape(QFrame.NoFrame)
        area.setWidget(editor)
        issues = label("", "muted")
        issues.setWordWrap(True)
        issues.setAccessibleName("Box checks")
        state["box"] = editor

        def refresh(current):
            editor.set_text(current, columns.value(), lines.value(), brk)
            area.setFixedHeight(
                min(260, editor.height() + area.horizontalScrollBar().sizeHint().height() + 2)
            )
            found = [i["message"] for i in editor.issues]
            issues.setText(" · ".join(found) if found else "Fits the box.")
            issues.setProperty("kind", "warning" if found else "muted")
            issues.style().unpolish(issues)
            issues.style().polish(issues)

        def resized():
            self.save_box_size(seg["document_id"], columns.value(), lines.value())
            refresh(state["target"].toPlainText())

        columns.editingFinished.connect(resized)
        lines.editingFinished.connect(resized)
        editor.changed.connect(self.put_text)
        state["refresh"] = refresh
        refresh(text)
        unwrap = button(
            "Take out written breaks",
            lambda: self.put_text(remove_breaks(state["target"].toPlainText(), brk)),
            "align-justify",
        )
        layout.addWidget(
            row(
                label("Box", "muted"),
                columns,
                label("columns ×", "muted"),
                lines,
                label("lines", "muted"),
                None,
                unwrap,
            )
        )
        layout.addWidget(area)
        layout.addWidget(issues)
        hint = label(
            "Drag a break marker to move the break; double-click a filled one to take it out. "
            "Breaks are written as %s%s."
            % (BREAK_NAMES.get(brk, brk), ", like the source" if brk in seg["source"] else ""),
            "muted",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return frame

    # The Scene view ----------------------------------------------------------------------------

    def view_picker(self):
        which = combo(list(VIEWS), self.translate_view)
        which.setAccessibleName("Show the document as")
        which.setToolTip("Lines lists the document; Scene reads the current scene as a script")
        which.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_translate_view(which.currentData()))
        )
        return which

    def set_translate_view(self, view):
        if view != self.translate_view and self.leave_editor():
            self.translate_view = view
        self.refresh_page()

    def scene_panel(self, wb, doc, current):
        box, bl = panel("Scene")
        box.setMinimumWidth(380)
        try:
            found = wb.scene_lines(doc["id"], current)
        except TranslateError as exc:
            bl.addWidget(label(str(exc), "warning"))
            return box
        if not found["lines"]:
            bl.addWidget(label("No lines in this document.", "muted"))
            return box
        index, first_ids = found["index"], found["first_ids"]
        earlier = button("", lambda: self.select_segment(first_ids[index - 1]), "chevron-left")
        earlier.setAccessibleName("Previous scene")
        earlier.setEnabled(index > 0)
        later = button("", lambda: self.select_segment(first_ids[index + 1]), "chevron-right")
        later.setAccessibleName("Next scene")
        later.setEnabled(index + 1 < found["count"])
        title = label("%s · scene %d of %d" % (found["label"], index + 1, found["count"]), "section")
        title.setAccessibleName("Scene")
        bl.addWidget(row(earlier, title, None, later))
        names = {line["speaker"] for line in found["lines"] if line["speaker"]}
        colours = speaker_colours(wb.list_profiles(doc["project_id"]), names)
        script = ScriptView(
            found["lines"], current, colours, self.select_segment,
            lambda name: self.open_profile(doc["project_id"], name=name),
        )  # fmt: skip
        self.scene_script = script
        bl.addWidget(scroll(script), 1)
        return box

    # Character profiles ------------------------------------------------------------------------

    def speaker_note(self, bundle):
        """The line's speaker as their profile describes them, or an offer to describe them."""
        speaker = (bundle.get("context") or {}).get("speaker")
        profile = bundle.get("profile")
        project_id = bundle["segment"]["project_id"]
        if profile:
            note = label(profile_summary(profile), "muted")
            note.setWordWrap(True)
            note.setAccessibleName("Speaker profile")
            samples = profile.get("samples") or []
            if samples:
                note.setToolTip("Sample lines:\n" + "\n".join(samples[:6]))
            edit = button("", lambda: self.open_profile(project_id, profile_id=profile["id"]), "user-edit")
            edit.setAccessibleName("Edit %s's profile" % profile["name"])
            edit.setToolTip("Edit %s's profile" % profile["name"])
            holder = QWidget()
            layout = QHBoxLayout(holder)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(note, 1)
            layout.addWidget(edit, 0, Qt.AlignTop)
            return holder
        if speaker:
            describe = button(
                "Describe %s…" % speaker, lambda: self.open_profile(project_id, name=speaker), "user-plus"
            )
            describe.setToolTip("Write down how %s talks; the editor and the local AI use it" % speaker)
            return row(describe, None)
        return None

    def open_profile(self, project_id, name=None, profile_id=None):
        """Edit a character's profile (a new one for ``name`` when there is none)."""
        wb = self.workbench()
        profile = None
        if profile_id is not None:
            profile = wb.get_profile(profile_id)
        elif name:
            profile = wb.profile_for(project_id, name)
        if self.edit_profile(project_id, profile, name) and self.leave_editor():
            self.refresh_page()

    def edit_profile(self, project_id, profile, name=None):
        wb = self.workbench()
        dialog = FormDialog(self, "Character profile")
        dialog.resize(520, 520)
        form = QFormLayout()
        fields = {}

        def choice(values, current, editable=True):
            box = QComboBox()
            box.setEditable(editable)
            box.addItem("")
            box.addItems(list(values))
            box.setCurrentText(current or "")
            return box

        profile = profile or {}
        fields["name"] = QLineEdit(profile.get("name") or name or "")
        fields["first_person"] = choice(FIRST_PERSON, profile.get("first_person"))
        fields["addresses"] = QLineEdit(profile.get("addresses") or "")
        fields["addresses"].setPlaceholderText("For example: calls Mina “Mina-chan”, uses お前 for rivals")
        fields["register"] = choice(REGISTERS, profile.get("register"))
        fields["pronouns"] = choice(PRONOUNS, profile.get("pronouns"))
        fields["voice"] = QPlainTextEdit(profile.get("voice") or "")
        fields["voice"].setPlaceholderText("How they should sound in the translation")
        fields["voice"].setMaximumHeight(90)
        fields["samples"] = QPlainTextEdit("\n".join(profile.get("samples") or []))
        fields["samples"].setPlaceholderText("Sample lines, one a line")
        fields["samples"].setMaximumHeight(90)
        colours = [("", "Automatic")] + [(c, c) for c in dict.fromkeys(CUSTOM_COLORS)]
        if profile.get("colour") and profile["colour"] not in CUSTOM_COLORS:
            colours.append((profile["colour"], profile["colour"]))
        fields["colour"] = combo(colours, profile.get("colour") or "")
        for key, title in (
            ("name", "Name"), ("first_person", "Calls themself"), ("addresses", "Addresses others"),
            ("register", "Register"), ("pronouns", "Pronouns"), ("voice", "Voice"),
            ("samples", "Sample lines"), ("colour", "Colour"),
        ):  # fmt: skip
            fields[key].setAccessibleName(title)
            form.addRow(title, fields[key])
        dialog.layout.addLayout(form)
        dialog.finish_form()
        if dialog.exec() != QDialog.Accepted:
            return False

        def text(key):
            widget = fields[key]
            if isinstance(widget, QPlainTextEdit):
                return widget.toPlainText()
            if isinstance(widget, QComboBox) and not widget.isEditable():
                return widget.currentData()
            return widget.currentText() if isinstance(widget, QComboBox) else widget.text()

        values = {
            k: text(k)
            for k in ("name", "first_person", "addresses", "register", "pronouns", "voice", "colour")
        }
        values["samples"] = [s for s in fields["samples"].toPlainText().splitlines() if s.strip()]
        values["concept_id"] = self.character_concept(project_id, values["name"])
        try:
            if profile.get("id"):
                wb.update_profile(profile["id"], base_revision=profile["revision"], **values)
            else:
                wb.create_profile(project_id, **values)
        except TranslateError as exc:
            error(self, exc)
            return False
        self.toast.setText("Profile saved")
        return True

    def character_concept(self, project_id, name):
        """The termbase concept whose term is exactly the character's name, if there is one."""
        wb = self.workbench()
        name = (name or "").strip()
        matcher = wb.matcher(project_id) if name else None
        if matcher is None:
            return None
        for lang in ("ja", "en"):
            for hit in matcher.find(name, lang):
                if hit.start == 0 and hit.end == len(name):
                    return hit.concept_id
        return None

    def term_view_picker(self):
        which = combo(list(TERM_VIEWS), self.translate_term_view)
        which.setAccessibleName("Termbase view")
        which.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_term_view(which.currentData()))
        )
        return which

    def set_term_view(self, view):
        self.translate_term_view = view
        self.refresh_page()

    def show_translate_characters(self, project):
        wb = self.workbench()
        new = button("New character…", lambda: self.open_profile(project["id"], name=""), "user-plus", True)
        self.library_header(self.term_view_picker(), None, new)
        profiles = {p["id"]: p for p in wb.list_profiles(project["id"])}
        speakers = wb.speakers(project["id"])
        listed = [(s["speaker"], s["lines"], profiles.get(s["profile_id"])) for s in speakers]
        named = {s["profile_id"] for s in speakers if s["profile_id"]}
        listed += [(p["name"], 0, p) for pid, p in profiles.items() if pid not in named]
        about = label(
            "Speakers found in the project's lines and the characters you described. A profile says how "
            "someone talks; the editor shows it with their lines and the local AI follows it.",
            "muted",
        )
        about.setWordWrap(True)
        self.work_layout.addWidget(about)
        listing = table(("Character", "Lines", "Calls themself", "Register", "Pronouns", "Voice"), 5)
        listing.setAccessibleName("Characters")
        listing.setSelectionMode(QAbstractItemView.SingleSelection)
        colours = speaker_colours(list(profiles.values()), [name for name, _n, _p in listed])
        for name, count, profile in listed:
            profile = profile or {}
            item = QTreeWidgetItem(
                [
                    name, str(count), profile.get("first_person") or "", profile.get("register") or "",
                    profile.get("pronouns") or "", profile.get("voice") or ("" if profile else "Not described yet"),
                ]
            )  # fmt: skip
            item.setForeground(0, QBrush(QColor(colours[name])))
            item.setData(0, Qt.UserRole, (name, profile.get("id")))
            listing.addTopLevelItem(item)
        listing.itemDoubleClicked.connect(lambda item, _c: self.open_character(project["id"], item))
        fit_rows(listing, max(6, min(len(listed), 18)))
        listing.setMaximumHeight(16777215)
        self.work_layout.addWidget(listing, 1)

        def chosen():
            return listing.currentItem()

        self.work_layout.addWidget(
            row(
                button(
                    "Describe…",
                    lambda: chosen() and self.open_character(project["id"], chosen()),
                    "user-edit",
                ),
                button("Delete profile…", lambda: chosen() and self.delete_character(chosen()), "trash"),
                None,
            )
        )

    def open_character(self, project_id, item):
        name, profile_id = item.data(0, Qt.UserRole)
        self.open_profile(project_id, name=name, profile_id=profile_id)

    def delete_character(self, item):
        name, profile_id = item.data(0, Qt.UserRole)
        if profile_id is None or not confirm(
            self, "Delete profile", "Delete %s's profile?" % name, "Their lines stay as they are.", "Delete"
        ):
            return
        try:
            self.workbench().delete_profile(profile_id)
        except TranslateError as exc:
            error(self, exc)
            return
        self.refresh_page()


__all__ = ["BREAK_TOKENS", "MODES", "TranslateModes", "speaker_colours"]
