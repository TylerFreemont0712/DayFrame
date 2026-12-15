"""Translate page (D-096, D-130–D-137): translation jobs and the translation workbench.

A job is a ticket of kind Translation (core/translation.py). New files are read in a worker to
suggest the direction, size and document type; the owner confirms them in JobIntakeDialog, and
each job, its source file and its work block are saved in one transaction. Importing a job puts
its file into the account's translation workbench (integrations/workbench.py, dayframe/translate),
a database of its own on this device, and fills it from memory, terms and rules; the job records
its document and progress, so every device sees where it stands.

The page has inner tabs. Jobs lives here with the page itself (tabs, the Ctrl+K palette, moving
LocForge's work in, the queue of slow workbench tasks); the Editor, the review tabs (Proposals,
Learn, Stats) and the library tabs (Termbase, Memory, Rules) are mixins of their own.
"""

from __future__ import annotations

import contextlib
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QSpinBox,
    QSplitter,
    QTabBar,
    QVBoxLayout,
)

from ...core import domain as D
from ...core import kinds as K
from ...core import translation as TR
from ...integrations import llm
from ...integrations import scans as SC
from ...integrations import workbench as W
from ...translate.errors import TranslateError
from ..code_dialogs import confirm
from ..details_form import DetailsForm
from ..theme import icon
from ..translate_dialog import NEW_PROJECT, NEW_PROJECT_NAME, JobIntakeDialog
from ..views.files import FileList
from ..views.jobs import JobList, job_state
from ..widgets import button, combo, error, fit_combo_width, label, panel, row, scroll

TABS = ("Jobs", "Editor", "Proposals", "Fit", "Termbase", "Memory", "Rules", "Learn", "Stats")
PROGRESS_EVERY = 60
MAX_INTAKE = 20
FILE_FILTER = "Files the workbench reads (" + " ".join("*" + s for s in TR.SUPPORTED) + ");;All files (*)"
EDIT_KIND = K.Kind(
    TR.KIND,
    "Translation",
    fields=tuple(f for f in K.TICKET_KINDS[TR.KIND].fields if f.key in TR.EDITABLE),
)
INTRO = (
    "Drop the files you are asked to translate on the list, or choose New job. DayFrame reads each "
    "file to suggest its direction, document type and size, finds the client's translation project "
    "and plans time before the deadline. You confirm all of it before anything is saved.\n\n"
    "Importing a job reads its file into the workbench and fills what it can from memory, terms and "
    "rules. Work on the lines in the Editor tab; the job keeps the progress, the QA result and the "
    "exported files."
)
LINUX_NOTICE = (
    "The translation workbench runs on Windows for now (D-134). Translation jobs still show on "
    "Tickets and the calendar here, with their progress from your Windows computer."
)


def import_notes(warnings):
    """The first thing an import warns about (next-ocr's pages to check, lines it could not
    read), for the toast; the flagged lines wait in the editor's filters."""
    if not warnings:
        return ""
    more = " (and %d more)" % (len(warnings) - 1) if len(warnings) > 1 else ""
    return " · " + warnings[0][0].upper() + warnings[0][1:] + more


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


