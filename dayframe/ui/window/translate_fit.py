"""Translate page, the Fit tab (D-139).

Fit to layout runs the fit for a PowerPoint, Word or Excel document in a worker: Office measures
the translated copy, the run takes spacing, box and font steps within the project's limits and has
the local AI shorten what still does not fit. Its changes wait here, grouped by slide, page or
cell with a picture before and after, until the owner accepts or undoes them, a group at a time or
one change at a time. Accepted layout changes are written into every export; accepted wording is
the line's translation. Limits… sets how far each kind of change may go for the project.
"""

from __future__ import annotations

import shutil
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...integrations import fitting as FT
from ...integrations import llm, officefit
from ...integrations import workbench as W
from ...translate.errors import TranslateError
from ...translate.fit.model import KIND_NAMES, KINDS
from ..code_dialogs import confirm
from ..widgets import FormDialog, button, combo, error, fit_combo_width, label, panel, row, scroll

TICK_MS = 400
PICTURE_WIDTH = 420
FORMAT_NAMES = {"pptx": "PowerPoint", "docx": "Word", "xlsx": "Excel"}
GROUP_NAMES = {"pptx": "slide", "docx": "page", "xlsx": "cell"}
SHORT_NAMES = {"spacing": "Spacing", "box": "Box", "font": "Font", "wording": "Wording"}


class FitDialog(FormDialog):
    """Whether the local AI shortens wording, and which model."""

    def __init__(self, window, status, default_model, limits):
        super().__init__(window, "Fit to layout")
        self.resize(540, 280)
        form = QFormLayout()
        self.wording = QCheckBox("Shorten lines that still do not fit with the local AI")
        self.wording.setChecked("wording" in limits.kinds)
        self.wording.setEnabled("wording" in limits.kinds)
        form.addRow("Wording", self.wording)
        self.model = QComboBox()
        self.model.setAccessibleName("Model")
        states = status.get("states") or {}
        current = status.get("model") or default_model
        self.model.addItem("The model in use (%s)" % (current or "the one loaded"), "")
        for name in status.get("models") or []:
            mark = {"loaded": "● ", "": "● ", "loading": "◐ "}.get(states.get(name, ""), "")
            self.model.addItem(mark + name, name)
        self.model.setToolTip("● is in memory; choosing another asks LLMLauncher to load it first.")
        self.wording.toggled.connect(self.model.setEnabled)
        self.model.setEnabled(self.wording.isChecked())
        form.addRow("Model", self.model)
        self.layout.addLayout(form)
        allowed = ", ".join(KIND_NAMES[k].lower() for k in KINDS if k in limits.kinds) or "nothing"
        note = label(
            "Office measures the translated copy; the run changes %s within the project's limits and "
            "measures again. Every change waits for you on this tab with the %s before and after; "
            "nothing reaches the export until you accept it." % (allowed, "slide or page"),
            "muted",
        )
        note.setWordWrap(True)
        self.layout.addWidget(note)
        if "wording" in limits.kinds and not status.get("running"):
            down = label(
                "The local AI server is not answering: "
                + (status.get("error") or "start LLMLauncher first, or fit the layout only."),
                "warning",
            )
            down.setWordWrap(True)
            self.layout.addWidget(down)
        self.finish_form()
        self.buttons.button(QDialogButtonBox.Save).setText("Fit")

    def values(self):
        return self.wording.isChecked(), self.model.currentData()


