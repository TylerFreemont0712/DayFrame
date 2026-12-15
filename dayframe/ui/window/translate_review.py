"""Translate page, review tabs (D-132): Proposals, Learn and Stats.

Proposals is the one inbox for everything that waits on the owner: the local AI's drafts and
term ideas, the learning loop's corrections and patterns, and suggestions from review. Only the
owner accepts or rejects (the workbench refuses AI actors). Learn runs the learning loop and
reviews term candidates; Stats shows how the projects stand and how much each author's work is
kept.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHeaderView,
    QPlainTextEdit,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...translate.errors import TranslateError
from ...translate.workbench.learning import LEARNER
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


ORIGIN_NAMES = {
    "passthrough": "Kept as it was (numbers, names)",
    "tm_exact": "Memory, the same line",
    "tm_exact_ctx": "Memory, the same line in the same place",
    "tm_repaired": "Memory, repaired",
    "tm_fuzzy": "Memory, a close match",
    "glossary_full": "Glossary",
    "pattern": "Rules",
}


def origin_name(origin):
    """Where a translation came from, for the learning views."""
    if origin in ORIGIN_NAMES:
        return ORIGIN_NAMES[origin]
    if ":" in (origin or ""):
        return author_name(origin)
    return (origin or "").replace("_", " ").capitalize()


def evidence_text(p):
    """Why the learning loop proposes something, in a sentence or two."""
    evidence = (p["payload"] or {}).get("evidence")
    payload = p["payload"] or {}
    if p["kind"] in ("substitution", "term_change") and isinstance(evidence, dict):
        count = len(evidence.get("segments") or []) or evidence.get("count") or 0
        return "You made this change in %d lines." % count if count else ""
    if p["kind"] == "pattern_rule":
        examples = payload.get("examples") or []
        if examples:
            return "Your approved lines follow it, for example: " + " / ".join(map(str, examples[:3]))
    if isinstance(evidence, (list, dict)):
        return ""
    return str(evidence or "")


def fit_rows(view, rows):
    """Size a table to show ``rows`` rows without scrolling."""
    height = view.header().sizeHint().height() + 2 * view.frameWidth() + 4
    height += max(1, rows) * max(view.sizeHintForRow(0), 20)
    view.setFixedHeight(height)


def week_label(day):
    import datetime as dt

    return dt.date.fromisoformat(day).strftime("%d %b").lstrip("0")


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
            why = evidence_text(p)
            if why:
                hint = label(why[:400], "muted")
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
        """The learning loop (D-132): what it found waiting for the owner, the terms that recur,
        whether the work is getting better week by week, which sources of translations get
        corrected, and what has been learned so far."""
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
            busy = label(self.translate_running["learn"], "muted")
            busy.setObjectName("translateBusy")
            busy.setProperty("busyKey", "learn")
            self.work_layout.addWidget(busy)
        about = label(
            "The loop also runs by itself when a job is marked delivered. Approving a line teaches the "
            "memory at once; corrections, recurring terms and patterns become proposals for you.",
            "muted",
        )
        about.setWordWrap(True)
        self.work_layout.addWidget(about)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self.learn_candidates(wb, project))
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        for part in (
            self.learn_waiting,
            self.learn_trend,
            self.learn_corrections,
            self.learned_so_far,
            self.learn_phrases,
        ):
            sl.addWidget(part(wb, project))
        sl.addStretch()
        split.addWidget(scroll(side))
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([540, 540])
        self.work_layout.addWidget(split, 1)

    def learn_candidates(self, wb, project):
        box, bl = panel("Terms that recur")
        candidates = wb.term_candidates(project["id"], limit=300)
        if not candidates:
            hint = label("No term candidates waiting. Run the loop to look for some.", "muted")
            hint.setWordWrap(True)
            bl.addWidget(hint)
            bl.addStretch()
            return box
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

        bl.addWidget(listing, 1)
        bl.addWidget(
            row(
                button("Add to the glossary…", lambda: self.accept_candidate(chosen()), "plus", True),
                button("Not a term", lambda: self.reject_candidate(chosen()), "times"),
                None,
            )
        )
        return box

    def learn_waiting(self, wb, project):
        box, bl = panel("Waiting for you")
        pending = [p for p in wb.list_proposals(project["id"], limit=1000) if p["author"] == LEARNER]
        counts = {}
        for p in pending:
            counts[p["kind"]] = counts.get(p["kind"], 0) + 1
        if not counts:
            bl.addWidget(label("Nothing the loop found is waiting.", "muted"))
            return box
        for kind, count in sorted(counts.items()):
            open_kind = button(
                "%s: %d" % (KIND_NAMES.get(kind, kind), count),
                lambda _=False, k=kind: self.review_learned(k),
                "inbox",
            )
            open_kind.setToolTip("Review them in Proposals")
            bl.addWidget(row(open_kind, None))
        return box

    def review_learned(self, kind):
        self.translate_proposal_kind = kind
        self.__dict__.pop("translate_proposal", None)
        self.set_translate_tab("Proposals")

    def learn_trend(self, wb, project):
        box, bl = panel("Getting better")
        weeks = wb.trend(project["id"], weeks=8)
        done = [w for w in weeks if w["approved"]]
        if not done:
            bl.addWidget(label("No lines approved in the last eight weeks.", "muted"))
            return box
        first, last = done[0], done[-1]
        summary = "%d%% of the lines approved in the week of %s were right as they were" % (
            round(100 * last["as_they_were"]), week_label(last["week"]),
        )  # fmt: skip
        if len(done) > 1:
            change = round(100 * (last["as_they_were"] - first["as_they_were"]))
            summary += ", %s %d points from the week of %s." % (
                "up" if change >= 0 else "down", abs(change), week_label(first["week"]),
            )  # fmt: skip
        else:
            summary += "."
        text = label(summary)
        text.setWordWrap(True)
        bl.addWidget(text)
        listing = table(("Week of", "Approved", "Corrected first", "Right as they were"), 0)
        listing.setAccessibleName("Weekly trend")
        for w in weeks:
            share = "" if w["as_they_were"] is None else "%d%%" % round(100 * w["as_they_were"])
            listing.addTopLevelItem(
                QTreeWidgetItem([week_label(w["week"]), str(w["approved"]), str(w["corrected"]), share])
            )
        fit_rows(listing, len(weeks))
        bl.addWidget(listing)
        return box

    def learn_corrections(self, wb, project):
        box, bl = panel("Corrections by source")
        edits = wb.progress(project["id"])["edits_by_origin"]
        if not edits:
            bl.addWidget(label("You have not corrected any lines yet.", "muted"))
            return box
        listing = table(("Where the text came from", "Corrected", "Of its lines", "Average change"), 0)
        listing.setAccessibleName("Corrections by source")
        for origin, e in sorted(edits.items(), key=lambda kv: -kv[1]["edits"]):
            listing.addTopLevelItem(
                QTreeWidgetItem(
                    [
                        origin_name(origin), str(e["edits"]), "%d%%" % round(100 * e["edit_rate"]),
                        "%d%%" % round(100 * e["avg_edit_distance"]),
                    ]
                )
            )  # fmt: skip
        fit_rows(listing, len(edits))
        bl.addWidget(listing)
        return box

    def learned_so_far(self, wb, project):
        box, bl = panel("Learned so far")
        learned = wb.learned(project["id"], limit=50)
        if not learned:
            bl.addWidget(label("Nothing yet: what you accept from the loop is listed here.", "muted"))
            return box
        listing = table(("Kind", "What", "Accepted"), 1)
        listing.setAccessibleName("Learned so far")
        for p in learned:
            when = str(p["reviewed_at"] or p["created_at"])[:10]
            listing.addTopLevelItem(
                QTreeWidgetItem([KIND_NAMES.get(p["kind"], p["kind"]), proposal_text(p), when])
            )
        fit_rows(listing, min(len(learned), 12))
        bl.addWidget(listing)
        return box

    def learn_phrases(self, wb, project):
        box, bl = panel("Phrase table")
        phrases = wb.phrase_table(project["id"], limit=40)
        if not phrases:
            hint = label(
                "Empty: save alignments in the editor's Align mode (F5) and their phrase pairs gather here.",
                "muted",
            )
            hint.setWordWrap(True)
            bl.addWidget(hint)
            return box
        listing = table(("Source", "Translation", "Saved"), 1)
        listing.setAccessibleName("Phrase table")
        for p in phrases:
            listing.addTopLevelItem(QTreeWidgetItem([p["source"], p["target"], "×%d" % p["count"]]))
        fit_rows(listing, min(len(phrases), 12))
        bl.addWidget(listing)
        return box

    def run_learning(self, project_id=None, quiet=False):
        """Run every miner on a project in a worker. Quiet (after a delivery) says nothing unless
        the loop found something."""
        project_id = project_id or (self.workbench_project() or {}).get("id")
        if not project_id or "learn" in self.translate_running:
            return

        def done(result):
            found = result["candidates"]["new"]
            edits = len(result["edits"]["proposals"])
            patterns = len(result["patterns"]["proposals"])
            if quiet and not (found or edits or patterns):
                return
            self.toast.setText(
                "Learning loop: %d new term candidates, %d corrections and %d patterns to review%s."
                % (found, edits, patterns, " (Translate › Learn)" if quiet else "")
            )

        self.workbench_task(
            "learn", "Learning from the project's lines…", lambda: (lambda wb: wb.learn(project_id), done)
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
