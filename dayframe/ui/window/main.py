"""DayFrame main window: state, async jobs, page refresh and editor guards.

The window is assembled from page mixins (see this package's __init__)
so each page lives in its own module but shares one ``self``.
"""

from __future__ import annotations
from PySide6.QtCore import QThreadPool, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QMainWindow, QMessageBox
from shiboken6 import isValid
from datetime import datetime
from ...sync.client import Sync
from ...core import domain as D
from ..theme import app_icon, apply_theme
from ..widgets import button, error, label, row
from ..workers import Worker
from .records import RecordLookups
from .account import AccountMixin
from .shell import ShellMixin
from .today import TodayPage
from .projects import ProjectsPage
from .inspector import InspectorMixin
from .schedule import CalendarPage
from .tracking import TimePage
from .receipts import ReceiptsPage
from .settings import SettingsPage
from .capture import CaptureMixin
from .code import CodePage
from .code_repo import CodeRepoViews
from .tickets import TicketsPage
from .files import FilesMixin
from .notifications import NotificationsMixin
from .workclock import WorkClockMixin
from .assistant import AssistantPage
from .translate import TranslatePage
from .translate_drafts import TranslateDrafts
from .translate_fit import TranslateFit
from .translate_editor import TranslateEditor
from .translate_preview import TranslatePreview
from .translate_library import TranslateLibrary
from .translate_modes import TranslateModes
from .translate_review import TranslateReview
from .workcodes import WorkCodesMixin
from .trash import TrashMixin
from .meetings import MeetingsMixin
from .knowledge import KnowledgePage
from .knowledge_graph import KnowledgeGraphMixin
from .knowledge_review import KnowledgeReviewMixin


# Pages with the side pane next to the work area.
CONTEXT_PAGES = ("Projects", "Tickets", "Code", "Assistant", "Knowledge")