class LimitsDialog(FormDialog):
    """How far the fit may go in this project."""

    def __init__(self, window, limits):
        super().__init__(window, "Fit limits")
        self.resize(500, 420)
        form = QFormLayout()
        self.kinds = {}
        for kind in KINDS:
            box = QCheckBox(
                {
                    "spacing": "Tighter line spacing and inner margins",
                    "box": "Bigger or moved boxes, wider columns, taller rows",
                    "font": "Smaller font",
                    "wording": "Shorter wording (local AI)",
                }[kind]
            )
            box.setChecked(kind in limits.kinds)
            self.kinds[kind] = box
            form.addRow("Changes" if kind == KINDS[0] else "", box)
        self.font_floor = self.percent(limits.font_floor, 50, 100)
        form.addRow("Font down to", self.font_floor)
        self.min_size = QDoubleSpinBox()
        self.min_size.setRange(4, 40)
        self.min_size.setSingleStep(0.5)
        self.min_size.setSuffix(" pt")
        self.min_size.setValue(limits.min_size)
        form.addRow("Never below", self.min_size)
        self.spacing_floor = self.percent(limits.spacing_floor, 50, 100)
        form.addRow("Line spacing down to", self.spacing_floor)
        self.margin_floor = self.percent(limits.margin_floor, 0, 100)
        form.addRow("Margins down to", self.margin_floor)
        self.gap = QDoubleSpinBox()
        self.gap.setRange(0, 36)
        self.gap.setSuffix(" pt")
        self.gap.setValue(limits.gap)
        form.addRow("Space kept round boxes", self.gap)
        self.keep_pages = QCheckBox("A Word document keeps its number of pages")
        self.keep_pages.setChecked(limits.keep_pages)
        form.addRow("Word", self.keep_pages)
        self.spill_ok = QCheckBox("Excel text may run into an empty cell beside it")
        self.spill_ok.setChecked(limits.spill_ok)
        form.addRow("Excel", self.spill_ok)
        self.layout.addLayout(form)
        self.finish_form()

    @staticmethod
    def percent(value, low, high):
        box = QSpinBox()
        box.setRange(low, high)
        box.setSuffix("%")
        box.setValue(round(value * 100))
        return box

    def values(self):
        return {
            "kinds": [k for k, box in self.kinds.items() if box.isChecked()],
            "font_floor": self.font_floor.value() / 100,
            "min_size": self.min_size.value(),
            "spacing_floor": self.spacing_floor.value() / 100,
            "margin_floor": self.margin_floor.value() / 100,
            "gap": self.gap.value(),
            "keep_pages": self.keep_pages.isChecked(),
            "spill_ok": self.spill_ok.isChecked(),
        }


def local_time(stamp):
    """A workbench timestamp (naive UTC) as local time, to the minute."""
    import datetime as dt

    try:
        when = dt.datetime.fromisoformat(str(stamp)).replace(tzinfo=dt.UTC).astimezone()
    except ValueError:
        return str(stamp)[:16]
    return when.strftime("%Y-%m-%d %H:%M")


def run_author(actor):
    kind, _, name = (actor or "").partition(":")
    if kind == "ai":
        return "with the local AI (%s)" % name
    if actor == "system:fit":
        return "layout only"
    return "by " + name


def change_text(row):
    """What a change does, in a line."""
    change = row["change"] or {}
    if row["kind"] == "wording":
        before = (change.get("before") or {}).get("target") or ""
        after = (change.get("values") or {}).get("target") or ""
        return "%s\n→ %s" % (before, after)
    return change.get("note") or KIND_NAMES.get(row["kind"], row["kind"])


