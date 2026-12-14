"""Translate page, Editor tab (D-130, D-134): a document's lines and the line being worked on.

The grid lists the open document's lines with a filter and search; the panel beside it shows the
chosen line's source, its target in an editor, what QA says about the text as it is typed, the
memory matches, terms, the machine's suggestion, waiting proposals, questions and history.
Ctrl+Enter approves and moves to the next line that needs work, Ctrl+S keeps a draft, Alt+Up and
Alt+Down move between lines. Text typed and not kept protects itself like every editor in
DayFrame (draft_reader / draft_save).
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
)

from ...translate.errors import ConflictError, TranslateError
from ..code_dialogs import confirm
from ..theme import icon
from ..views.segments import FLAG_NAMES, STATUS_NAMES, SegmentTable
from ..widgets import ask_text, button, combo, error, fit_combo_width, label, panel, row, scroll

# (key, name, flags, statuses) for the grid's filter.
LINE_FILTERS = (
    ("all", "All lines", None, None),
    (
        "work",
        "Needs work",
        ("needs_translation", "needs_review", "blocked", "source_changed", "stale", "partial"),
        None,
    ),
    ("untranslated", "Untranslated", ("needs_translation",), None),
    ("review", "Needs review", None, ("draft", "needs_review")),
    ("approved", "Approved", None, ("approved",)),
    ("blocked", "Blocked", ("blocked",), None),
    ("questions", "Open questions", ("query_open",), None),
)
MAX_ROWS = 5000
CHECK_DELAY = 350


def needs_work(row):
    return row["status"] != "approved" or "blocked" in row["flags"]


class TranslateEditor:
    translate_line_filter = "all"
    translate_search = ""

    # Choosing what to show -----------------------------------------------------------------------

    def open_document(self, document_id):
        """Open a workbench document in the Editor tab."""
        if not self.leave_editor():
            return
        self.__dict__["translate_doc"] = document_id
        self.__dict__.pop("translate_segment", None)
        wb = self.workbench()
        if wb is not None:
            try:
                self.__dict__["translate_project"] = wb.get_document(document_id)["project_id"]
            except TranslateError:
                pass
        self.translate_tab = "Editor"
        if self.page != "Translate":
            self.navigate("Translate")
        else:
            self.refresh_page()

    def select_segment(self, segment_id):
        if segment_id == self.__dict__.get("translate_segment"):
            return
        if self.leave_editor():
            self.__dict__["translate_segment"] = segment_id
        self.refresh_page()

    def set_line_filter(self, which):
        if self.leave_editor():
            self.translate_line_filter = which
        self.refresh_page()

    def set_line_search(self, text):
        if self.leave_editor():
            self.translate_search = text.strip()
        self.refresh_page()

    def editor_document(self, wb):
        documents = wb.document_rows()
        chosen = self.__dict__.get("translate_doc")
        found = next((d for d in documents if d["id"] == chosen), None)
        if found is None and documents:
            found = documents[0]
            self.__dict__["translate_doc"] = found["id"]
        return documents, found

    def editor_rows(self, wb, doc):
        # The Scene view reads every line in order, whatever the filter.
        chosen = "all" if getattr(self, "translate_view", "lines") == "scene" else self.translate_line_filter
        _key, _name, flags, statuses = next(f for f in LINE_FILTERS if f[0] == chosen)
        return wb.rows(
            doc["project_id"], document_id=doc["id"], flags=flags, statuses=statuses,
            search=self.translate_search or None, limit=MAX_ROWS,
        )  # fmt: skip

    # The tab ---------------------------------------------------------------------------------

    def busy_lines(self, keys):
        """A line for each task named and each file being imported; busy_tick keeps them current."""
        keys = list(keys) + [k for k in self.translate_running if str(k).startswith("import:")]
        for key in keys:
            busy = label(self.translate_running[key], "muted")
            busy.setObjectName("translateBusy")
            busy.setProperty("busyKey", key)
            busy.setWordWrap(True)
            self.work_layout.addWidget(busy)

    def show_translate_editor(self):
        wb = self.workbench()
        documents, doc = self.editor_document(wb)
        if doc is None:
            hint = label(
                "No documents yet. Import a job's file on the Jobs tab, or bring a file in here.", "muted"
            )
            hint.setWordWrap(True)
            self.work_layout.addWidget(hint)
            self.work_layout.addWidget(
                row(button("Import a file…", self.import_document_file, "file-import"), None)
            )
            self.busy_lines([])
            self.work_layout.addStretch()
            return
        picker = combo([(d["id"], "%s · %s" % (d["name"], d["project"])) for d in documents], doc["id"])
        picker.setAccessibleName("Document")
        fit_combo_width(picker)
        picker.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.open_document(picker.currentData()))
        )
        which = combo([(k, n) for k, n, _f, _s in LINE_FILTERS], self.translate_line_filter)
        which.setAccessibleName("Show lines")
        fit_combo_width(which)
        which.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_line_filter(which.currentData()))
        )
        search = QLineEdit(self.translate_search)
        search.setPlaceholderText("Find in source or target")
        search.setAccessibleName("Find lines")
        search.setClearButtonEnabled(True)
        search.returnPressed.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_line_search(search.text()))
        )
        more = button("Document", None, "ellipsis-h")
        menu = QMenu(more)
        menu.addAction(icon("magic"), "Fill again from memory, terms and rules", self.fill_document)
        menu.addAction(icon("spell-check"), "Run QA", self.qa_document)
        if wb.fit_format(doc["id"]):
            menu.addAction(icon("expand"), "Fit to layout…", lambda: self.open_fit(doc["id"]))
        menu.addSeparator()
        menu.addAction(icon("file-export"), "Export a copy…", lambda: self.export_document_file(doc["id"]))
        menu.addAction(icon("table"), "Export a review sheet…", lambda: self.export_review_file(doc))
        menu.addAction(icon("file-import"), "Import a review sheet…", self.import_review_file)
        menu.addSeparator()
        menu.addAction(icon("file-import"), "Import another file…", self.import_document_file)
        menu.addAction(icon("trash"), "Delete this document…", lambda: self.delete_document(doc))
        more.setMenu(menu)
        scene = getattr(self, "translate_view", "lines") == "scene"
        if scene:
            which.setEnabled(False)
            which.setToolTip("The Scene view shows every line of the scene")
        controls = [picker, which, search]
        if hasattr(self, "view_picker"):
            controls.append(self.view_picker())
        controls.append(None)
        draft = self.draft_document_button(doc) if hasattr(self, "draft_document_button") else None
        if draft is not None:
            controls.append(draft)
        controls.append(more)
        self.work_layout.addWidget(row(*controls))
        progress = label(
            "%d lines · %d translated · %d approved (%d%%) · %d need work"
            % (doc["lines"], doc["translated"], doc["approved"], doc["percent_approved"], doc["needs_work"]),
            "muted",
        )
        progress.setAccessibleName("Document progress")
        self.work_layout.addWidget(progress)
        key = next(
            (
                k
                for k in (self.draft_key(doc["id"]), "document:%s" % doc["id"])
                if k in self.translate_running
            ),
            None,
        )
        self.busy_lines([key] if key is not None else [])
        rows = self.editor_rows(wb, doc)
        current = self.__dict__.get("translate_segment")
        if current not in {r["id"] for r in rows}:
            current = rows[0]["id"] if rows else None
            self.__dict__["translate_segment"] = current
        self.translate_rows = rows
        split = QSplitter()
        split.setChildrenCollapsible(False)
        if scene:
            self.segment_table = None
            split.addWidget(self.scene_panel(wb, doc, current))
        else:
            self.segment_table = SegmentTable(self, rows, current)
            self.segment_table.setMinimumWidth(380)
            split.addWidget(self.segment_table)
        split.addWidget(self.line_panel(wb, current))
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([640, 460])
        self.work_layout.addWidget(split, 1)

    # The line panel ------------------------------------------------------------------------------

    def line_panel(self, wb, segment_id):
        self.__dict__.pop("_mode", None)  # the last line's mode widgets are gone with its panel
        box, bl = panel("Line")
        box.setMinimumWidth(360)
        if segment_id is None:
            bl.addWidget(label("No lines match.", "muted"))
            bl.addStretch()
            return box
        try:
            bundle = wb.bundle(segment_id)
        except TranslateError as exc:
            bl.addWidget(label(str(exc), "warning"))
            return box
        seg, t = bundle["segment"], bundle["translation"]
        context = bundle["context"]
        facts = [seg["key"]]
        if context.get("speaker"):
            facts.append(context["speaker"])
        if context.get("class"):
            facts.append(context["class"].replace("_", " "))
        status = STATUS_NAMES.get(t["status"] if t else None, "")
        if t:
            status += " · " + t["origin"].replace("_", " ")
            if t["confidence"] is not None:
                status += " · %d%%" % t["confidence"]
        facts.append(status)
        heading = label(" · ".join(f for f in facts if f), "muted")
        heading.setWordWrap(True)
        bl.addWidget(heading)
        speaker = self.speaker_note(bundle) if hasattr(self, "speaker_note") else None
        if speaker is not None:
            bl.addWidget(speaker)
        flags = [
            FLAG_NAMES.get(f["flag"], f["flag"]) + (": " + f["reason"] if f.get("reason") else "")
            for f in bundle["flags"]
        ]
        if flags:
            note = label(" · ".join(flags), "warning")
            note.setWordWrap(True)
            bl.addWidget(note)
        for neighbour in [n for n in bundle["neighbours"] if n["offset"] == -1]:
            before = label("Before: " + (neighbour["source"] or ""), "muted")
            before.setWordWrap(True)
            bl.addWidget(before)
        source = QPlainTextEdit(seg["source"])
        source.setReadOnly(True)
        source.setAccessibleName("Source")
        source.setMaximumHeight(110)
        bl.addWidget(source)
        for neighbour in [n for n in bundle["neighbours"] if n["offset"] == 1]:
            after = label("After: " + (neighbour["source"] or ""), "muted")
            after.setWordWrap(True)
            bl.addWidget(after)
        stored = t["target"] if t else ""
        target = QPlainTextEdit(stored)
        target.setAccessibleName("Translation")
        target.setPlaceholderText(
            "Type the translation. Ctrl+Enter approves and moves on; Ctrl+S keeps a draft."
        )
        target.setMinimumHeight(90)
        target.setMaximumHeight(160)
        modes = hasattr(self, "mode_bar")
        if modes:
            bl.addWidget(self.mode_bar(box, bundle, target))
        bl.addWidget(target)
        self.line_editor = target
        if modes:
            bl.addWidget(self.mode_holder())
        checks = label("", "muted")
        checks.setWordWrap(True)
        checks.setAccessibleName("Checks")
        bl.addWidget(checks)
        preview = self.line_preview(bundle) if hasattr(self, "line_preview") else None
        if preview is not None:
            bl.addWidget(preview)
        revision = bundle["base_revision"]
        approve = button("Approve", lambda: self.approve_line(segment_id, revision), "check", True)
        approve.setToolTip("Approve and go to the next line that needs work (Ctrl+Enter)")
        keep = button("Keep draft", lambda: self.keep_line(segment_id, revision), "save")
        keep.setToolTip("Keep the text without approving it (Ctrl+S)")
        copy = button("", lambda: target.setPlainText(seg["source"]), "copy")
        copy.setToolTip("Copy the source into the translation")
        copy.setAccessibleName("Copy source")
        previous = button("", lambda: self.step_line(-1), "arrow-up")
        previous.setToolTip("Previous line (Alt+Up)")
        previous.setAccessibleName("Previous line")
        following = button("", lambda: self.step_line(1), "arrow-down")
        following.setToolTip("Next line (Alt+Down)")
        following.setAccessibleName("Next line")
        line_menu = button("", None, "ellipsis-h")
        line_menu.setAccessibleName("More for this line")
        menu = QMenu(line_menu)
        menu.addAction(icon("history"), "History…", lambda: self.line_history(segment_id))
        menu.addAction(
            icon("question-circle"), "Ask a question about this line…", lambda: self.ask_line(segment_id)
        )
        if t and t["status"] != "blocked":
            menu.addAction(icon("ban"), "Block this line", lambda: self.block_line(segment_id, revision))
        line_menu.setMenu(menu)
        bl.addWidget(row(approve, keep, copy, None, previous, following, line_menu))
        for shortcut, action in (
            ("Ctrl+Return", lambda: self.approve_line(segment_id, revision)),
            ("Ctrl+Enter", lambda: self.approve_line(segment_id, revision)),
            ("Ctrl+S", lambda: self.keep_line(segment_id, revision)),
            ("Alt+Up", lambda: self.step_line(-1)),
            ("Alt+Down", lambda: self.step_line(1)),
        ):
            key = QShortcut(QKeySequence(shortcut), box)
            key.setContext(Qt.WidgetWithChildrenShortcut)
            key.activated.connect(action)
        self.suggestions(bl, bundle, target)
        timer = QTimer(box)
        timer.setSingleShot(True)
        timer.setInterval(CHECK_DELAY)
        timer.timeout.connect(lambda: self.check_line(segment_id, target, checks))
        target.textChanged.connect(timer.start)
        self.check_line(segment_id, target, checks)
        self.draft_reader = lambda: target.toPlainText() != stored and bool(target.toPlainText().strip())
        self.draft_save = lambda: self.keep_line(segment_id, revision, refresh=False)
        bl.addStretch()
        QTimer.singleShot(0, target.setFocus)
        return scroll(box)

    def suggestions(self, bl, bundle, target):
        def use(text):
            target.setPlainText(text)
            target.setFocus()

        proposals = bundle["proposals"]
        if proposals:
            bl.addWidget(label("Waiting proposals", "section"))
            for p in proposals:
                text = (p["payload"] or {}).get("target", "")
                note = label("%s · %s" % (p["author"], text), "muted")
                note.setWordWrap(True)
                bl.addWidget(note)
                bl.addWidget(
                    row(
                        button("Accept", lambda _=False, i=p["id"]: self.accept_proposal(i), "check"),
                        button("Edit", lambda _=False, x=text: use(x), "edit"),
                        button("Reject", lambda _=False, i=p["id"]: self.reject_proposal(i), "times"),
                        None,
                    )
                )
        machine = bundle["machine"]
        if machine.get("target") and machine["target"] != (bundle["translation"] or {}).get("target"):
            bl.addWidget(label("Suggestion", "section"))
            text = machine["target"]
            note = label(
                "%s (%s, %d%%)" % (text, machine["origin"].replace("_", " "), machine["confidence"] or 0),
                "muted",
            )
            note.setWordWrap(True)
            bl.addWidget(note)
            bl.addWidget(row(button("Use", lambda: use(text), "level-down-alt"), None))
        if bundle["tm"]:
            bl.addWidget(label("Memory", "section"))
            matches = QListWidget()
            matches.setAccessibleName("Memory matches")
            matches.setMaximumHeight(120)
            for m in bundle["tm"][:8]:
                item = QListWidgetItem("%d%%  %s  →  %s" % (round(m["similarity"]), m["source"], m["target"]))
                item.setToolTip("%s\n%s\n(%s)" % (m["source"], m["target"], m["origin"]))
                item.setData(Qt.UserRole, m["target"])
                matches.addItem(item)
            matches.itemDoubleClicked.connect(lambda item: use(item.data(Qt.UserRole)))
            bl.addWidget(matches)
            bl.addWidget(label("Double-click a match to use it.", "muted"))
        terms = [g for g in bundle["glossary"] if g.get("target") or g.get("dnt")]
        if terms:
            bl.addWidget(label("Terms", "section"))
            chips = []
            for g in terms[:12]:
                wanted = g["text"] if g.get("dnt") else g["target"]
                chip = button(
                    "%s → %s" % (g["text"], wanted), lambda _=False, w=wanted: target.insertPlainText(w), None
                )
                tip = "Insert “%s”" % wanted
                if g.get("forbidden"):
                    tip += ". Not: " + ", ".join(g["forbidden"])
                if g.get("notes"):
                    tip += "\n" + g["notes"]
                chip.setToolTip(tip)
                chips.append(chip)
            for start in range(0, len(chips), 3):
                bl.addWidget(row(*chips[start : start + 3], None))
        queries = [q for q in bundle["queries"] if q["status"] != "closed"]
        if queries:
            bl.addWidget(label("Questions", "section"))
            for q in queries:
                text = q["question"] + ("\n→ " + q["answer"] if q.get("answer") else "")
                note = label(text, "muted")
                note.setWordWrap(True)
                bl.addWidget(note)
                bl.addWidget(
                    row(
                        button("Answer…", lambda _=False, i=q["id"]: self.answer_line_question(i), "reply"),
                        button("Close", lambda _=False, i=q["id"]: self.close_line_question(i), "check"),
                        None,
                    )
                )

    def check_line(self, segment_id, target, checks):
        wb = self.workbench()
        text = target.toPlainText()
        follow = getattr(self, "update_mode", None)
        if follow is not None:
            follow(text)
        if wb is None or not text.strip():
            checks.setText("")
            return
        try:
            result = wb.check(segment_id, text)
        except TranslateError as exc:
            checks.setText(str(exc))
            return
        parts = ["%d%% · %s" % (result["confidence"].score, result["confidence"].band.replace("_", " "))]
        for issue in result["issues"][:6]:
            parts.append("%s: %s" % (issue.severity, issue.message))
        checks.setText(" · ".join(parts))
        checks.setProperty("kind", "warning" if result["issues"] else "muted")
        checks.style().unpolish(checks)
        checks.style().polish(checks)
        update = getattr(self, "update_preview", None)
        if update is not None:
            update(text)

    # Working on a line ---------------------------------------------------------------------------

    def next_line(self, segment_id, step=1, only_work=False):
        rows = getattr(self, "translate_rows", [])
        ids = [r["id"] for r in rows]
        if segment_id not in ids:
            return None
        start = ids.index(segment_id)
        for offset in range(1, len(rows)):
            index = start + offset * step
            if not 0 <= index < len(rows):
                return None
            if not only_work or needs_work(rows[index]):
                return rows[index]["id"]
        return None

    def step_line(self, step):
        current = self.__dict__.get("translate_segment")
        following = self.next_line(current, step)
        if following is not None:
            self.select_segment(following)

    def write_line(self, action):
        """Run a workbench write for the open line; reports a conflict in plain words."""
        try:
            return action()
        except ConflictError:
            error(
                self, "This line changed since it was opened (another window or a proposal). It will reload."
            )
            self.draft_reader = None
            self.refresh_page()
        except TranslateError as exc:
            error(self, exc)
        return None

    def approve_line(self, segment_id, revision):
        wb = self.workbench()
        text = self.line_editor.toPlainText()
        if not text.strip():
            self.toast.setText("Type the translation first.")
            return
        done = self.write_line(lambda: wb.approve(segment_id, base_revision=revision, target=text))
        if done is None:
            return
        self.draft_reader = None
        following = self.next_line(segment_id, 1, only_work=True)
        if following is not None:
            self.__dict__["translate_segment"] = following
        self.note_document_progress(self.__dict__.get("translate_doc"))
        self.toast.setText("Approved")
        self.refresh_page()

    def keep_line(self, segment_id, revision, refresh=True):
        wb = self.workbench()
        text = self.line_editor.toPlainText()
        if not text.strip():
            return False
        done = self.write_line(
            lambda: wb.set_target(segment_id, text, base_revision=revision, origin="human", status="draft")
        )
        if done is None:
            return False
        self.draft_reader = None
        self.toast.setText("Draft kept")
        if refresh:
            self.refresh_page()
        return True

    def block_line(self, segment_id, revision):
        wb = self.workbench()
        if self.write_line(lambda: wb.set_status(segment_id, "blocked", base_revision=revision)) is not None:
            self.refresh_page()

    def line_history(self, segment_id):
        wb = self.workbench()
        history = wb.history(segment_id)
        if not history:
            self.toast.setText("This line has no history yet.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("History")
        dialog.resize(560, 380)
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        listing.setAccessibleName("Revisions")
        for r in reversed(history):
            item = QListWidgetItem(
                "%d · %s · %s · %s\n%s"
                % (r["revision"], str(r["created_at"])[:16], r["actor"], r["status"], r["target"])
            )
            item.setData(Qt.UserRole, r["revision"])
            listing.addItem(item)
        layout.addWidget(listing, 1)
        current = wb.translation(segment_id)

        def restore():
            item = listing.currentItem()
            if item is None:
                return
            if (
                self.write_line(
                    lambda: wb.restore_revision(
                        segment_id, item.data(Qt.UserRole), base_revision=current["revision"]
                    )
                )
                is not None
            ):
                dialog.accept()
                self.draft_reader = None
                self.refresh_page()

        layout.addWidget(row(None, button("Restore this version", restore, "undo", True)))
        dialog.exec()

    def ask_line(self, segment_id):
        question = ask_text(self, "Ask about this line", "What do you need to know? It stays with the line.")
        if (
            question
            and self.write_line(lambda: self.workbench().raise_query(segment_id, question)) is not None
        ):
            self.refresh_page()

    def answer_line_question(self, query_id):
        answer = ask_text(self, "Answer", "The answer to the question:")
        if answer and self.write_line(lambda: self.workbench().answer_query(query_id, answer)) is not None:
            self.refresh_page()

    def close_line_question(self, query_id):
        if self.write_line(lambda: self.workbench().close_query(query_id)) is not None:
            self.refresh_page()

    # The document --------------------------------------------------------------------------------

    def current_document(self):
        wb = self.workbench()
        doc_id = self.__dict__.get("translate_doc")
        if wb is None or doc_id is None:
            return None
        try:
            return wb.get_document(doc_id)
        except TranslateError:
            return None

    def document_task(self, text, work, done):
        """A slow task on the open document (fill, QA, import), one at a time."""
        key = "document:%s" % self.__dict__.get("translate_doc")
        self.workbench_task(key, text, lambda: (work, done))

    def fill_document(self):
        doc = self.current_document()
        if doc is None or not self.leave_editor():
            return

        def done(run):
            applied = int((run.get("summary") or {}).get("applied", 0))
            self.note_document_progress(doc["id"])
            self.toast.setText(
                "Filled %d line%s from memory, terms and rules." % (applied, "" if applied == 1 else "s")
            )

        self.document_task("Filling…", lambda wb: wb.run_fill(doc["project_id"], document_id=doc["id"]), done)

    def qa_document(self):
        doc = self.current_document()
        if doc is None or not self.leave_editor():
            return

        def done(report):
            serious = sum(
                1 for r in report if any(i["severity"] in ("blocker", "error") for i in r["issues"])
            )
            job = self.job_for_document(doc["id"])
            if job is not None:
                self.save_progress(job["id"], {"qa_issues": len(report)})
            self.translate_line_filter = "all"
            self.toast.setText(
                "QA found no issues."
                if not report
                else "QA: %d lines with issues, %d serious." % (len(report), serious)
            )

        self.document_task(
            "Running QA…", lambda wb: wb.qa_report(doc["project_id"], document_id=doc["id"]), done
        )

    def import_document_file(self):
        wb = self.workbench()
        project = self.workbench_project()
        if project is None:
            name = ask_text(self, "New translation project", "A name for the project the file goes into:")
            if not name:
                return
            direction = "ja>en"
            try:
                project = wb.create_project(name, direction=direction)
            except TranslateError as exc:
                error(self, exc)
                return
        from .translate import FILE_FILTER, import_notes

        path, _ = QFileDialog.getOpenFileName(self, "Import a file into " + project["name"], "", FILE_FILTER)
        if not path:
            return
        key = "import:" + path
        scan = self.scan_setup(path, key)
        if scan is False:
            return
        profile = None
        if scan:
            modes = (
                ("auto", "Decide from the page"),
                ("document", "Document"),
                ("storyboard", "Storyboard, cut by cut"),
            )
            names = [name for _, name in modes]
            chosen, ok = QInputDialog.getItem(
                self,
                "Read with next-ocr",
                Path(path).name + " is read with next-ocr. Read it as:",
                names,
                0,
                False,
            )
            if not ok:
                self.scans_running.discard(key)
                return
            profile = {"ocr_mode": modes[names.index(chosen)][0]}

        def work(wb):
            data = Path(path).read_bytes()
            with scan["aside"] if scan else contextlib.nullcontext():
                summary = wb.import_bytes(
                    project["id"], data, Path(path).name, profile=profile, source_path=path,
                    progress=scan["say"] if scan else None,
                )  # fmt: skip
            wb.run_fill(project["id"], document_id=summary["document"]["id"])
            return summary

        def done(summary):
            self.__dict__["translate_doc"] = summary["document"]["id"]
            self.__dict__.pop("translate_segment", None)
            self.toast.setText(
                "Imported %s: %d added, %d changed"
                % (summary["document"]["name"], summary["added"], summary["changed"])
                + import_notes(summary.get("warnings"))
            )

        self.workbench_task(key, "Importing " + Path(path).name + "…", lambda: (work, done))

    def export_document_file(self, document_id):
        wb = self.workbench()
        try:
            content, name = wb.export_bytes(document_id)
        except TranslateError as exc:
            error(self, exc)
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export a copy", name)
        if path:
            from pathlib import Path

            Path(path).write_bytes(content)
            self.toast.setText("Exported " + Path(path).name)

    def export_review_file(self, doc):
        wb = self.workbench()
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export a review sheet",
            doc["name"].rsplit(".", 1)[0] + " review.xlsx",
            "Excel workbook (*.xlsx)",
        )
        if not path:
            return
        try:
            wb.export_review_file(doc["project_id"], path, document_id=doc["id"])
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Review sheet saved. Fill in Target, Approve and Comment, then import it.")

    def import_review_file(self):
        wb = self.workbench()
        if wb is None or not self.leave_editor():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import a review sheet", "", "Excel workbook (*.xlsx)")
        if not path:
            return
        from pathlib import Path

        try:
            result = wb.import_review_sheet(Path(path).read_bytes())
        except TranslateError as exc:
            error(self, exc)
            return
        parts = ["%d updated" % len(result["updated"]), "%d approved" % len(result["approved"])]
        if result["conflicts"]:
            parts.append(
                "%d changed here since the sheet was made (left as they are)" % len(result["conflicts"])
            )
        if result["errors"]:
            parts.append("%d rows could not be read" % len(result["errors"]))
        self.note_document_progress(self.__dict__.get("translate_doc"))
        self.toast.setText("Review sheet: " + ", ".join(parts) + ".")
        self.refresh_page()

    def delete_document(self, doc):
        if not confirm(
            self,
            "Delete document",
            "Delete %s with its lines, translations, history and questions? The memory it taught is "
            "deleted too. The translation database is backed up first; this cannot be undone here."
            % doc["name"],
            action="Delete",
        ):
            return
        wb = self.workbench()
        try:
            report = wb.delete_document(doc["id"])
        except TranslateError as exc:
            error(self, exc)
            return
        job = self.job_for_document(doc["id"])
        if job is not None:
            details = {k: v for k, v in (job.get("details") or {}).items() if k not in ("locforge_document",)}
            self.save_tickets([{"id": job["id"], "details": details}], refresh=False, quiet=True)
        self.__dict__.pop("translate_doc", None)
        self.__dict__.pop("translate_segment", None)
        self.toast.setText("Deleted %s. Backup: %s" % (doc["name"], report["backup"]))
        self.refresh_page()
