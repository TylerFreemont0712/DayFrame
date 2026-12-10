"""Translate page (D-096): translation jobs, worked on with LocForge.

A job is a ticket of kind Translation (core/translation.py). New files are read in a worker to
suggest the direction, size and document type; the owner confirms them in JobIntakeDialog, and
each job, its source file and its work block are saved in one transaction. LocForge stays a
separate program: its JSON command line runs in a worker (integrations/locforge.py), and the
job records the LocForge project, document and progress, so every device sees where it stands.
Lines are edited in LocForge's own window.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QDialog,
    QFileDialog,
    QLineEdit,
    QMenu,
    QProgressBar,
    QSpinBox,
    QSplitter,
)

from ...core import domain as D
from ...core import kinds as K
from ...core import translation as TR
from ...integrations import drafts as DR
from ...integrations import locforge as LF
from ..code_dialogs import confirm
from ..details_form import DetailsForm
from ..theme import icon
from ..translate_dialog import NEW_PROJECT, NEW_PROJECT_NAME, JobIntakeDialog
from ..views.files import FileList
from ..views.jobs import JobList, job_state
from ..widgets import button, combo, error, fit_combo_width, label, panel, row, scroll

CHECK_EVERY = 60
PROGRESS_EVERY = 60
MAX_INTAKE = 20
FILE_FILTER = "Files LocForge reads (" + " ".join("*" + s for s in TR.SUPPORTED) + ");;All files (*)"
EDIT_KIND = K.Kind(
    TR.KIND,
    "Translation",
    fields=tuple(f for f in K.TICKET_KINDS[TR.KIND].fields if f.key in TR.EDITABLE),
)
INTRO = (
    "Drop the files you are asked to translate on the list, or choose New job. DayFrame reads each "
    "file to suggest its direction, document type and size, finds the client's LocForge project and "
    "plans time before the deadline. You confirm all of it before anything is saved.\n\n"
    "Sending a job imports its file into LocForge and runs Translate (memory, glossary and rules). "
    "Edit the lines in LocForge's own window; DayFrame keeps the progress, the QA result and the "
    "exported files with the job."
)


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def analyse_file(path, lf=None):
    """What DayFrame can tell about a file before it becomes a job. Runs in a worker."""
    path = Path(path)
    sample = LF.sample_text(path)
    texts, segments = [], 0
    if lf is not None:
        try:
            preview = lf.preview(path)
            texts, segments = preview["texts"], preview["count"]
        except LF.LocForgeError:
            pass  # The file's own text still gives the direction and size.
    direction = TR.detect_direction([sample]) or TR.detect_direction(texts)
    characters = TR.source_characters(texts) or TR.source_characters([sample])
    note = ""
    if not direction or not characters:
        note = "DayFrame could not read the text of " + path.name + ": check its direction and size."
    return {
        "path": str(path),
        "name": path.name,
        "title": path.stem,
        "direction": direction,
        "document_type": TR.guess_type(path.name),
        "characters": characters,
        "segments": segments,
        "note": note,
    }


class TranslatePage:
    translate_job = None
    translate_filter = "open"
    locforge_status = None
    locforge_checked = 0.0
    locforge_checking = False
    translate_progress_at = 0.0
    translate_progress_busy = False
    locforge_busy = False
    draft_run = None

    @property
    def translate_running(self):
        """Job id -> what LocForge is doing for it, while a worker runs."""
        running = self.__dict__.get("_translate_running")
        if running is None:
            running = self.__dict__["_translate_running"] = {}
        return running

    def reset_translate(self):
        """Forget page state on log out; running workers check the account when they finish."""
        self.translate_job = None
        self.locforge_status = None
        self.locforge_checked = 0.0
        self.translate_progress_at = 0.0
        self.translate_running.clear()
        self.__dict__.setdefault("_locforge_queue", []).clear()
        self.stop_draft(quiet=True)

    def same_account(self, account):
        return bool(self.data) and self.store.account is not None and self.data["account"]["id"] == account

    # LocForge --------------------------------------------------------------------------------

    def locforge(self, job=None):
        """The LocForge client; a job that was sent keeps using the workspace it was sent to."""
        settings = self.data["settings"]
        actor = settings["locforgeActor"] or LF.actor_for(self.data["account"]["username"])
        workspace = settings["locforgeWorkspace"]
        details = (job or {}).get("details") or {}
        if details.get("locforge_document") and details.get("locforge_workspace"):
            workspace = details["locforge_workspace"]
        return LF.LocForge(settings["locforgeFolder"], workspace, actor)

    def check_locforge(self, force=False):
        if self.locforge_checking:
            return
        fresh = time.time() - self.locforge_checked < CHECK_EVERY
        if not force and fresh and self.locforge_status is not None:
            return
        try:
            lf = self.locforge()
        except ValueError as exc:
            self.locforge_status = {"ok": False, "error": str(exc), "projects": []}
            return
        self.locforge_checking = True
        account = self.data["account"]["id"]

        def work():
            try:
                return {"ok": True, **lf.check()}
            except Exception as exc:
                return {"ok": False, "error": str(exc), "projects": []}

        def done(status):
            self.locforge_checking = False
            if not self.same_account(account):
                return
            changed = status != self.locforge_status
            self.locforge_status = status
            self.locforge_checked = time.time()
            if changed and self.page == "Translate":
                self.refresh_page()

        self.run_async(work, done, guard=False)

    def locforge_ready(self):
        return bool(self.locforge_status and self.locforge_status.get("ok"))

    def locforge_task(self, job_id, text, prepare):
        """Queue LocForge work for one job; the job shows text until it is done.

        LocForge runs one command at a time for DayFrame, so two jobs never create the same
        project at once. prepare() runs on the GUI thread when the job's turn comes, so it sees
        what the jobs before it recorded, and returns (work, done) or None to give up; work()
        runs in a worker and done(result) records the result. LocForge writes its own database
        and done() writes DayFrame's, so DayFrame waits for a running command before closing.
        """
        if job_id in self.translate_running:
            self.toast.setText("LocForge is already working on this job.")
            return
        queue = self.__dict__.setdefault("_locforge_queue", [])
        queue.append((job_id, text, prepare, self.data["account"]["id"]))
        self.translate_running[job_id] = "Waiting for LocForge…"
        self.next_locforge_task()
        if self.page == "Translate" and self.translate_running.get(job_id) == "Waiting for LocForge…":
            self.refresh_page()

    def next_locforge_task(self):
        queue = self.__dict__.setdefault("_locforge_queue", [])
        while queue and not self.locforge_busy:
            job_id, text, prepare, account = queue.pop(0)
            if not self.same_account(account):
                continue
            try:
                steps = prepare()
            except Exception as exc:
                steps = None
                error(self, exc)
            if steps is None:
                self.translate_running.pop(job_id, None)
                if self.page == "Translate":
                    self.refresh_page()
                continue
            self.start_locforge_task(job_id, text, account, *steps)

    def start_locforge_task(self, job_id, text, account, work, done):
        self.locforge_busy = True
        self.translate_running[job_id] = text
        self.toast.setText(text)
        if self.page == "Translate":
            self.refresh_page()

        def run():
            try:
                return {"ok": True, "result": work()}
            except Exception as exc:
                return {"ok": False, "error": str(exc) or exc.__class__.__name__}

        def finished(outcome):
            self.locforge_busy = False
            self.translate_running.pop(job_id, None)
            if (self.draft_run or {}).get("job_id") == job_id:
                self.draft_run = None
            if self.same_account(account):
                if outcome["ok"]:
                    done(outcome["result"])
                else:
                    self.toast.setText("LocForge did not finish")
                    error(self, outcome["error"])
                if self.page == "Translate":
                    self.refresh_page()
            QTimer.singleShot(0, self.next_locforge_task)

        self.run_async(run, finished)

    def job_target(self, job):
        """(project, document) for LocForge commands, or None before the job was sent."""
        details = (job or {}).get("details") or {}
        if not details.get("locforge_document"):
            return None
        project = details.get("locforge_project_id") or details.get("locforge_project") or ""
        return str(project), int(details["locforge_document"])

    # Page -------------------------------------------------------------------------------------

    def show_translate(self):
        self.check_locforge()
        self.refresh_progress()
        jobs = TR.visible(self.data["ticket"], self.translate_filter)
        if self.translate_job not in {j["id"] for j in jobs}:
            self.translate_job = jobs[0]["id"] if jobs else None
        which = combo(list(TR.FILTERS), self.translate_filter)
        which.setAccessibleName("Show jobs")
        fit_combo_width(which)
        which.currentIndexChanged.connect(lambda: self.filter_jobs(which.currentData()))
        open_lf = button("Open LocForge", lambda: self.open_job_in_locforge(None), "external-link-alt")
        self.work_layout.addWidget(
            row(
                label("Show", "muted"),
                which,
                *self.locforge_state(),
                None,
                open_lf,
                button(
                    "From template…",
                    lambda: self.new_from_template(group="Translation"),
                    "clone",
                ),
                button("New job…", lambda: self.new_jobs(), "plus", True),
            )
        )
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.job_list = JobList(self, jobs)
        self.job_list.setMinimumWidth(340)
        split.addWidget(self.job_list)
        split.addWidget(self.job_panel(self.find_ticket(self.translate_job)))
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([600, 400])
        self.work_layout.addWidget(split, 1)

    def locforge_state(self):
        status = self.locforge_status
        if status is None:
            state = label("Checking LocForge…", "muted")
        elif status["ok"]:
            state = label(
                "LocForge " + status["version"] + " · " + plural(len(status["projects"]), "project"), "muted"
            )
            state.setToolTip("Workspace: " + status["workspace"])
        else:
            state = label("LocForge is not available", "warning")
            state.setToolTip(status["error"])
        state.setAccessibleName("LocForge state")
        parts = [state]
        if status is not None and not status["ok"]:
            parts.append(button("Set up…", self.open_translation_settings, "cog"))
        again = button("", lambda: self.check_locforge(force=True), "sync-alt")
        again.setToolTip("Check LocForge again and refresh the jobs' progress")
        again.setAccessibleName("Check LocForge")
        again.clicked.connect(lambda: self.refresh_progress(force=True))
        parts.append(again)
        return parts

    def open_translation_settings(self):
        self.settings_section = "integrations"
        self.navigate("Settings")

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

    def job_panel(self, job):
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
        bl.addWidget(self.locforge_actions(job, running))
        bl.addWidget(self.job_actions(job))
        if running:
            busy = label(running + " DayFrame waits for LocForge before closing.", "muted")
            busy.setObjectName("translateBusy")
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

    def locforge_actions(self, job, running):
        target = self.job_target(job)
        ready = not running
        if not target:
            send = button("Send to LocForge", lambda: self.send_job(job["id"]), "paper-plane", True)
            has_source = TR.source_file(self.data["file"], job["id"]) is not None
            send.setEnabled(ready and has_source)
            send.setToolTip(
                "Imports the job's file into LocForge and runs Translate"
                if has_source
                else "Add the file to translate first (Add source file)."
            )
            return row(send, None)
        open_lf = button(
            "Open in LocForge", lambda: self.open_job_in_locforge(job["id"]), "external-link-alt", True
        )
        again = button("Translate", lambda: self.rerun_translate(job["id"]), "language")
        again.setToolTip("Run LocForge's Translate again: memory, glossary and rules fill empty lines")
        check = button("Run QA", lambda: self.qa_job(job["id"]), "spell-check")
        export = button("Export", None, "file-export")
        menu = QMenu(export)
        menu.addAction(icon("file-export"), "Export the translation", lambda: self.export_job(job["id"]))
        menu.addAction(
            icon("check-double"), "Export approved lines only", lambda: self.export_job(job["id"], True)
        )
        export.setMenu(menu)
        resend = button("", lambda: self.send_job(job["id"]), "file-import")
        resend.setToolTip("Send the job's newest source file again; LocForge keeps the work done")
        resend.setAccessibleName("Send the source again")
        drafting = (self.draft_run or {}).get("job_id") == job["id"]
        if drafting:
            draft = button("Stop drafting", self.stop_draft, "stop")
        else:
            draft = button("Draft with local AI", lambda: self.draft_job(job["id"]), "robot")
            draft.setToolTip(
                "The local model drafts the lines that still need translating, a few at a time, into "
                "LocForge's proposals inbox. Nothing is approved until you accept it in LocForge."
            )
        for widget in (again, check, export, draft, resend):
            widget.setEnabled(ready or widget is draft and drafting)
        return row(open_lf, again, check, export, draft, resend, None)

    def job_actions(self, job):
        timer = button(
            "Start timer",
            lambda: self.execute("timer.action", {"action": "start", "ticket_id": job["id"]}),
            "play",
        )
        plan = button("Plan time", lambda: self.plan_job_time(job["id"]), "calendar-plus")
        plan.setToolTip("Add a work block in free work time before the deadline")
        ticket = button("Open ticket", lambda: self.open_ticket_details(job["id"]), "file-alt")
        follow = button("Follow-ups…", lambda: self.job_follow_ups(job), "sitemap")
        follow.setToolTip("Add review, delivery or waiting-for-feedback tickets under this job")
        if job["status"] == "done":
            finish = button("Reopen", lambda: self.reopen_job(job["id"]), "undo")
        else:
            finish = button("Mark delivered", lambda: self.mark_delivered(job["id"]), "check")
        return row(timer, plan, ticket, follow, None, finish)

    def job_follow_ups(self, job):
        """Tickets under a translation job from a template, filled in from the job."""
        details = job.get("details") or {}
        values = {"document": job["title"], "client": details.get("client", ""), "subject": job["title"]}
        values["person"] = values["client"]
        return self.new_from_template(
            parent_ticket=job, values=values, group="Translation", chosen="translation-delivery"
        )

    def job_form(self, job):
        """The job's own fields, its deadline and estimate; Save job keeps LocForge's numbers."""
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

    # Editing ----------------------------------------------------------------------------------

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
        # LocForge's numbers may have changed since the form opened: keep the current ones.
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
            job["title"] + " leaves the Translate page. Its LocForge document stays in LocForge.",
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

    # New jobs ---------------------------------------------------------------------------------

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
                "LocForge cannot read "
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
        lf = self.locforge() if self.locforge_ready() else None
        account = self.data["account"]["id"]
        self.toast.setText("Reading " + plural(len(files), "file") + "…")

        def done(analyses):
            if not self.same_account(account):
                return
            if unreadable:
                self.toast.setText("Skipped files LocForge cannot read: " + ", ".join(unreadable))
            QTimer.singleShot(0, lambda: self.confirm_jobs(analyses))

        self.run_async(lambda: [analyse_file(p, lf) for p in files], done, guard=False)

    def confirm_jobs(self, analyses):
        if not self.data or not self.leave_editor():
            return
        ready = self.locforge_ready()
        note = "" if ready else "LocForge is not available. Send the jobs later from the Translate page."
        dialog = JobIntakeDialog(
            self, analyses, (self.locforge_status or {}).get("projects", []), ready, note
        )
        if dialog.exec() == QDialog.Accepted:
            self.create_jobs(dialog.values())

    def create_jobs(self, values):
        """Save the jobs, their source files and work blocks together, then send them if asked."""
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
            self.translate_filter = "open"
            self.translate_job = created[0]
            self.refresh_page()
            self.tick()
            self.undo_action = lambda: self.save_tickets([{"id": i, "archived": 1} for i in created])
            self.toast.setText("Added " + plural(len(created), "translation job") + " · Ctrl+Z to undo")
            if values["send"]:
                for job_id in created:
                    self.send_job(job_id)

        self.run_async(work, done)

    # LocForge actions -------------------------------------------------------------------------

    def send_job(self, job_id):
        if self.find_ticket(job_id):
            self.locforge_task(job_id, "Sending to LocForge…", lambda: self.prepare_send(job_id))

    def prepare_send(self, job_id):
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
        lf = self.locforge(job)
        path = self.store.file_copy(source["id"])
        tickets = self.data["ticket"]
        project_name = (
            details.get("locforge_project")
            or TR.project_for_client(tickets, details.get("client"))
            or TR.safe_project_name(details.get("client"), NEW_PROJECT_NAME)
        )
        sent = self.job_target(job)
        project_id = details.get("locforge_project_id") if sent else None
        current = sent[1] if sent else None
        linked = TR.linked_documents(tickets, lf.workspace, job_id)
        day = D.day_key(self.data["settings"]["timezone"])
        direction, kit = details["direction"], TR.kit(details.get("document_type"))

        def work():
            return LF.send_document(
                lf, path, project_name, direction, kit, source["sha256"], current, linked, day, project_id
            )

        def done(result):
            job = self.find_ticket(job_id)
            if not job:
                return
            fresh = dict(job.get("details") or {})
            fresh.update(
                {
                    "locforge_project": result["project"]["name"],
                    "locforge_project_id": result["project"]["id"],
                    "locforge_document": result["document"],
                    "locforge_workspace": str(lf.workspace),
                    **result["progress"],
                }
            )
            patch = {"id": job_id, "details": fresh}
            steps = TR.tick_step(job["checklist"], "Send to LocForge")
            if steps:
                patch["checklist"] = steps
            if job["status"] in ("inbox", "ready"):
                patch["status"] = "doing"
            if not self.execute("ticket.save", patch, refresh=False):
                return
            if result["created"]:
                self.locforge_checked = 0.0
            message = "Sent to LocForge: " + result["project"]["name"] + " · " + result["name"]
            if result["created"]:
                message += " (new project)"
            if not result["imported"]:
                message += " · linked the document LocForge already had"
            elif current and any(result["changes"].values()):
                message += " · %(added)d added, %(changed)d changed, %(removed)d removed" % result["changes"]
            self.toast.setText(message)

        return work, done

    def save_progress(self, job_id, progress, extra=None, checklist=None):
        job = self.find_ticket(job_id)
        if not job:
            return False
        details = {**(job.get("details") or {}), **progress, **(extra or {})}
        patch = {"id": job_id}
        if details != job.get("details"):
            patch["details"] = details
        if checklist:
            patch["checklist"] = checklist
        return len(patch) == 1 or bool(self.execute("ticket.save", patch, refresh=False))

    def rerun_translate(self, job_id):
        if self.job_target(self.find_ticket(job_id)):
            self.locforge_task(job_id, "Running Translate…", lambda: self.prepare_rerun_translate(job_id))

    def prepare_rerun_translate(self, job_id):
        job = self.find_ticket(job_id)
        target = self.job_target(job)
        if not target:
            return None
        lf = self.locforge(job)

        def work():
            result = lf.translate(*target)
            return result, lf.stats(*target)

        def done(value):
            result, stats = value
            self.save_progress(job_id, LF.progress_fields(stats))
            applied = int((result.get("summary") or {}).get("applied", 0))
            self.toast.setText(
                "Translate filled " + plural(applied, "line") + " from memory, glossary and rules."
            )

        return work, done

    def qa_job(self, job_id):
        if self.job_target(self.find_ticket(job_id)):
            self.locforge_task(job_id, "Running QA…", lambda: self.prepare_qa_job(job_id))

    def prepare_qa_job(self, job_id):
        job = self.find_ticket(job_id)
        target = self.job_target(job)
        if not target:
            return None
        lf = self.locforge(job)

        def work():
            return lf.qa(*target), lf.stats(*target)

        def done(value):
            qa, stats = value
            issues = qa["issues"]
            serious = issues.get("blocker", 0) + issues.get("error", 0)
            current = self.find_ticket(job_id)
            steps = TR.tick_step(current["checklist"], "Run QA") if current and not serious else None
            self.save_progress(job_id, LF.progress_fields(stats), {"qa_issues": qa["total"]}, steps)
            if not qa["total"]:
                self.toast.setText("QA found no issues.")
                return
            parts = [plural(issues[k], k) for k in ("blocker", "error", "warning") if issues.get(k)]
            self.toast.setText("QA: " + ", ".join(parts) + ". Fix them in LocForge.")

        return work, done

    def export_job(self, job_id, approved_only=False):
        if self.job_target(self.find_ticket(job_id)):
            self.locforge_task(job_id, "Exporting…", lambda: self.prepare_export(job_id, approved_only))

    def prepare_export(self, job_id, approved_only):
        job = self.find_ticket(job_id)
        target = self.job_target(job)
        if not target:
            return None
        lf = self.locforge(job)

        def work():
            folder = Path(tempfile.mkdtemp(prefix="dayframe-export-"))
            try:
                written, skipped = lf.export(*target, folder, approved_only)
                files = [(p.name, p.read_bytes()) for p in written if p.is_file()]
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            large = [name for name, content in files if len(content) > D.MAX_FILE_BYTES]
            if large:
                raise ValueError(
                    f"The exported file is larger than the {D.MAX_FILE_BYTES // (1024 * 1024)} MB limit: "
                    + ", ".join(large)
                )
            return files, skipped

        def done(value):
            files, skipped = value
            if not files:
                self.toast.setText("LocForge exported no file for this job.")
                return
            items = [
                {
                    "content": content,
                    "name": name,
                    "owner_kind": "ticket",
                    "owner_id": job_id,
                    "role": "output",
                }
                for name, content in files
            ]
            if not self.execute("file.add_many", {"files": items}, refresh=False):
                return
            current = self.find_ticket(job_id)
            steps = TR.tick_step(current["checklist"], "Export") if current else None
            if steps:
                self.execute("ticket.save", {"id": job_id, "checklist": steps}, refresh=False)
            message = "Exported " + ", ".join(name for name, _ in files) + " to the job's files"
            if skipped:
                message += " (" + plural(len(skipped), "line") + " kept the source text)"
            self.toast.setText(message + ". Drag it out or use Save a copy.")

        return work, done

    # Drafts from the local model (D-097) ---------------------------------------------------------

    def draft_job(self, job_id):
        if self.draft_run:
            self.toast.setText("The local AI is already drafting a job.")
            return
        if self.job_target(self.find_ticket(job_id)):
            self.locforge_task(job_id, "Drafting with local AI…", lambda: self.prepare_draft(job_id))

    def prepare_draft(self, job_id):
        job = self.find_ticket(job_id)
        target = self.job_target(job)
        if not target:
            return None
        details = job.get("details") or {}
        lf = self.locforge(job)
        client = self.ai_client()
        stop = threading.Event()
        run = {"job_id": job_id, "client": client, "stop": stop, "done": 0, "total": 0}
        direction, kit = details.get("direction", ""), TR.kit(details.get("document_type"))

        def progress(done, total):
            run["done"], run["total"] = done, total

        def work():
            return DR.draft(lf, client, *target, direction, kit, stop.is_set, progress)

        def done(result):
            self.toast.setText(DR.summary(result))

        self.draft_run = run
        timer = self.__dict__.get("_draft_timer")
        if timer is None:
            timer = self.__dict__["_draft_timer"] = QTimer(self)
            timer.timeout.connect(self.draft_tick)
        timer.start(1000)
        return work, done

    def draft_tick(self):
        run = self.draft_run
        if not run:
            self.__dict__["_draft_timer"].stop()
            return
        if not run["total"] or run["stop"].is_set():
            return
        text = "Drafting with local AI: %d of %d lines…" % (run["done"], run["total"])
        if self.translate_running.get(run["job_id"]) != text:
            self.translate_running[run["job_id"]] = text
            busy = self.findChild(QLabel, "translateBusy")
            if busy is not None and self.translate_job == run["job_id"]:
                busy.setText(text + " DayFrame waits for LocForge before closing.")

    def stop_draft(self, quiet=False):
        """Stop drafting after the lines in progress; closing and logging out stop it too."""
        run = self.draft_run
        if not run:
            return
        run["stop"].set()
        run["client"].abort()
        if not quiet:
            self.toast.setText("Stopping the local AI…")

    def open_job_in_locforge(self, job_id):
        job = self.find_ticket(job_id) if job_id else None
        try:
            self.locforge(job).open_gui()
        except (LF.LocForgeError, ValueError, OSError) as exc:
            error(self, exc)
            return
        details = (job or {}).get("details") or {}
        where = ""
        if details.get("locforge_document"):
            where = ": open " + details.get("locforge_project", "the project") + " and its document there"
        self.toast.setText("Opening LocForge" + where + ".")

    # Progress ---------------------------------------------------------------------------------

    def refresh_progress(self, force=False):
        """Read every open sent job's progress from LocForge, one call per project, now and then."""
        if self.translate_progress_busy or not self.data:
            return
        if not force and time.time() - self.translate_progress_at < PROGRESS_EVERY:
            return
        if not force and self.locforge_status is not None and not self.locforge_status.get("ok"):
            return
        groups, where = {}, {}
        for job in TR.jobs(self.data["ticket"]):
            target = self.job_target(job)
            if not target or job["status"] == "done" or job["id"] in self.translate_running:
                continue
            try:
                lf = self.locforge(job)
            except ValueError:
                continue
            key = str(lf.workspace).casefold()
            groups.setdefault(key, (lf, []))[1].append(target[0])
            where[job["id"]] = (key, target[1])
        self.translate_progress_at = time.time()
        if not groups:
            return
        self.translate_progress_busy = True
        account = self.data["account"]["id"]

        def work():
            result = {}
            for key, (lf, projects) in groups.items():
                try:
                    result[key] = LF.progress_of(lf, projects)
                except Exception:
                    continue  # LocForge missing or busy: try again later.
            return result

        def done(result):
            self.translate_progress_busy = False
            if not self.same_account(account):
                return
            patches = []
            for job_id, (key, document) in where.items():
                job = self.find_ticket(job_id)
                progress = result.get(key, {}).get(document)
                if not job or not progress or job_id in self.translate_running:
                    continue
                details = {**(job.get("details") or {}), **progress}
                if details != job.get("details"):
                    patches.append({"id": job_id, "details": details})
            if not patches:
                return
            self.save_tickets(patches, refresh=self.page == "Translate", quiet=True)

        self.run_async(work, done, guard=False)