class TranslateFit:
    fit_job = None

    def fit_key(self, document_id):
        return "fit:%s" % document_id

    def fit_documents(self, wb, project):
        return [d for d in wb.list_documents(project["id"]) if wb.fit_format(d["id"])]

    def open_fit(self, document_id):
        """Show a document on the Fit tab."""
        if not self.leave_editor():
            return
        self.__dict__["translate_fit_doc"] = document_id
        wb = self.workbench()
        if wb is not None:
            try:
                self.__dict__["translate_project"] = wb.get_document(document_id)["project_id"]
            except TranslateError:
                pass
        self.open_translate("Fit")

    def fit_open_document(self):
        wb = self.workbench()
        document_id = self.__dict__.get("translate_doc")
        if wb is None or not document_id or not wb.fit_format(document_id):
            self.toast.setText("Open a PowerPoint, Word or Excel document in the Editor first.")
            return
        self.open_fit(document_id)

    # The tab -------------------------------------------------------------------------------------

    def show_translate_fit(self):
        wb = self.workbench()
        project = self.workbench_project()
        if project is None:
            self.work_layout.addWidget(label("No translation projects yet.", "muted"))
            self.work_layout.addStretch()
            return
        documents = self.fit_documents(wb, project)
        limits_button = button("Limits…", lambda: self.edit_fit_limits(project["id"]), "sliders-h")
        limits_button.setToolTip(
            "How far the fit may change spacing, boxes, fonts and wording in this project"
        )
        if not documents:
            self.work_layout.addWidget(
                row(label("Project", "muted"), self.project_picker(), None, limits_button)
            )
            hint = label(
                "This project has no PowerPoint, Word or Excel documents. Fit to layout measures them in "
                "Office with their translations and fixes what does not fit.",
                "muted",
            )
            hint.setWordWrap(True)
            self.work_layout.addWidget(hint)
            self.work_layout.addStretch()
            return
        chosen = self.__dict__.get("translate_fit_doc")
        doc = next((d for d in documents if d["id"] == chosen), documents[0])
        self.__dict__["translate_fit_doc"] = doc["id"]
        fmt = wb.fit_format(doc["id"])
        picker = combo([(d["id"], d["name"]) for d in documents], doc["id"])
        picker.setAccessibleName("Document to fit")
        fit_combo_width(picker)
        picker.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.choose_fit_document(picker.currentData()))
        )
        pending = wb.fit_changes(doc["id"])
        accept_all = button(
            "Accept all", lambda: self.accept_fit_changes([r["id"] for r in pending]), "check-double"
        )
        accept_all.setEnabled(bool(pending) and self.fit_job is None)
        controls = [label("Project", "muted"), self.project_picker(), picker, None, limits_button]
        if pending:
            controls.append(accept_all)
        controls.append(self.fit_control(doc, fmt))
        self.work_layout.addWidget(row(*controls))
        if self.fit_key(doc["id"]) in self.translate_running:
            self.busy_lines([self.fit_key(doc["id"])])
        if not officefit.available(fmt):
            note = label("Fitting needs %s on this computer." % FORMAT_NAMES[fmt], "warning")
            self.work_layout.addWidget(note)
        run = wb.fit_run(doc["id"])
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.fit_summary(run, fmt))
        if run and run["status"] != "running":
            left = (run["summary"] or {}).get("left") or []
            if left:
                layout.addWidget(self.fit_left(wb, left))
        layout.addWidget(self.fit_groups(wb, doc, run, pending, fmt))
        accepted = [r for r in wb.fit_changes(doc["id"], ("accepted",)) if r["kind"] != "wording"]
        if accepted:
            layout.addWidget(self.fit_accepted(accepted))
        layout.addStretch()
        self.work_layout.addWidget(scroll(page), 1)

    def fit_control(self, doc, fmt):
        job = self.fit_job
        if job and job["document"] == doc["id"]:
            stop = button("Stop", self.stop_fit, "stop")
            stop.setEnabled(not job["stop"].is_set())
            return stop
        start = button("Fit to layout", lambda: self.start_fit(doc), "expand", True)
        start.setToolTip(
            "Measure the translated document in %s and fix what does not fit" % FORMAT_NAMES[fmt]
        )
        start.setEnabled(self.fit_job is None and self.draft_run is None and officefit.available(fmt))
        return start

    def choose_fit_document(self, document_id):
        if document_id != self.__dict__.get("translate_fit_doc"):
            self.__dict__["translate_fit_doc"] = document_id
            self.refresh_page()

    def fit_summary(self, run, fmt):
        if run is None:
            text = (
                "Not fitted yet. Fit to layout measures each %s with its translation and changes what "
                "does not fit; you review every change here." % GROUP_NAMES[fmt]
            )
            hint = label(text, "muted")
            hint.setWordWrap(True)
            return hint
        summary = run["summary"] or {}
        when = local_time(run.get("finished_at") or run["created_at"])
        status = {"running": "Running", "stopped": "Stopped", "failed": "Failed"}.get(
            run["status"], "Last run"
        )
        text = "%s %s, %s. %s" % (status, when, run_author(run["actor"]), FT.report(summary))
        note = label(text, "warning" if run["status"] == "failed" else "muted")
        note.setWordWrap(True)
        note.setAccessibleName("Fit run")
        return note

    def fit_left(self, wb, left):
        box, bl = panel("Still does not fit")
        for item in left[:40]:
            text = "%s: %s" % (item["key"], item.get("note") or item.get("problem"))
            line = label(text, "warning")
            line.setWordWrap(True)
            segments = item.get("segments") or []
            if segments:
                bl.addWidget(
                    row(
                        line,
                        None,
                        button(
                            "Open the line",
                            lambda _checked=False, s=segments[0]: self.open_fit_line(s),
                            "edit",
                        ),
                    )
                )
            else:
                bl.addWidget(line)
        hint = label(
            "Raise the limits, edit these lines yourself, or fit again with the local AI running.", "muted"
        )
        hint.setWordWrap(True)
        bl.addWidget(hint)
        return box

    def fit_groups(self, wb, doc, run, pending, fmt):
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        if not pending:
            if run is not None and run["status"] == "done":
                layout.addWidget(label("Nothing waits for review.", "muted"))
            return holder
        groups = {}
        for change in pending:
            place = change["place"] or {}
            key = place.get("group") or change["container"]
            groups.setdefault(key, {"label": place.get("label") or change["container"], "rows": []})
            groups[key]["rows"].append(change)
        pictures = ((run or {}).get("summary") or {}).get("pictures") or {}
        folder = W.fit_pictures(self.store.root, self.store.account["id"]) / str(run["id"]) if run else None
        for key in sorted(groups):
            group = groups[key]
            box, bl = panel(group["label"])
            drawn = pictures.get(key) or {}
            if folder is not None and (drawn.get("before") or drawn.get("after")):
                bl.addWidget(row(self.fit_picture(folder, drawn.get("before"), "Before"),
                                 self.fit_picture(folder, drawn.get("after"), "After"), None))  # fmt: skip
            containers = {}
            for change in group["rows"]:
                containers.setdefault(change["container"], []).append(change)
            for rows in containers.values():
                excerpt = (rows[0]["place"] or {}).get("text")
                if excerpt and fmt != "xlsx":
                    title = label("“%s”" % excerpt, "section")
                    title.setWordWrap(True)
                    bl.addWidget(title)
                for change in rows:
                    bl.addWidget(self.fit_change_row(change))
            ids = [c["id"] for c in group["rows"]]
            name = GROUP_NAMES[fmt]
            accept = button(
                "Accept this " + name, lambda _checked=False, i=ids: self.accept_fit_changes(i), "check", True
            )
            undo = button("Undo this " + name, lambda _checked=False, i=ids: self.undo_fit_changes(i), "undo")
            for widget in (accept, undo):
                widget.setEnabled(self.fit_job is None)
            bl.addWidget(row(accept, undo, None))
            layout.addWidget(box)
        return holder

    def fit_picture(self, folder, name, caption):
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label(caption, "section"))
        picture = QLabel()
        picture.setAccessibleName("%s picture" % caption)
        image = QPixmap(str(folder / name)) if name else QPixmap()
        if image.isNull():
            picture.setText("No picture")
        else:
            picture.setPixmap(image.scaledToWidth(min(PICTURE_WIDTH, image.width()), Qt.SmoothTransformation))
        layout.addWidget(picture)
        return holder

    def fit_change_row(self, change):
        line = QWidget()
        line.setAccessibleName("Fit change")
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        what = label(SHORT_NAMES.get(change["kind"], change["kind"]), "muted")
        what.setToolTip(KIND_NAMES.get(change["kind"], ""))
        what.setFixedWidth(80)
        layout.addWidget(what)
        text = label(change_text(change))
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if change["kind"] == "wording":
            text.setToolTip((change["change"] or {}).get("note") or "")
        layout.addWidget(text, 1)
        if change["segment_id"]:
            line_button = button(
                "", lambda _checked=False, s=change["segment_id"]: self.open_fit_line(s), "edit"
            )
            line_button.setToolTip("Open the line")
            line_button.setAccessibleName("Open the line")
            layout.addWidget(line_button)
        undo = button("Undo", lambda _checked=False, i=change["id"]: self.undo_fit_changes([i]), "undo")
        undo.setToolTip("Leave this change out")
        undo.setEnabled(self.fit_job is None)
        layout.addWidget(undo)
        return line

    def fit_accepted(self, accepted):
        box, bl = panel("Accepted layout changes (%d)" % len(accepted))
        hint = label("They are written into every export of this document.", "muted")
        bl.addWidget(hint)
        for change in accepted[-60:]:
            place = (change["place"] or {}).get("label") or change["container"]
            text = label("%s · %s" % (place, change_text(change)))
            text.setWordWrap(True)
            undo = button(
                "Undo",
                lambda _checked=False, i=change["id"]: self.undo_fit_changes([i], accepted=True),
                "undo",
            )
            undo.setEnabled(self.fit_job is None)
            bl.addWidget(row(label(SHORT_NAMES.get(change["kind"], ""), "muted"), text, None, undo))
        return box

    # Review --------------------------------------------------------------------------------------

    def accept_fit_changes(self, ids):
        try:
            done = self.workbench().accept_fit(ids)
        except TranslateError as exc:
            error(self, exc)
            self.refresh_page()
            return
        doc = self.__dict__.get("translate_fit_doc")
        if doc:
            self.note_document_progress(doc)
        self.toast.setText("Accepted %d change%s" % (len(done), "" if len(done) == 1 else "s"))
        self.refresh_page()

    def undo_fit_changes(self, ids, accepted=False):
        if accepted and not confirm(
            self, "Undo an accepted change", "Leave this change out of the document's exports from now on?"
        ):
            return
        try:
            done = self.workbench().undo_fit(ids)
        except TranslateError as exc:
            error(self, exc)
            self.refresh_page()
            return
        self.toast.setText("Undid %d change%s" % (len(done), "" if len(done) == 1 else "s"))
        self.refresh_page()

    def open_fit_line(self, segment_id):
        wb = self.workbench()
        try:
            seg = wb.get_segment(segment_id)
        except TranslateError as exc:
            error(self, exc)
            return
        self.open_document(seg["document_id"])
        self.__dict__["translate_segment"] = seg["id"]
        self.refresh_page()

    def edit_fit_limits(self, project_id):
        wb = self.workbench()
        dialog = LimitsDialog(self, wb.fit_limits(project_id))
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            wb.set_fit_limits(project_id, dialog.values())
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Fit limits saved")
        self.refresh_page()

    # The run -------------------------------------------------------------------------------------

    def start_fit(self, doc):
        if self.fit_job is not None or self.draft_run is not None or not self.leave_editor():
            return
        if self.scans_running:
            error(self, "next-ocr is reading a scan with the graphics card; fit when it is done.")
            return
        wb = self.workbench()
        limits = wb.fit_limits(doc["project_id"])
        settings = self.data["settings"]
        status = self.assistant_status or {}
        if "wording" in limits.kinds and not status.get("models"):
            try:
                status = llm.Client(settings["aiUrl"], settings["aiModel"]).status()
            except (ValueError, llm.LocalModelError) as exc:
                status = {"running": False, "error": str(exc)}
        dialog = FitDialog(self, status, settings["aiModel"], limits)
        if dialog.exec() != QDialog.Accepted:
            return
        use_ai, model = dialog.values()
        client = None
        if use_ai:
            try:
                client = llm.Client(settings["aiUrl"], model or settings["aiModel"])
            except ValueError as exc:
                error(self, exc)
                return
        chosen = model or status.get("model") or settings["aiModel"]
        key = self.fit_key(doc["id"])
        job = {"document": doc["id"], "key": key, "stop": threading.Event(), "client": client}
        job["text"] = "Starting…"
        job["loading"] = bool(use_ai and model and status.get("states", {}).get(model) not in ("", "loaded"))
        self.fit_job = job
        root, account = self.store.root, dict(self.store.account)
        actor = W.ai_actor(chosen) if use_ai else "system:fit"
        folder = W.fit_pictures(root, account["id"])

        def progress(text):
            job["text"] = text

        def work():
            if job["loading"]:
                job["text"] = "Loading the model…"
                client.load_model(model)
            wb = W.open_workbench(root, account, actor)
            try:
                earlier = wb.fit_run(doc["id"])
                if earlier is not None:  # its pictures are of changes this run supersedes
                    shutil.rmtree(folder / str(earlier["id"]), ignore_errors=True)
                return FT.fit_document(
                    wb, doc["id"], client=client, cancelled=job["stop"].is_set, progress=progress,
                    pictures_dir=folder,
                )  # fmt: skip
            finally:
                wb.close()

        def finished(summary):
            self.end_fit(job)
            self.toast.setText(FT.report(summary))
            self.refresh_page()

        def failed(message):
            self.end_fit(job)
            self.refresh_page()
            error(self, message)

        self.translate_running[key] = job["text"]
        timer = QTimer(self)
        timer.setInterval(TICK_MS)
        timer.timeout.connect(lambda: self.fit_tick(job))
        timer.start()
        job["timer"] = timer
        self.__dict__["translate_fit_doc"] = doc["id"]
        self.refresh_page()
        self.run_task(work, finished, failed)

    def fit_tick(self, job):
        if job is not self.fit_job:
            return
        text = "Stopping after the step in progress…" if job["stop"].is_set() else job["text"]
        if self.translate_running.get(job["key"]) != text:
            self.translate_running[job["key"]] = text
            self.busy_tick()

    def stop_fit(self, quiet=False):
        job = self.fit_job
        if not job:
            return
        job["stop"].set()
        if job["client"] is not None:
            job["client"].abort()
        if not quiet:
            self.toast.setText("Stopping the fit…")
            self.fit_tick(job)
            self.refresh_page()

    def end_fit(self, job):
        timer = job.pop("timer", None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        self.translate_running.pop(job["key"], None)
        if self.fit_job is job:
            self.fit_job = None


__all__ = ["FitDialog", "LimitsDialog", "TranslateFit", "change_text"]