class TranslatePage:
    translate_tab = "Jobs"
    translate_job = None
    translate_filter = "open"
    translate_progress_at = 0.0
    workbench_busy = False
    _workbench = None
    _workbench_for = None

    @property
    def translate_running(self):
        """Job id -> what the workbench is doing for it, while a worker runs."""
        running = self.__dict__.get("_translate_running")
        if running is None:
            running = self.__dict__["_translate_running"] = {}
        return running

    def reset_translate(self):
        """Forget the signed-in account's workbench state (logging out)."""
        self.stop_draft(quiet=True)
        self.stop_fit(quiet=True)
        self.translate_running.clear()
        self.__dict__.setdefault("_workbench_queue", []).clear()
        self.translate_tab = "Jobs"
        self.translate_job = None
        self.translate_progress_at = 0.0
        for name in ("translate_doc", "translate_segment", "translate_project"):
            self.__dict__.pop(name, None)
        self.close_workbench()

    def same_account(self, account):
        return bool(self.data) and self.data["account"]["id"] == account

    # The workbench -------------------------------------------------------------------------------

    @staticmethod
    def translate_supported():
        return sys.platform == "win32"

    def workbench(self):
        """The signed-in account's workbench (opened on first use; created empty if new). It
        records work under the name set in Settings > Integrations."""
        account = self.store.account
        if not account or not self.translate_supported():
            return None
        actor = self.workbench_actor()
        key = (account["id"], actor)
        if self._workbench is not None and self._workbench_for == key:
            return self._workbench
        # Workers have connections of their own, so closing this one never cuts one short.
        self.close_workbench()
        self._workbench = W.open_workbench(self.store.root, account, actor)
        self._workbench_for = key
        return self._workbench

    def workbench_actor(self):
        """The name set in Settings > Integrations, or None for human:<user name>."""
        return (self.data or {}).get("settings", {}).get("locforgeActor") or None

    def close_workbench(self):
        if self._workbench is not None:
            self._workbench.close()
        self._workbench = None
        self._workbench_for = None

    def workbench_ready(self):
        account = self.store.account
        return bool(account) and W.has_database(self.store.root, account["id"])

    def workbench_project(self):
        """The workbench project the library and review tabs show (the first one by default)."""
        wb = self.workbench()
        if wb is None:
            return None
        projects = wb.list_projects()
        chosen = self.__dict__.get("translate_project")
        found = next((p for p in projects if p["id"] == chosen), None)
        if found is None and projects:
            found = projects[0]
            self.__dict__["translate_project"] = found["id"]
        return found

    def choose_workbench_project(self, project_id):
        if self.leave_editor():
            self.__dict__["translate_project"] = project_id
        self.refresh_page()

    def project_picker(self):
        """The project drop-down shared by the tabs that work on one project."""
        wb = self.workbench()
        projects = wb.list_projects() if wb else []
        current = self.workbench_project()
        box = combo([(p["id"], p["name"]) for p in projects], current["id"] if current else None)
        box.setAccessibleName("Translation project")
        fit_combo_width(box)
        box.currentIndexChanged.connect(lambda: self.choose_workbench_project(box.currentData()))
        return box

    # The page ------------------------------------------------------------------------------------

    def show_translate(self):
        self.ensure_translate_palette()
        if not self.translate_supported():
            note = label(LINUX_NOTICE, "muted")
            note.setWordWrap(True)
            self.work_layout.addWidget(note)
            self.show_translate_jobs(workbench=False)
            return
        if not self.workbench_ready():
            offer = self.migration_offer()
            if offer is not None:
                self.work_layout.addWidget(offer)
                self.show_translate_jobs(workbench=False)
                return
        self.refresh_progress()
        tabs = QTabBar()
        tabs.setObjectName("translateTabs")
        tabs.setAccessibleName("Translate sections")
        tabs.setDrawBase(False)
        tabs.setExpanding(False)
        counts = self.translate_tab_counts()
        for name in TABS:
            tabs.addTab(name + (" (%d)" % counts[name] if counts.get(name) else ""))
        tabs.setCurrentIndex(TABS.index(self.translate_tab))
        tabs.currentChanged.connect(
            lambda index: QTimer.singleShot(0, lambda: self.set_translate_tab(TABS[index]))
        )
        palette = button("", self.open_translate_palette, "search")
        palette.setToolTip("Go to a tab, a job, a document or a command (Ctrl+K)")
        palette.setAccessibleName("Translate commands")
        self.work_layout.addWidget(row(tabs, None, palette))
        getattr(self, "show_translate_" + self.translate_tab.lower())()

    def translate_tab_counts(self):
        wb = self.workbench()
        if wb is None:
            return {}
        try:
            return {"Proposals": sum(wb.count_pending().values()), "Fit": wb.count_fit_pending()}
        except TranslateError:
            return {}

    def set_translate_tab(self, name, refresh=True):
        if name == self.translate_tab or not self.leave_editor():
            if refresh:
                self.refresh_page()
            return
        self.translate_tab = name
        if refresh:
            self.refresh_page()

    def open_translate(self, tab):
        """Go to a Translate tab from anywhere."""
        if self.page != "Translate":
            self.translate_tab = tab
            self.navigate("Translate")
        else:
            self.set_translate_tab(tab)

    # Ctrl+K --------------------------------------------------------------------------------------

    def ensure_translate_palette(self):
        if self.__dict__.get("_translate_palette_key") is None:
            key = QShortcut(QKeySequence("Ctrl+K"), self)
            key.setContext(Qt.WindowShortcut)
            key.activated.connect(lambda: self.page == "Translate" and self.open_translate_palette())
            self.__dict__["_translate_palette_key"] = key

    def palette_entries(self):
        """(text, glyph, action) for everything the palette offers."""
        entries = [
            ("Go to " + name, "arrow-right", lambda n=name: self.set_translate_tab(n)) for name in TABS
        ]
        entries += [
            ("New job…", "plus", lambda: self.new_jobs()),
            ("New job from a template…", "clone", lambda: self.new_from_template(group="Translation")),
        ]
        for job in TR.jobs(self.data["ticket"]):
            entries.append(("Job: " + job["title"], "language", lambda j=job["id"]: self.palette_job(j)))
        wb = self.workbench() if self.workbench_ready() else None
        if wb is not None:
            for doc in wb.document_rows():
                text = "Document: %s · %s (%d%%)" % (doc["name"], doc["project"], doc["percent_approved"])
                entries.append((text, "file-alt", lambda d=doc["id"]: self.open_document(d)))
            entries += [
                ("Fill the open document again", "magic", lambda: self.fill_document()),
                ("Run QA on the open document", "spell-check", lambda: self.qa_document()),
                ("Fit the open document to its layout", "expand", lambda: self.fit_open_document()),
                ("Run the pipeline on the selected job…", "forward", lambda: self.pipeline_selected_job()),
                ("Import a review sheet…", "file-import", lambda: self.import_review_file()),
                ("Run the learning loop", "graduation-cap", lambda: self.run_learning()),
            ]
        return entries

    def open_translate_palette(self):
        if not self.data:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Translate")
        dialog.resize(560, 420)
        layout = QVBoxLayout(dialog)
        query = QLineEdit()
        query.setPlaceholderText("Type to find a tab, job, document or command")
        query.setAccessibleName("Find")
        found = QListWidget()
        found.setAccessibleName("Matches")
        layout.addWidget(query)
        layout.addWidget(found, 1)
        entries = self.palette_entries()

        def fill():
            words = query.text().casefold().split()
            found.clear()
            for text, glyph, action in entries:
                if all(w in text.casefold() for w in words):
                    item = QListWidgetItem(icon(glyph), text)
                    item.setData(Qt.UserRole, action)
                    found.addItem(item)
            if found.count():
                found.setCurrentRow(0)

        def run(item=None):
            item = item or found.currentItem()
            if item is None:
                return
            action = item.data(Qt.UserRole)
            dialog.accept()
            QTimer.singleShot(0, action)

        query.textChanged.connect(fill)
        query.returnPressed.connect(run)
        found.itemActivated.connect(run)
        fill()
        dialog.exec()

    def palette_job(self, job_id):
        self.translate_job = job_id
        self.set_translate_tab("Jobs", refresh=False)
        self.refresh_page()

    # Moving LocForge's work in (D-130) ----------------------------------------------------------

    def migration_offer(self):
        """A panel offering the one-time move from LocForge, or None when there is nothing to move."""
        source = W.find_locforge(self.data["settings"])
        if source is None:
            return None
        box, bl = panel("Bring your LocForge work into DayFrame")
        text = label(
            "Translate now has LocForge's workbench built in. DayFrame can copy your LocForge "
            "workspace (%s) into its own translation database once: projects, documents and their "
            "lines, terms, memory, rules and history. LocForge's files are only read, never changed. "
            "Jobs sent to LocForge are linked to their documents again, and DayFrame backs up its own "
            "database first." % source.parent,
            "muted",
        )
        text.setWordWrap(True)
        bl.addWidget(text)
        move = button("Move LocForge's work in", lambda: self.move_locforge(source), "file-import", True)
        empty = button("Start with an empty workbench", self.start_empty_workbench, "file")
        busy = "translate-move" in self.translate_running
        move.setEnabled(not busy)
        empty.setEnabled(not busy)
        bl.addWidget(row(move, empty, None))
        if busy:
            bl.addWidget(label(self.translate_running["translate-move"], "muted"))
        return box

    def start_empty_workbench(self):
        self.workbench()
        self.refresh_page()

    def move_locforge(self, source):
        if "translate-move" in self.translate_running:
            return
        store = self.store
        account = dict(store.account)
        tickets = [dict(t) for t in self.data["ticket"]]
        self.translate_running["translate-move"] = "Copying LocForge's workspace…"
        self.refresh_page()

        def work():
            folder = Path(store.root) / "backups"
            folder.mkdir(exist_ok=True)
            store.backup(folder / ("before-translate-move-" + time.strftime("%Y%m%d-%H%M%S") + ".db"))
            result = W.migrate(source, store.root, account)
            wb = W.open_workbench(store.root, account)
            try:
                result["patches"] = W.relink_plan(tickets, wb, source.parent)
            finally:
                wb.close()
            return result

        def done(result):
            self.translate_running.pop("translate-move", None)
            if not self.same_account(account["id"]):
                return
            if result["patches"]:
                self.save_tickets(result["patches"], refresh=False)
            counts = result["counts"]
            again = sum(1 for p in result["patches"] if p["details"].get(W.REIMPORT))
            message = "Moved %s, %s and %s from LocForge" % (
                plural(counts["documents"], "document"),
                plural(counts["concepts"], "term"),
                plural(counts["tm_units"], "memory unit"),
            )
            if again:
                message += "; " + plural(again, "job") + " need importing again"
            self.toast.setText(message + ".")
            self.refresh_page()

        def failed(message):
            self.translate_running.pop("translate-move", None)
            self.refresh_page()
            error(self, message)

        self.run_task(work, done, failed)

    def run_task(self, work, done, failed):
        """run_async with a failure callback of its own."""
        from ..workers import Worker
        from PySide6.QtCore import QThreadPool

        job = Worker(work)
        self.jobs.add(job)

        def finished(result):
            self.jobs.discard(job)
            try:
                done(result)
            except Exception as exc:
                error(self, exc)

        def broke(message):
            self.jobs.discard(job)
            failed(message)

        job.signals.done.connect(finished)
        job.signals.failed.connect(broke)
        QThreadPool.globalInstance().start(job)

    # Slow workbench tasks for a job, one at a time ------------------------------------------------

    def workbench_task(self, job_id, text, prepare):
        """Queue a slow workbench task for a job. prepare() runs on the GUI thread when the task
        starts and returns (work, done), or None to skip it. work(wb) runs in a worker with a
        connection of its own, so the window keeps reading while it writes (WAL)."""
        queue = self.__dict__.setdefault("_workbench_queue", [])
        if job_id in self.translate_running:
            return
        self.translate_running[job_id] = text
        queue.append((job_id, text, prepare))
        self.refresh_page()
        self.next_workbench_task()

    def next_workbench_task(self):
        queue = self.__dict__.setdefault("_workbench_queue", [])
        while queue and not self.workbench_busy:
            job_id, text, prepare = queue.pop(0)
            try:
                steps = prepare()
            except Exception as exc:
                self.translate_running.pop(job_id, None)
                self.scans_running.discard(job_id)
                error(self, exc)
                continue
            if steps is None:
                self.translate_running.pop(job_id, None)
                self.scans_running.discard(job_id)
                continue
            work, done = steps
            account = self.data["account"]["id"]
            root, signed_in, actor = self.store.root, dict(self.store.account), self.workbench_actor()
            self.workbench_busy = True
            ticker = QTimer(self)
            ticker.timeout.connect(self.busy_tick)
            ticker.start(400)

            def run(work=work):
                wb = W.open_workbench(root, signed_in, actor)
                try:
                    return work(wb)
                finally:
                    wb.close()

            def finished(result, job_id=job_id, done=done, ticker=ticker):
                ticker.stop()
                ticker.deleteLater()
                self.scans_running.discard(job_id)
                self.workbench_busy = False
                self.translate_running.pop(job_id, None)
                if self.same_account(account):
                    done(result)
                    self.refresh_page()
                QTimer.singleShot(0, self.next_workbench_task)

            def failed(message, job_id=job_id, ticker=ticker):
                ticker.stop()
                ticker.deleteLater()
                self.scans_running.discard(job_id)
                self.workbench_busy = False
                self.translate_running.pop(job_id, None)
                self.refresh_page()
                error(self, message)
                QTimer.singleShot(0, self.next_workbench_task)

            self.run_task(run, finished, failed)

    def scan_setup(self, path, key):
        """For a file next-ocr reads (D-133): {"aside", "say"}, the models to set aside while it
        reads and where its page-by-page progress goes; None for a file with text of its own;
        False, after saying why, when next-ocr cannot read it now."""
        settings = self.data["settings"]
        SC.setup(settings["ocrFolder"], settings["ocrCheck"])
        if not SC.needs_ocr(path):
            return None
        if not SC.ready():
            error(self, SC.missing_message())
            return False
        if self.draft_run:
            error(self, "Stop drafting first: next-ocr needs the graphics card the local AI is using.")
            return False

        def say(message):
            # Runs in the worker; busy_tick shows it on the GUI thread.
            self.translate_running[key] = "Reading with next-ocr: " + message

        # Until the task ends, drafts wait: they would load the model next-ocr made room for.
        self.scans_running.add(key)

        return {"aside": SC.ModelAside(llm.Client(settings["aiUrl"], settings["aiModel"])), "say": say}

    @property
    def scans_running(self):
        """Tasks whose file next-ocr reads, from when they are prepared until they end."""
        return self.__dict__.setdefault("_scans_running", set())

    def busy_tick(self):
        """Show the running tasks' latest progress in the page's busy lines."""
        for widget in self.findChildren(QLabel, "translateBusy"):
            text = self.translate_running.get(widget.property("busyKey"))
            if text and widget.text() != text:
                widget.setText(text)

    def job_target(self, job):
        """(project id, document id) of an imported job, or None."""
        details = (job or {}).get("details") or {}
        if not details.get("locforge_document") or details.get(W.REIMPORT):
            return None
        try:
            return int(details.get("locforge_project_id") or 0), int(details["locforge_document"])
        except (TypeError, ValueError):
            return None

    # Jobs tab ------------------------------------------------------------------------------------

    def show_translate_jobs(self, workbench=True):
        jobs = TR.visible(self.data["ticket"], self.translate_filter)
        if self.translate_job not in {j["id"] for j in jobs}:
            self.translate_job = jobs[0]["id"] if jobs else None
        which = combo(list(TR.FILTERS), self.translate_filter)
        which.setAccessibleName("Show jobs")
        fit_combo_width(which)
        which.currentIndexChanged.connect(lambda: self.filter_jobs(which.currentData()))
        self.work_layout.addWidget(
            row(
                label("Show", "muted"),
                which,
                None,
                button("From template…", lambda: self.new_from_template(group="Translation"), "clone"),
                button("New job…", lambda: self.new_jobs(), "plus", True),
            )
        )
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.job_list = JobList(self, jobs)
        self.job_list.setMinimumWidth(340)
        split.addWidget(self.job_list)
        split.addWidget(self.job_panel(self.find_ticket(self.translate_job), workbench))
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([540, 540])
        self.work_layout.addWidget(split, 1)

    def filter_jobs(self, which):
        if which != self.translate_filter and self.leave_editor():
            self.translate_filter = which
        self.refresh_page()

    def select_job(self, job_id):
        if job_id == self.translate_job:
            return
        if self.leave_editor():
            self.translate_job = job_id
        self.refresh_page()

    def job_panel(self, job, workbench=True):
        box, bl = panel("Job")
        box.setMinimumWidth(340)
        if not job:
            hint = label(INTRO, "muted")
            hint.setWordWrap(True)
            bl.addWidget(hint)
            bl.addStretch()
            return box
        details = job.get("details") or {}
        running = self.translate_running.get(job["id"], "")
        title = label(job["title"], "section")
        title.setWordWrap(True)
        bl.addWidget(title)
        state = job_state(job, running)
        if job["status"] == "done" and details.get("delivered"):
            state += " " + details["delivered"]
        facts = [self.ticket_key(job), state, TR.describe(job, "")]
        if job["estimate_min"]:
            facts.append("about " + TR.duration(job["estimate_min"]))
        line = label(" · ".join(f for f in facts if f), "muted")
        line.setWordWrap(True)
        bl.addWidget(line)
        total = details.get("segments") or 0
        if total:
            approved = min(total, details.get("approved", 0))
            bar = QProgressBar()
            bar.setRange(0, total)
            bar.setValue(approved)
            bar.setFormat("%d of %d lines approved" % (approved, total))
            bar.setAccessibleName("Approved lines")
            bar.setMaximumHeight(16)
            bl.addWidget(bar)
            counts = "%d translated" % details.get("translated", 0)
            if "qa_issues" in details:
                counts += " · " + plural(details["qa_issues"], "QA issue")
            if details.get("locforge_project"):
                counts += " · " + details["locforge_project"]
            bl.addWidget(label(counts, "muted"))
        if details.get(W.REIMPORT):
            again = label(
                "This job's document did not come over from LocForge. Its files are kept: import the "
                "source again to work on it here.",
                "warning",
            )
            again.setWordWrap(True)
            bl.addWidget(again)
        if workbench:
            bl.addWidget(self.workbench_actions(job, running))
        bl.addWidget(self.job_actions(job))
        if running:
            busy = label(running, "muted")
            busy.setObjectName("translateBusy")
            busy.setProperty("busyKey", job["id"])
            busy.setWordWrap(True)
            bl.addWidget(busy)
        bl.addWidget(label("Details", "section"))
        bl.addWidget(self.job_form(job))
        if job["checklist"]:
            bl.addWidget(label("Steps", "section"))
            for index, step in enumerate(job["checklist"]):
                check = QCheckBox(step["text"])
                check.setChecked(bool(step["done"]))
                check.toggled.connect(
                    lambda checked, i=index, j=job["id"]: QTimer.singleShot(
                        0, lambda: self.toggle_job_step(j, i, checked)
                    )
                )
                bl.addWidget(check)
        bl.addWidget(label("Files", "section"))
        files = FileList(self, "ticket", job["id"])
        files.setMinimumHeight(90)
        bl.addWidget(files)
        bl.addWidget(
            row(
                button("Add source file…", lambda: self.pick_source(job["id"]), "file-import"),
                button("Add other files…", lambda: self.pick_files("ticket", job["id"]), "paperclip"),
                None,
            )
        )
        bl.addStretch()
        return scroll(box)

    def workbench_actions(self, job, running):
        target = self.job_target(job)
        ready = not running
        if not target:
            send = button("Import and fill", lambda: self.import_job(job["id"]), "file-import", True)
            has_source = TR.source_file(self.data["file"], job["id"]) is not None
            send.setEnabled(ready and has_source)
            send.setToolTip(
                "Reads the job's file into the workbench and fills it from memory, terms and rules"
                if has_source
                else "Add the file to translate first (Add source file)."
            )
            return row(send, None)
        edit = button("Open in editor", lambda: self.open_job_document(job["id"]), "edit", True)
        again = button("Fill again", lambda: self.fill_job(job["id"]), "magic")
        again.setToolTip("Fill empty lines again from memory, terms and rules")
        check = button("Run QA", lambda: self.qa_job(job["id"]), "spell-check")
        export = button("Export", None, "file-export")
        menu = QMenu(export)
        menu.addAction(icon("file-export"), "Export the translation", lambda: self.export_job(job["id"]))
        menu.addAction(
            icon("check-double"), "Export approved lines only", lambda: self.export_job(job["id"], True)
        )
        export.setMenu(menu)
        menu.addSeparator()
        resend = menu.addAction(
            icon("file-import"),
            "Import the source again (the work done is kept)",
            lambda: self.import_job(job["id"]),
        )
        resend.setEnabled(ready)
        widgets = [edit, check, again, export]
        draft = self.draft_button(job) if hasattr(self, "draft_button") else None
        if draft is not None:
            widgets.insert(1, draft)
        pipeline = self.pipeline_button(job) if hasattr(self, "pipeline_button") else None
        if pipeline is not None:
            widgets.insert(1, pipeline)
        for widget in (again, check, export):
            widget.setEnabled(ready)
        return row(*widgets, None)

    def job_actions(self, job):
        timer = button(
            "Start timer",
            lambda: self.execute("timer.action", {"action": "start", "ticket_id": job["id"]}),
            "play",
        )
        plan = button("Plan time", lambda: self.plan_job_time(job["id"]), "calendar-plus")
        plan.setToolTip("Add a work block in free work time before the deadline")
        if job["status"] == "done":
            finish = button("Reopen", lambda: self.reopen_job(job["id"]), "undo")
        else:
            finish = button("Mark delivered", lambda: self.mark_delivered(job["id"]), "check")
        more = button("", None, "ellipsis-h")
        more.setAccessibleName("More for this job")
        menu = QMenu(more)
        menu.addAction(icon("file-alt"), "Open ticket", lambda: self.open_ticket_details(job["id"]))
        menu.addAction(
            icon("sitemap"), "Follow-ups (review, delivery, feedback)…", lambda: self.job_follow_ups(job)
        )
        menu.addAction(icon("archive"), "Archive", lambda: self.archive_job(job["id"]))
        more.setMenu(menu)
        return row(timer, plan, None, finish, more)

    def job_follow_ups(self, job):
        """Tickets under a translation job from a template, filled in from the job."""
        details = job.get("details") or {}
        values = {"document": job["title"], "client": details.get("client", ""), "subject": job["title"]}
        values["person"] = values["client"]
        return self.new_from_template(
            parent_ticket=job, values=values, group="Translation", chosen="translation-delivery"
        )

    def job_form(self, job):
        """The job's own fields, its deadline and estimate; Save job keeps the workbench's numbers."""
        details = job.get("details") or {}
        form = DetailsForm(EDIT_KIND, details)
        layout = form.layout()
        due = QLineEdit(job["due_date"])
        due.setPlaceholderText("yyyy-mm-dd")
        due.setAccessibleName("Deadline")
        layout.addRow("Deadline", due)
        estimate = QSpinBox()
        estimate.setRange(0, 100_000)
        estimate.setSingleStep(15)
        estimate.setSuffix(" min")
        estimate.setValue(int(job["estimate_min"] or 0))
        estimate.setAccessibleName("Estimate")
        layout.addRow("Estimate", estimate)
        save = button("Save job", lambda: self.save_job(job["id"]), "save", True)
        layout.addRow("", row(None, save))
        self.job_editor = (form, due, estimate)

        def dirty():
            try:
                values = form.values()
            except ValueError:
                return True
            edited = {k: v for k, v in values.items() if k in TR.EDITABLE}
            kept = {k: v for k, v in details.items() if k in TR.EDITABLE}
            return (
                edited != kept
                or due.text().strip() != job["due_date"]
                or estimate.value() != int(job["estimate_min"] or 0)
            )

        self.draft_reader = dirty
        self.draft_save = lambda: self.save_job(job["id"])
        return form

    # Editing jobs --------------------------------------------------------------------------------

    def save_tickets(self, patches, refresh=True, quiet=False):
        """Save several tickets in one transaction; quiet reports a failure in the toast only."""
        try:
            with self.store.atomic():
                for patch in patches:
                    self.store.command("ticket.save", patch)
        except Exception as exc:
            if quiet:
                self.toast.setText("Could not save: " + str(exc))
            else:
                error(self, exc)
            return False
        self.data = self.store.snapshot()
        if refresh:
            self.refresh_page()
        self.tick()
        return True

    def save_job(self, job_id):
        job = self.find_ticket(job_id)
        form, due, estimate = self.job_editor
        if not job:
            return False
        try:
            values = form.values()
            due_date = D.calendar_date(due.text().strip())
        except ValueError as exc:
            error(self, exc)
            return False
        # The workbench's numbers may have changed since the form opened: keep the current ones.
        details = {k: v for k, v in (job.get("details") or {}).items() if k not in TR.EDITABLE}
        details.update({k: v for k, v in values.items() if k in TR.EDITABLE})
        before = {k: job[k] for k in ("details", "due_date", "estimate_min")}
        patch = {"id": job_id, "details": details, "due_date": due_date, "estimate_min": estimate.value()}
        self.draft_reader = None
        if self.execute("ticket.save", patch):
            self.undo_action = lambda: self.execute("ticket.save", {"id": job_id, **before})
            self.toast.setText("Job saved · Ctrl+Z to undo")
            return True
        return False

    def toggle_job_step(self, job_id, index, checked):
        job = self.find_ticket(job_id)
        if not job or index >= len(job["checklist"]) or job["checklist"][index]["done"] == checked:
            return
        steps = [dict(step) for step in job["checklist"]]
        steps[index]["done"] = checked
        self.execute("ticket.save", {"id": job_id, "checklist": steps})

    def mark_delivered(self, job_id):
        job = self.find_ticket(job_id)
        if not job:
            return
        before = {k: job[k] for k in ("status", "details", "checklist")}
        today = D.day_key(self.data["settings"]["timezone"])
        patch = {
            "id": job_id,
            "status": "done",
            "details": {**(job.get("details") or {}), "delivered": today},
            "checklist": TR.deliver_steps(job["checklist"]),
        }
        if self.execute("ticket.save", patch):
            self.undo_action = lambda: self.execute("ticket.save", {"id": job_id, **before})
            self.toast.setText("Marked delivered · Ctrl+Z to undo")
            target = self.job_target(job)
            if target and self.translate_supported() and self.workbench_ready():
                # A delivered job's approvals are final: let the loop look for what they teach.
                self.run_learning(target[0], quiet=True)

    def reopen_job(self, job_id):
        job = self.find_ticket(job_id)
        if not job:
            return
        details = {k: v for k, v in (job.get("details") or {}).items() if k != "delivered"}
        before = {k: job[k] for k in ("status", "details")}
        if self.execute("ticket.save", {"id": job_id, "status": "doing", "details": details}):
            self.undo_action = lambda: self.execute("ticket.save", {"id": job_id, **before})
            self.toast.setText("Job reopened · Ctrl+Z to undo")

    def archive_job(self, job_id):
        job = self.find_ticket(job_id)
        if not job or not confirm(
            self,
            "Archive job",
            job["title"] + " leaves the Translate page. Its document stays in the workbench.",
            action="Archive",
        ):
            return
        if self.execute("ticket.save", {"id": job_id, "archived": 1}):
            self.undo_action = lambda: self.execute("ticket.save", {"id": job_id, "archived": 0})
            self.toast.setText("Job archived · Ctrl+Z to undo")

    def pick_source(self, job_id):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add the file to translate", "", FILE_FILTER)
        if paths:
            self.add_files("ticket", job_id, paths, role="source")

    def plan_job_time(self, job_id):
        job = self.find_ticket(job_id)
        if not job:
            return
        slot = TR.free_slot(
            self.data,
            job["due_date"],
            int(job["estimate_min"] or 60),
            self.data["settings"]["timezone"],
            int(time.time() * 1000),
        )
        suggested = {"date": slot[0], "start_time": slot[1], "end_time": slot[2]} if slot else None
        if not slot:
            self.toast.setText("No free work time before the deadline; choose a time yourself.")
        self.schedule_ticket(job, suggested=suggested)

    # New jobs ------------------------------------------------------------------------------------

    def new_jobs(self, paths=None):
        if not self.data:
            return
        if paths is None:
            paths, _ = QFileDialog.getOpenFileNames(self, "Files to translate", "", FILE_FILTER)
            if not paths:
                return
        files = [Path(p) for p in paths if Path(p).is_file()]
        unreadable = [p.name for p in files if p.suffix.lower() not in TR.SUPPORTED]
        files = [p for p in files if p.suffix.lower() in TR.SUPPORTED]
        if not files:
            error(
                self,
                "The workbench cannot read "
                + (", ".join(unreadable) if unreadable else "folders")
                + ". It reads "
                + ", ".join(s[1:] for s in TR.SUPPORTED)
                + " files.",
            )
            return
        too_large = [p.name for p in files if p.stat().st_size > D.MAX_FILE_BYTES]
        if too_large:
            error(
                self,
                f"These files are larger than the {D.MAX_FILE_BYTES // (1024 * 1024)} MB limit:\n"
                + "\n".join(too_large),
            )
            return
        if len(files) > MAX_INTAKE:
            error(self, "Choose up to %d files at a time." % MAX_INTAKE)
            return
        account = self.data["account"]["id"]
        self.toast.setText("Reading " + plural(len(files), "file") + "…")

        def done(analyses):
            if not self.same_account(account):
                return
            if unreadable:
                self.toast.setText("Skipped files the workbench cannot read: " + ", ".join(unreadable))
            QTimer.singleShot(0, lambda: self.confirm_jobs(analyses))

        self.run_async(lambda: [W.analyse_file(p) for p in files], done, guard=False)

    def confirm_jobs(self, analyses):
        if not self.data or not self.leave_editor():
            return
        ready = self.translate_supported()
        wb = self.workbench() if ready else None
        projects = wb.list_projects() if wb else []
        note = "" if ready else "The workbench runs on Windows: import the jobs there."
        dialog = JobIntakeDialog(self, analyses, projects, ready, note)
        if dialog.exec() == QDialog.Accepted:
            self.create_jobs(dialog.values())

    def create_jobs(self, values):
        """Save the jobs, their source files and work blocks together, then import them if asked."""
        store = self.store
        account = self.data["account"]["id"]
        self.toast.setText("Saving " + plural(len(values["jobs"]), "job") + "…")

        def work():
            contents = [Path(job["path"]).read_bytes() for job in values["jobs"]]
            created = []
            with store.atomic():
                project_id = values["project_id"]
                if project_id == NEW_PROJECT:
                    project = store.command("project.save", {"name": NEW_PROJECT_NAME, "project_key": "TR"})
                    project_id = project["id"]
                for job, content in zip(values["jobs"], contents):
                    details = {
                        "direction": job["direction"],
                        "document_type": job["document_type"],
                        "characters": job["characters"],
                    }
                    if values["client"]:
                        details["client"] = values["client"]
                    if values["locforge_project"]:
                        details["locforge_project"] = values["locforge_project"]
                    ticket = store.command(
                        "ticket.capture",
                        {
                            "ticket": {
                                "project_id": project_id,
                                "title": job["title"],
                                "status": "ready",
                                "priority": values["priority"],
                                "due_date": values["due_date"],
                                "estimate_min": job["estimate"],
                                "ticket_type": TR.KIND,
                                "details": details,
                                "checklist": TR.checklist(job["document_type"]),
                            }
                        },
                    )
                    store.command(
                        "file.add",
                        {
                            "content": content,
                            "name": Path(job["path"]).name,
                            "owner_kind": "ticket",
                            "owner_id": ticket["id"],
                            "role": "source",
                        },
                    )
                    if job["slot"]:
                        day, start, end = job["slot"]
                        store.command(
                            "block.save",
                            {"ticket_id": ticket["id"], "date": day, "start_time": start, "end_time": end},
                        )
                    created.append(ticket["id"])
            return created

        def done(created):
            if not self.same_account(account):
                return
            self.data = store.snapshot()
            self.page = "Translate"
            self.translate_tab = "Jobs"
            self.translate_filter = "open"
            self.translate_job = created[0]
            self.refresh_page()
            self.tick()
            self.undo_action = lambda: self.save_tickets([{"id": i, "archived": 1} for i in created])
            self.toast.setText("Added " + plural(len(created), "translation job") + " · Ctrl+Z to undo")
            if values["send"]:
                for job_id in created:
                    self.import_job(job_id)

        self.run_async(work, done)

    # Workbench actions for a job ------------------------------------------------------------------

    def import_job(self, job_id):
        if self.find_ticket(job_id) and self.workbench() is not None:
            self.workbench_task(job_id, "Importing and filling…", lambda: self.prepare_import(job_id))

    def prepare_import(self, job_id):
        job = self.find_ticket(job_id)
        if not job:
            return None
        details = job.get("details") or {}
        source = TR.source_file(self.data["file"], job_id)
        if not source:
            error(self, "Add the file to translate to this job first (Add source file).")
            return None
        if details.get("direction") not in TR.DIRECTION_SHORT:
            error(self, "Choose the job's direction first.")
            return None
        path = self.store.file_copy(source["id"])
        tickets = self.data["ticket"]
        project_name = (
            details.get("locforge_project")
            or TR.project_for_client(tickets, details.get("client"))
            or TR.safe_project_name(details.get("client"), NEW_PROJECT_NAME)
        )
        target = self.job_target(job)
        project_id = details.get("locforge_project_id") if target else None
        current = target[1] if target else None
        linked = TR.linked_documents(tickets, job_id)
        day = D.day_key(self.data["settings"]["timezone"])
        direction, kit = details["direction"], TR.kit(details.get("document_type"))

        scan = self.scan_setup(path, job_id)
        if scan is False:
            return None
        ocr_mode = "storyboard" if details.get("document_type") == "storyboard" else "auto"

        def work(wb):
            with scan["aside"] if scan else contextlib.nullcontext():
                return W.import_job(
                    wb, path, project_name=project_name, project_id=project_id, direction=direction,
                    kit=kit, sha256=source["sha256"], current=current, linked=linked, day=day,
                    ocr_mode=ocr_mode if scan else None, reading=scan["say"] if scan else None,
                )  # fmt: skip

        def done(result):
            job = self.find_ticket(job_id)
            if not job:
                return
            fresh = {
                k: v
                for k, v in (job.get("details") or {}).items()
                if k not in (W.REIMPORT, "locforge_workspace")
            }
            fresh.update(
                {
                    "locforge_project": result["project"]["name"],
                    "locforge_project_id": result["project"]["id"],
                    "locforge_document": result["document"],
                    **result["progress"],
                }
            )
            patch = {"id": job_id, "details": fresh}
            steps = TR.tick_step(job["checklist"], "Import") or TR.tick_step(
                job["checklist"], "Send to LocForge"
            )
            if steps:
                patch["checklist"] = steps
            if job["status"] in ("inbox", "ready"):
                patch["status"] = "doing"
            if not self.execute("ticket.save", patch, refresh=False):
                return
            message = "Imported into " + result["project"]["name"] + " · " + result["name"]
            if result["created"]:
                message += " (new project)"
            if not result["imported"]:
                message += " · linked the document the workbench already had"
            elif current and any(result["changes"].values()):
                message += " · %(added)d added, %(changed)d changed, %(removed)d removed" % result["changes"]
            message += " · filled " + plural(result["filled"], "line")
            self.toast.setText(message + import_notes(result["warnings"]))

        return work, done

    def save_progress(self, job_id, progress, checklist=None):
        job = self.find_ticket(job_id)
        if not job:
            return False
        details = {**(job.get("details") or {}), **progress}
        patch = {"id": job_id}
        if details != job.get("details"):
            patch["details"] = details
        if checklist:
            patch["checklist"] = checklist
        return len(patch) == 1 or bool(self.execute("ticket.save", patch, refresh=False))

    def fill_job(self, job_id):
        if self.job_target(self.find_ticket(job_id)):
            self.workbench_task(
                job_id, "Filling from memory, terms and rules…", lambda: self.prepare_fill(job_id)
            )

    def prepare_fill(self, job_id):
        target = self.job_target(self.find_ticket(job_id))
        if not target:
            return None

        def work(wb):
            run = wb.run_fill(target[0], document_id=target[1])
            return run, W.progress(wb, target[1])

        def done(value):
            run, progress = value
            self.save_progress(job_id, progress)
            applied = int((run.get("summary") or {}).get("applied", 0))
            self.toast.setText("Filled " + plural(applied, "line") + " from memory, terms and rules.")

        return work, done

    def qa_job(self, job_id):
        if self.job_target(self.find_ticket(job_id)):
            self.workbench_task(job_id, "Running QA…", lambda: self.prepare_qa(job_id))

    def prepare_qa(self, job_id):
        target = self.job_target(self.find_ticket(job_id))
        if not target:
            return None

        def work(wb):
            report = wb.qa_report(target[0], document_id=target[1])
            return report, W.progress(wb, target[1])

        def done(value):
            report, progress = value
            serious = sum(
                1 for r in report if any(i["severity"] in ("blocker", "error") for i in r["issues"])
            )
            current = self.find_ticket(job_id)
            steps = TR.tick_step(current["checklist"], "Run QA") if current and not serious else None
            self.save_progress(job_id, progress, steps)
            if not report:
                self.toast.setText("QA found no issues.")
                return
            self.toast.setText(
                "QA: %s with issues, %d serious. Open the editor to fix them."
                % (plural(len(report), "line"), serious)
            )

        return work, done

    def export_job(self, job_id, approved_only=False):
        if self.job_target(self.find_ticket(job_id)):
            self.workbench_task(job_id, "Exporting…", lambda: self.prepare_export(job_id, approved_only))

    def prepare_export(self, job_id, approved_only):
        target = self.job_target(self.find_ticket(job_id))
        if not target:
            return None

        def work(wb):
            content, name = wb.export_bytes(target[1], approved_only=approved_only)
            if len(content) > D.MAX_FILE_BYTES:
                raise ValueError(
                    f"The exported file is larger than the {D.MAX_FILE_BYTES // (1024 * 1024)} MB limit: {name}"
                )
            return content, name

        def done(value):
            content, name = value
            item = {
                "content": content,
                "name": name,
                "owner_kind": "ticket",
                "owner_id": job_id,
                "role": "output",
            }
            if not self.execute("file.add_many", {"files": [item]}, refresh=False):
                return
            current = self.find_ticket(job_id)
            steps = TR.tick_step(current["checklist"], "Export") if current else None
            if steps:
                self.execute("ticket.save", {"id": job_id, "checklist": steps}, refresh=False)
            self.toast.setText("Exported " + name + " to the job's files. Drag it out or use Save a copy.")

        return work, done

    def open_job_document(self, job_id):
        target = self.job_target(self.find_ticket(job_id))
        if target:
            self.translate_job = job_id
            self.open_document(target[1])

    # Progress ------------------------------------------------------------------------------------

    def refresh_progress(self, force=False):
        """Copy every open imported job's progress from the workbench to its ticket now and then,
        so other devices see it."""
        if not self.data or not self.workbench_ready():
            return
        if not force and time.time() - self.translate_progress_at < PROGRESS_EVERY:
            return
        self.translate_progress_at = time.time()
        wb = self.workbench()
        try:
            documents = {d["id"]: d for d in wb.document_rows(include_archived=True)}
        except TranslateError:
            return
        patches = []
        for job in TR.jobs(self.data["ticket"]):
            target = self.job_target(job)
            if not target or job["status"] == "done" or job["id"] in self.translate_running:
                continue
            doc = documents.get(target[1])
            if doc is None:
                continue
            progress = {
                "segments": doc["lines"],
                "translated": doc["translated"],
                "approved": doc["approved"],
            }
            details = {**(job.get("details") or {}), **progress}
            if details != job.get("details"):
                patches.append({"id": job["id"], "details": details})
        if patches:
            self.save_tickets(patches, refresh=False, quiet=True)

    def job_for_document(self, document_id):
        """The open job that works on a workbench document, or None."""
        for job in TR.jobs(self.data["ticket"]):
            target = self.job_target(job)
            if target and target[1] == document_id:
                return job
        return None

    def note_document_progress(self, document_id):
        """Copy one document's progress to its job after work in the editor."""
        job = self.job_for_document(document_id)
        wb = self.workbench()
        if job is None or wb is None:
            return
        try:
            doc = next(d for d in wb.document_rows(include_archived=True) if d["id"] == document_id)
        except (StopIteration, TranslateError):
            return
        progress = {"segments": doc["lines"], "translated": doc["translated"], "approved": doc["approved"]}
        details = {**(job.get("details") or {}), **progress}
        if details != job.get("details"):
            self.save_tickets([{"id": job["id"], "details": details}], refresh=False, quiet=True)


__all__ = ["TABS", "TranslatePage", "plural"]