class DayFrame(
    RecordLookups,
    AccountMixin,
    ShellMixin,
    TodayPage,
    ProjectsPage,
    TicketsPage,
    InspectorMixin,
    CalendarPage,
    TimePage,
    WorkCodesMixin,
    ReceiptsPage,
    TranslatePage,
    TranslateEditor,
    TranslateDrafts,
    TranslateFit,
    TranslatePreview,
    TranslateModes,
    TranslateReview,
    TranslateLibrary,
    AssistantPage,
    KnowledgePage,
    KnowledgeReviewMixin,
    KnowledgeGraphMixin,
    SettingsPage,
    CodePage,
    CodeRepoViews,
    CaptureMixin,
    FilesMixin,
    NotificationsMixin,
    WorkClockMixin,
    TrashMixin,
    MeetingsMixin,
    QMainWindow,
):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.sync = Sync(store)
        self.setWindowTitle("DayFrame")
        self.setWindowIcon(app_icon())
        self.resize(1280, 800)
        self.setMinimumSize(980, 640)
        self.page = "Today"
        self.project_id = None
        self.project_view = "Kanban"
        self.selected = None
        self.settings_section = "view"
        self.filter_status = "all"
        self.filter_label = ""
        self.context_collapsed = False
        self.search_text = ""
        self.data = None
        self.undo_action = None
        self.busy = False
        self.jobs = set()
        self.loose_jobs = set()
        self.rebuilding = False
        self.draft_reader = None
        self.draft_save = None
        self.day = None
        self.home_day = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self.auto_sync)
        self.sync_timer.start(5000)
        apply_theme({"theme": "graphite", "density": "compact"})
        if self.store.account or self.store.restore_session():
            self.signed_in()
        else:
            self.show_auth()
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.focus_search)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=lambda: self.quick_add() if self.data else None)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.undo)
        QShortcut(
            QKeySequence("Ctrl+Shift+N"),
            self,
            activated=lambda: self.new_from_template() if self.data else None,
        )
        QShortcut(QKeySequence("Ctrl+Shift+O"), self, activated=self.shortcut_new_chat)

    def run_async(self, fn, done, owner=None, guard=True):
        # guard=False is for jobs that never use the Store (the local AI), so a slow answer does
        # not stop the window from closing; their done callback checks the window state itself.
        job = Worker(fn)
        (self.jobs if guard else self.loose_jobs).add(job)
        job.signals.done.connect(lambda result: self._job_done(job, done, result))
        job.signals.failed.connect(lambda message: self._job_error(job, message))
        QThreadPool.globalInstance().start(job)

    def _job_done(self, job, done, result):
        self.jobs.discard(job)
        self.loose_jobs.discard(job)
        try:
            done(result)
        except Exception as exc:
            error(self, exc)

    def _job_error(self, job, message):
        self.jobs.discard(job)
        self.loose_jobs.discard(job)
        self.busy = False
        if hasattr(self, "auth_submit"):
            self.auth_submit.setEnabled(True)
        error(self, message)

    def navigate(self, page):
        if page not in self.nav:
            return
        if not self.leave_editor():
            return
        self.page = page
        if page != "Projects":
            self.selected = None
        self.refresh()

    def clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
            elif item.layout():
                self.clear_layout(item.layout())

    def refresh(self):
        self.data = self.store.snapshot()
        self.refresh_page()
        self.tick()

    def refresh_page(self):
        # A deferred refresh can arrive after the window is gone (closed at logout or in tests).
        if not self.data or not hasattr(self, "work_layout") or not isValid(self):
            return
        if self.has_draft():
            self.toast.setText("Your editor draft stays open.")
            return
        self.draft_reader = None
        self.draft_save = None
        # Note text typed a moment ago is stored before its editor goes away.
        self.flush_note_editors()
        self.rebuilding = True
        self.clear_layout(self.work_layout)
        self.clear_layout(self.context_layout)
        self.context.setVisible(self.page in CONTEXT_PAGES and not self.context_collapsed)
        for name, w in self.nav.items():
            w.setChecked(name == self.page)
        if self.page == "Projects":
            self.projects_context()
        elif self.page == "Code":
            self.code_context()
        elif self.page == "Tickets":
            self.tickets_context()
        elif self.page == "Assistant":
            self.assistant_context()
        elif self.page == "Knowledge":
            self.knowledge_context()
        title = self.page
        if self.page == "Projects":
            title = self.project_name(self.project_id) if self.project_id else "All tickets"
        self.page_header = row(label(title, "heading"))
        self.page_header.setObjectName("pageHeader")
        # Themes may give the header row a surface of its own (Ukiyo-e lays paper under it).
        self.page_header.setAttribute(Qt.WA_StyledBackground, True)
        self.page_header.layout().setSpacing(12)
        if self.page == "Today":
            dt = datetime.strptime(D.day_key(self.data["settings"]["timezone"]), "%Y-%m-%d")
            self.page_header.layout().addWidget(label(dt.strftime("%A, %b %d").replace(" 0", " "), "muted"))
        self.page_header.layout().addStretch()
        if self.page in CONTEXT_PAGES and self.context_collapsed:
            self.page_header.layout().addWidget(button("", self.toggle_context, "bars"))
        self.work_layout.addWidget(self.page_header)
        getattr(self, "show_" + self.page.lower())()
        self.render_inspector()
        self.rebuilding = False

    def execute(self, method, payload=None, refresh=True):
        try:
            before = self.data
            result = self.store.command(method, payload)
            self.data = self.store.snapshot()
            self.knowledge_changed(before, self.data)
            if refresh:
                self.refresh_page()
            self.tick()
            self.toast.setText("Saved locally")
            return result or True
        except Exception as exc:
            error(self, exc)
            return None

    def undo(self):
        action = self.undo_action
        self.undo_action = None
        if action:
            action()

    def has_draft(self):
        return bool(self.draft_reader and self.draft_reader())

    def leave_editor(self):
        if not self.has_draft():
            self.draft_reader = None
            self.draft_save = None
            return True
        choice = QMessageBox.question(
            self,
            "Unsaved changes",
            "Save your editor changes before leaving?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if choice == QMessageBox.Cancel:
            return False
        if choice == QMessageBox.Save and self.draft_save and not self.draft_save():
            return False
        self.draft_reader = None
        self.draft_save = None
        return True

    def closeEvent(self, event):
        # A local AI answer can take minutes and never touches the database: stop it, keeping
        # what it had so far.
        self.keep_unfinished_answer("closed")
        self.abort_assistant()
        self.close_knowledge()
        self.stop_draft(quiet=True)
        self.stop_fit(quiet=True)
        if self.jobs:
            self.toast.setText(
                "Finishing a database, sync or translation task. Close again once it completes."
            )
            event.ignore()
            return
        if not self.leave_editor():
            event.ignore()
            return
        if self.data:
            try:
                sizes = self.splitter.sizes()
                patch = {"windowGeometry": bytes(self.saveGeometry().toBase64()).decode()}
                # A hidden pane reports a meaningless size; keep the saved width instead.
                if self.context.isVisible() and 140 <= sizes[0] <= 280:
                    patch["sidebarWidth"] = sizes[0]
                if self.inspector.isVisible() and 240 <= sizes[2] <= 420:
                    patch["inspectorWidth"] = sizes[2]
                self.store.settings(patch)
            except Exception:
                pass
        self.timer.stop()
        self.sync_timer.stop()
        self.stop_notifications()
        self.close_workbench()
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "data") and self.data and self.page == "Today" and not self.rebuilding:
            # Home rearranges itself by width (wide, medium, narrow) and shortens its week strip.
            layout = (self.home_mode(), self.height() >= 720)
            if layout != getattr(self, "_home_layout", layout):
                QTimer.singleShot(0, self.refresh_page)
            self._home_layout = layout
            self._today_narrow = layout[0] == "narrow"
