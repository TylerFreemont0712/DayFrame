"""Translate page: drafts by the local AI (D-132).

Draft with local AI asks which lines (those of a job's document that still need translating,
the lines the editor shows, or the line open) and which model or LLMLauncher mode writes them;
choosing one that is not in memory asks LLMLauncher to load it. The run goes on in a worker with
its own workbench connection as `ai:<model>`, a few lines at a time, with Stop; every draft waits
in Proposals for the owner.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout

from ...core import translation as TR
from ...integrations import drafts as DR
from ...integrations import llm
from ...integrations import workbench as W
from ..widgets import FormDialog, button, error, label

TICK_MS = 400


class DraftDialog(FormDialog):
    """Which lines and which model; choices are (key, text) pairs, models the server's list."""

    def __init__(self, window, choices, status, default_model):
        super().__init__(window, "Draft with local AI")
        self.resize(520, 260)
        form = QFormLayout()
        self.lines = QComboBox()
        self.lines.setAccessibleName("Lines to draft")
        for key, text in choices:
            self.lines.addItem(text, key)
        form.addRow("Lines", self.lines)
        self.model = QComboBox()
        self.model.setAccessibleName("Model")
        states = status.get("states") or {}
        current = status.get("model") or default_model
        self.model.addItem("The model in use (%s)" % (current or "the one loaded"), "")
        for name in status.get("models") or []:
            mark = {"loaded": "● ", "": "● ", "loading": "◐ "}.get(states.get(name, ""), "")
            self.model.addItem(mark + name, name)
        self.model.setToolTip("● is in memory; choosing another asks LLMLauncher to load it first.")
        form.addRow("Model", self.model)
        self.layout.addLayout(form)
        note = label(
            "The local AI drafts each line with its glossary terms, memory matches and the lines around "
            "it. Drafts wait for you in Proposals; nothing is approved until you accept it.",
            "muted",
        )
        note.setWordWrap(True)
        self.layout.addWidget(note)
        if not status.get("running"):
            down = label(
                "The local AI server is not answering: "
                + (status.get("error") or "start LLMLauncher first."),
                "warning",
            )
            down.setWordWrap(True)
            self.layout.addWidget(down)
        self.finish_form()
        self.buttons.button(QDialogButtonBox.Save).setText("Draft")

    def values(self):
        return self.lines.currentData(), self.model.currentData()


