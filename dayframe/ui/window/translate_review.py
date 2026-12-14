"""Translate page, review tabs (D-132): Proposals, Learn and Stats.

Proposals is the one inbox for everything that waits on the owner: the local AI's drafts and
term ideas, the learning loop's corrections and patterns, and suggestions from review. Only the
owner accepts or rejects (the workbench refuses AI actors). Learn runs the learning loop and
reviews term candidates; Stats shows how the projects stand and how much each author's work is
kept.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHeaderView, QPlainTextEdit, QSplitter, QTreeWidget, QTreeWidgetItem

from ...translate.errors import TranslateError
from ..code_dialogs import confirm
from ..widgets import ask_text, button, combo, error, fit_combo_width, label, panel, row, scroll

KIND_NAMES = {
    "translation": "Translation",
    "term": "New term",
    "term_change": "Term change",
    "pattern_rule": "Rule",
    "substitution": "House style",
    "context": "Context",
}
KIND_FILTERS = (("", "Everything"),) + tuple(KIND_NAMES.items())


def author_name(author):
    kind, _, name = (author or "").partition(":")
    if kind in ("ai", "claude"):
        return "Local AI (%s)" % name if kind == "ai" else "Claude (%s)" % name
    if kind == "system":
        return {"learner": "Learning loop"}.get(name, name)
    return name or author


def proposal_text(p):
    """What a proposal suggests, in one line."""
    payload = p["payload"] or {}
    kind = p["kind"]
    if kind == "translation":
        return payload.get("target", "")
    if kind == "term":
        return "%s → %s" % (payload.get("ja", ""), payload.get("en", ""))
    if kind == "term_change":
        forbidden = payload.get("forbidden")
        return ("Mark “%s” as not to use" % forbidden) if forbidden else "Change a term's forms"
    if kind == "pattern_rule":
        return "%s → %s" % (payload.get("source_regex", ""), payload.get("target_template", ""))
    if kind == "substitution":
        return "“%s” → “%s”" % (payload.get("find", ""), payload.get("replace", ""))
    if kind == "context":
        return ", ".join("%s: %s" % (k, v) for k, v in sorted(payload.items()) if v not in (None, ""))
    return str(payload)


def table(columns, stretch=1):
    view = QTreeWidget()
    view.setColumnCount(len(columns))
    view.setHeaderLabels(columns)
    view.setRootIsDecorated(False)
    view.setUniformRowHeights(True)
    view.setAlternatingRowColors(True)
    header = view.header()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.Stretch)
    return view


class TranslateReview:
    translate_proposal_kind = ""

    # Proposals -----------------------------------------------------------------------------------

    def show_translate_proposals(self):
        wb = self.workbench()
        project = self.workbench_project()
        if project is None:
            self.work_layout.addWidget(label("No translation projects yet.", "muted"))
            self.work_layout.addStretch()
            return
        which = combo(list(KIND_FILTERS), self.translate_proposal_kind)
        which.setAccessibleName("Show proposals")
        fit_combo_width(which)
        which.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_proposal_kind(which.currentData()))
        )
        proposals = wb.list_proposals(project["id"], kind=self.translate_proposal_kind or None, limit=1000)
        accept_all = button(
            "Accept clean drafts…", lambda: self.accept_clean_drafts(project["id"]), "check-double"
        )
        accept_all.setToolTip(
            "Accept the waiting translations that have no QA issues and 80% confidence or more"
        )
        accept_all.setEnabled(any(p["kind"] == "translation" for p in proposals))
        self.work_layout.addWidget(
            row(label("Project", "muted"), self.project_picker(), which, None, accept_all)
        )
        if not proposals:
            hint = label(
                "Nothing waits for you. Drafts from the local AI, terms it suggests and what the learning "
                "loop finds arrive here, and nothing is used until you accept it.",
                "muted",
            )
            hint.setWordWrap(True)
            self.work_layout.addWidget(hint)
            self.work_layout.addStretch()
            return
        listing = table(("Kind", "About", "Proposal", "Author", "Confidence"), 2)
        listing.setAccessibleName("Proposals")
        chosen = self.__dict__.get("translate_proposal")
        current = None
        sources = {}
        for p in proposals:
            about = ""
            if p["kind"] == "translation" and p["entity_id"]:
                if p["entity_id"] not in sources:
                    try:
                        sources[p["entity_id"]] = wb.get_segment(p["entity_id"])["source_raw"]
                    except TranslateError:
                        sources[p["entity_id"]] = ""
                about = sources[p["entity_id"]]
            item = QTreeWidgetItem(
                [
                    KIND_NAMES.get(p["kind"], p["kind"]),
                    " ".join(about.split())[:80],
                    " ".join(proposal_text(p).split())[:120],
                    author_name(p["author"]),
                    "" if p["confidence"] is None else "%d%%" % p["confidence"],
                ]
            )
            item.setData(0, Qt.UserRole, p["id"])
            item.setToolTip(2, proposal_text(p))
            listing.addTopLevelItem(item)
            if p["id"] == chosen:
                current = item
        if current is None:
            current = listing.topLevelItem(0)
            self.__dict__["translate_proposal"] = current.data(0, Qt.UserRole)
        listing.setCurrentItem(current)
        listing.currentItemChanged.connect(
            lambda item, _p: item is not None
            and QTimer.singleShot(0, lambda i=item.data(0, Qt.UserRole): self.select_proposal(i))
        )
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.addWidget(listing)
        split.addWidget(self.proposal_panel(wb, current.data(0, Qt.UserRole)))
        split.setSizes([640, 420])
        self.work_layout.addWidget(split, 1)

    def set_proposal_kind(self, kind):
        self.translate_proposal_kind = kind or ""
        self.refresh_page()

    def select_proposal(self, proposal_id):
        if proposal_id != self.__dict__.get("translate_proposal") and self.leave_editor():
            self.__dict__["translate_proposal"] = proposal_id
            self.refresh_page()

    def proposal_panel(self, wb, proposal_id):
        box, bl = panel("Proposal")
        try:
            p = wb.get_proposal(proposal_id)
        except TranslateError as exc:
            bl.addWidget(label(str(exc), "warning"))
            return box
        facts = [KIND_NAMES.get(p["kind"], p["kind"]), author_name(p["author"]), str(p["created_at"])[:16]]
        if p["confidence"] is not None:
            facts.append("%d%% confidence" % p["confidence"])
        bl.addWidget(label(" · ".join(facts), "muted"))
        editor = None
        if p["kind"] == "translation" and p["entity_id"]:
            try:
                seg = wb.get_segment(p["entity_id"])
                current = wb.translation(p["entity_id"])
            except TranslateError:
                seg, current = None, None
            if seg is not None:
                bl.addWidget(label("Source", "section"))
                source = label(seg["source_raw"])
                source.setWordWrap(True)
                source.setTextInteractionFlags(Qt.TextSelectableByMouse)
                bl.addWidget(source)
                if current and current.get("target"):
                    bl.addWidget(label("Now", "section"))
                    now = label(current["target"], "muted")
                    now.setWordWrap(True)
                    bl.addWidget(now)
            bl.addWidget(label("Proposed", "section"))
            editor = QPlainTextEdit((p["payload"] or {}).get("target", ""))
            editor.setAccessibleName("Proposed translation")
            editor.setMaximumHeight(140)
            bl.addWidget(editor)
            issues = (p["qa"] or {}).get("issues") or []
            if issues:
                note = label(
                    " · ".join("%s: %s" % (i["severity"], i["message"]) for i in issues[:6]), "warning"
                )
                note.setWordWrap(True)
                bl.addWidget(note)
            notes = (p["payload"] or {}).get("notes")
            if notes:
                hint = label("Note: " + notes, "muted")
                hint.setWordWrap(True)
                bl.addWidget(hint)
        else:
            text = label(proposal_text(p))
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            bl.addWidget(text)
            evidence = (p["payload"] or {}).get("evidence")
            if evidence:
                hint = label(
                    "Why: "
                    + (", ".join(map(str, evidence)) if isinstance(evidence, list) else str(evidence))[:400],
                    "muted",
                )
                hint.setWordWrap(True)
                bl.addWidget(hint)
        original = (p["payload"] or {}).get("target", "")

        def accept():
            edited = editor.toPlainText() if editor is not None else None
            self.accept_proposal(p["id"], edited if edited is not None and edited != original else None)

        accept_button = button("Accept", accept, "check", True)
        accept_button.setToolTip("Use it (with your edits, if you made any)")
        reject = button("Reject", lambda: self.reject_proposal(p["id"], ask=True), "times")
        buttons = [accept_button, reject, None]
        if p["kind"] == "translation" and p["entity_id"]:
            buttons.append(button("Open the line", lambda: self.open_proposal_line(p), "edit"))
        bl.addWidget(row(*buttons))
        if editor is not None:
            self.draft_reader = lambda: editor.toPlainText() != original
            self.draft_save = lambda: (accept(), True)[1]
        bl.addStretch()
        return scroll(box)

    def accept_proposal(self, proposal_id, edited=None):
        wb = self.workbench()
        try:
            p = wb.get_proposal(proposal_id)
            wb.accept(proposal_id, edited=edited)
        except TranslateError as exc:
            error(self, exc)
            return
        self.draft_reader = None
        if p["kind"] == "translation" and p["entity_id"]:
            try:
                self.note_document_progress(wb.get_segment(p["entity_id"])["document_id"])
            except TranslateError:
                pass
        self.__dict__.pop("translate_proposal", None)
        self.toast.setText("Accepted" + (" with your edit" if edited else ""))
        self.refresh_page()

    def reject_proposal(self, proposal_id, ask=False):
        reason = None
        if ask:
            reason = ask_text(self, "Reject", "Why? (optional; the learning loop does not suggest it again)")
            if reason is None:
                return
        try:
            self.workbench().reject(proposal_id, reason=reason or None)
        except TranslateError as exc:
            error(self, exc)
            return
        self.draft_reader = None
        self.__dict__.pop("translate_proposal", None)
        self.toast.setText("Rejected")
        self.refresh_page()

    def open_proposal_line(self, p):
        wb = self.workbench()
        try:
            seg = wb.get_segment(p["entity_id"])
        except TranslateError as exc:
            error(self, exc)
            return
        self.open_document(seg["document_id"])
        self.__dict__["translate_segment"] = seg["id"]
        self.refresh_page()

    def accept_clean_drafts(self, project_id):
        if not confirm(
            self,
            "Accept clean drafts",
            "Accept every waiting translation with no QA issues and 80% confidence or more? Each one is "
            "approved and goes into the memory; you can still change the lines afterwards.",
            action="Accept",
        ):
            return
        try:
            result = self.workbench().accept_many(
                project_id, kind="translation", min_confidence=80, qa_clean=True
            )
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText(
            "Accepted %d; %d left for you to look at." % (len(result["accepted"]), len(result["skipped"]))
        )
        for doc_id in {d["id"] for d in self.workbench().document_rows(project_id)}:
            self.note_document_progress(doc_id)
        self.refresh_page()

    # Learn ---------------------------------------------------------------------------------------

    def show_translate_learn(self):
        wb = self.workbench()
        project = self.workbench_project()
        if project is None:
            self.work_layout.addWidget(label("No translation projects yet.", "muted"))
            self.work_layout.addStretch()
            return
        running = "learn" in self.translate_running
        learn = button("Run the learning loop", self.run_learning, "graduation-cap", True)
        learn.setEnabled(not running)
        learn.setToolTip(
            "Find terms that recur in the sources, corrections you keep making and line patterns your "
            "approved work follows. Everything found waits for you; nothing changes by itself."
        )
        self.work_layout.addWidget(row(label("Project", "muted"), self.project_picker(), None, learn))
        if running:
            self.work_layout.addWidget(label(self.translate_running["learn"], "muted"))
        about = label(
            "Corrections and patterns the loop finds go to Proposals. Terms that recur in the sources are "
            "listed here: give one a translation to add it to the project's glossary.",
            "muted",
        )
        about.setWordWrap(True)
        self.work_layout.addWidget(about)
        candidates = wb.term_candidates(project["id"], limit=300)
        if not candidates:
            self.work_layout.addWidget(label("No term candidates waiting.", "muted"))
            self.work_layout.addStretch()
            return
        listing = table(("Term", "Seen", "Score", "Suggested translation"), 3)
        listing.setAccessibleName("Term candidates")
        for c in candidates:
            item = QTreeWidgetItem(
                [c["text"], str(c["frequency"]), "%.2f" % c["score"], c["proposed_target"] or ""]
            )
            item.setData(0, Qt.UserRole, c["id"])
            examples = [
                k.get("left", "") + "【" + c["text"] + "】" + k.get("right", "")
                for k in (c["kwic"] or [])[:3]
            ]
            item.setToolTip(0, "\n".join(examples))
            listing.addTopLevelItem(item)
        listing.setCurrentItem(listing.topLevelItem(0))

        def chosen():
            item = listing.currentItem()
            return next((c for c in candidates if item and c["id"] == item.data(0, Qt.UserRole)), None)

        self.work_layout.addWidget(listing, 1)
        self.work_layout.addWidget(
            row(
                button("Add to the glossary…", lambda: self.accept_candidate(chosen()), "plus", True),
                button("Not a term", lambda: self.reject_candidate(chosen()), "times"),
                None,
            )
        )

    def run_learning(self):
        project = self.workbench_project()
        if project is None or "learn" in self.translate_running:
            return

        def done(result):
            found = result["candidates"]["new"]
            edits = len(result["edits"]["proposals"])
            patterns = len(result["patterns"]["proposals"])
            self.toast.setText(
                "Learning loop: %d new term candidates, %d corrections and %d patterns to review."
                % (found, edits, patterns)
            )

        self.workbench_task(
            "learn", "Learning from the project's lines…", lambda: (lambda wb: wb.learn(project["id"]), done)
        )

    def accept_candidate(self, candidate):
        if candidate is None:
            return
        target = ask_text(
            self,
            "Add to the glossary",
            "Translation of “%s”:" % candidate["text"],
            candidate["proposed_target"] or "",
        )
        if not target:
            return
        try:
            self.workbench().accept_candidate(candidate["id"], target=target)
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Added “%s” to the glossary" % candidate["text"])
        self.refresh_page()

    def reject_candidate(self, candidate):
        if candidate is None:
            return
        try:
            self.workbench().reject_candidate(candidate["id"])
        except TranslateError as exc:
            error(self, exc)
            return
        self.refresh_page()

    # Stats ---------------------------------------------------------------------------------------

    def show_translate_stats(self):
        wb = self.workbench()
        projects = wb.project_rows()
        listing = table(
            ("Project", "Documents", "Lines", "Translated", "Approved", "Need work", "Proposals", "State"), 0
        )
        listing.setAccessibleName("Projects")
        for p in projects:
            item = QTreeWidgetItem(
                [
                    p["name"], str(p["documents"]), str(p["lines"]), str(p["translated"]),
                    "%d%%" % p["percent_approved"], str(p["needs_work"]), str(p["proposals"]), p["status_label"],
                ]
            )  # fmt: skip
            listing.addTopLevelItem(item)
        listing.setMaximumHeight(170)
        self.work_layout.addWidget(label("Projects", "section"))
        self.work_layout.addWidget(listing)
        project = self.workbench_project()
        if project is None:
            self.work_layout.addStretch()
            return
        self.work_layout.addWidget(row(label("Project", "muted"), self.project_picker(), None))
        try:
            progress = wb.progress(project["id"])
        except TranslateError as exc:
            self.work_layout.addWidget(label(str(exc), "warning"))
            return
        summary = label(
            "%d lines · %d translated · %d approved · %d%% filled by memory, terms and rules · %d%% drafted by AI · "
            "%d terms · %d memory units"
            % (
                progress["segments"], progress["translated"], progress["approved"],
                round(100 * progress["auto_filled_share"]), round(100 * progress["ai_share"]),
                progress["glossary_concepts"], progress["tm_units"],
            ),
            "muted",
        )  # fmt: skip
        summary.setWordWrap(True)
        self.work_layout.addWidget(summary)
        trust = table(("Author", "Accepted", "After your edit", "Rejected", "Waiting", "Kept as written"), 0)
        trust.setAccessibleName("Trust")
        for author, t in progress["trust"].items():
            kept = "" if t["first_pass_rate"] is None else "%d%%" % round(100 * t["first_pass_rate"])
            trust.addTopLevelItem(
                QTreeWidgetItem(
                    [
                        author_name(author),
                        str(t["accepted"]),
                        str(t["accepted_after_edit"]),
                        str(t["rejected"]),
                        str(t["pending"]),
                        kept,
                    ]
                )
            )
        self.work_layout.addWidget(label("Proposals by author", "section"))
        self.work_layout.addWidget(trust)
        edits = table(("Filled by", "Edited", "Edit rate", "How much changed"), 0)
        edits.setAccessibleName("Edits")
        for origin, e in progress["edits_by_origin"].items():
            edits.addTopLevelItem(
                QTreeWidgetItem(
                    [
                        origin.replace("_", " "),
                        str(e["edits"]),
                        "%d%%" % round(100 * e["edit_rate"]),
                        "%d%%" % round(100 * e["avg_edit_distance"]),
                    ]
                )
            )
        self.work_layout.addWidget(label("Your corrections", "section"))
        self.work_layout.addWidget(edits, 1)