class TranslateDrafts:
    draft_run = None

    def draft_key(self, document_id):
        job = self.job_for_document(document_id)
        return job["id"] if job else "document:%s" % document_id

    def draft_button(self, job):
        target = self.job_target(job)
        if not target:
            return None
        return self.draft_control(target[1], lambda: self.draft_job(job["id"]))

    def draft_document_button(self, doc):
        return self.draft_control(doc["id"], lambda: self.draft_document(doc))

    def draft_control(self, document_id, start):
        run = self.draft_run
        if run and run["document"] == document_id:
            stop = button("Stop drafting", lambda: self.stop_draft(), "stop")
            stop.setEnabled(not run["stop"].is_set())
            return stop
        draft = button("Draft with local AI", start, "robot")
        draft.setToolTip("The local AI drafts the lines still to translate; drafts wait in Proposals")
        draft.setEnabled(self.draft_run is None and getattr(self, "fit_job", None) is None)
        return draft

    def draft_job(self, job_id):
        job = self.find_ticket(job_id)
        target = self.job_target(job)
        if not target:
            return
        kit = TR.kit((job.get("details") or {}).get("document_type"))
        self.start_draft(target[0], target[1], [("todo", "Lines of this job still to translate")], kit)

    def draft_document(self, doc):
        choices = [("todo", "Lines of this document still to translate")]
        shown = [r["id"] for r in getattr(self, "translate_rows", []) if r["status"] != "approved"]
        if self.translate_line_filter != "all" or self.translate_search:
            choices.append(("shown", "The %d lines shown that are not approved" % len(shown)))
        current = self.__dict__.get("translate_segment")
        if current:
            choices.append(("line", "Only the line open"))
        job = self.job_for_document(doc["id"])
        kit = TR.kit((job.get("details") or {}).get("document_type")) if job else "game"
        self.start_draft(doc["project_id"], doc["id"], choices, kit, shown=shown, line=current)

    def start_draft(self, project_id, document_id, choices, kit, shown=(), line=None):
        if (
            self.draft_run is not None
            or getattr(self, "fit_job", None) is not None
            or not self.leave_editor()
        ):
            return
        if self.scans_running:
            error(self, "next-ocr is reading a scan with the graphics card; draft when it is done.")
            return
        settings = self.data["settings"]
        status = self.assistant_status or {}
        if not status.get("models"):
            try:
                status = llm.Client(settings["aiUrl"], settings["aiModel"]).status()
            except (ValueError, llm.LocalModelError) as exc:
                status = {"running": False, "error": str(exc)}
        dialog = DraftDialog(self, choices, status, settings["aiModel"])
        if dialog.exec() != QDialog.Accepted:
            return
        which, model = dialog.values()
        chosen = model or status.get("model") or settings["aiModel"]
        try:
            client = llm.Client(settings["aiUrl"], model or settings["aiModel"])
        except ValueError as exc:
            error(self, exc)
            return
        segment_ids = {"shown": list(shown), "line": [line] if line else None}.get(which)
        key = self.draft_key(document_id)
        run = {"document": document_id, "key": key, "stop": threading.Event(), "client": client}
        run.update(
            done=0, total=0, loading=bool(model and status.get("states", {}).get(model) not in ("", "loaded"))
        )
        self.draft_run = run
        root, account = self.store.root, dict(self.store.account)
        actor = W.ai_actor(chosen)

        def progress(done, total):
            run["done"], run["total"] = done, total

        def work():
            if run["loading"]:
                client.load_model(model)
            wb = W.open_workbench(root, account, actor)
            try:
                lines, waiting = DR.todo(wb, project_id, document_id=document_id, segment_ids=segment_ids)
                run["total"] = len(lines)
                result = DR.draft(
                    wb, client, project_id, lines, kit=kit, cancelled=run["stop"].is_set, progress=progress
                )
                return result, waiting
            finally:
                wb.close()

        def finished(value):
            self.end_draft(run)
            result, waiting = value
            self.note_document_progress(document_id)
            self.toast.setText(DR.summary(result, waiting))
            self.refresh_page()

        def failed(message):
            self.end_draft(run)
            self.refresh_page()
            error(self, message)

        self.translate_running[key] = "Asking the local AI…"
        timer = QTimer(self)
        timer.setInterval(TICK_MS)
        timer.timeout.connect(lambda: self.draft_tick(run))
        timer.start()
        run["timer"] = timer
        self.refresh_page()
        self.run_task(work, finished, failed)

    def draft_tick(self, run):
        if run is not self.draft_run:
            return
        if run["stop"].is_set():
            text = "Stopping after the lines in progress…"
        elif run["loading"] and not run["done"]:
            text = "Loading the model, then drafting…"
        elif run["total"]:
            text = "Drafting with the local AI: %d of %d lines" % (run["done"], run["total"])
        else:
            text = "Asking the local AI…"
        if self.translate_running.get(run["key"]) == text:
            return
        self.translate_running[run["key"]] = text
        self.busy_tick()

    def stop_draft(self, quiet=False):
        """Stop the local AI after the lines in progress; closing and logging out stop it too."""
        run = self.draft_run
        if not run:
            return
        run["stop"].set()
        run["client"].abort()
        if not quiet:
            self.toast.setText("Stopping the local AI…")
            self.draft_tick(run)
            self.refresh_page()

    def end_draft(self, run):
        timer = run.pop("timer", None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        self.translate_running.pop(run["key"], None)
        if self.draft_run is run:
            self.draft_run = None
