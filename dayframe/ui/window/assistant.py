"""Assistant page (D-095): chat with the local model that LLMLauncher runs on this computer.

The model reads DayFrame through tools and proposes changes. Changes the owner lets it make
itself (assistant.AUTO_TOOLS, D-128) are saved when the answer ends; the rest wait until the
owner applies them. Applied proposals keep an undo plan. Screenshots are taken on the GUI
thread for the answer's worker by ScreenCamera. Conversations are stored on
this device only (Store.save_chat), and each answer's full run (thinking, tool calls, timings) in
Store.save_run. Answers run in a worker that never writes to the Store, so a slow model never keeps
DayFrame from closing; it reads ticket files only through TicketFiles, under the Store's lock.
Stop (or Esc) and closing abort the request, and Answer now cuts the
thinking short. The live answer is followed through its run's changes() (integrations/trace.py)
and shown by ui/views/thinking.py.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QImage,
    QKeySequence,
    QShortcut,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QComboBox,
    QPushButton,
    QPlainTextEdit,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...core import weekly as W
from ...integrations import assistant as A
from ...integrations import coding as CG
from ...integrations import llm
from ...integrations import trace as T
from ...integrations import ocr as OCR
from ...integrations import pdfpages as PP
from ...integrations import skills as SK
from ...integrations import web as WEB
from ...integrations import workbench as WB
from ..theme import CURRENT, icon
from ..labels import FlowLayout
from ..views.conversations import ChatSidebar, ConversationList, FindBar
from ..views.inspector import InspectorDialog
from ..views.ticket_thread import prepare_image
from ..views.thinking import (
    JumpChip,
    RunView,
    TextView,
    copy_text,
    footer_details,
    footer_text,
    legacy_summary,
    link_answer,
    seconds_text,
)
from ..widgets import button, column, combo, error, fit_combo_width, label, panel, row, scroll

# The longest side of an image shown to the model; larger pictures cost much more to read.
PICTURE_SIDE = 1280
# The largest linked file on disk the assistant reads.
MAX_LINKED_BYTES = 64 << 20
# How long DayFrame stays minimized before a screenshot of its screen, so the windows behind it
# have drawn themselves, and how long the answer waits for a screenshot at most.
STEP_ASIDE_MS = 450
SCREENSHOT_WAIT = 15


class TicketFiles:
    """Reads ticket files and comment screenshots for an answer's worker thread (D-109).

    Store reads take its lock, so they are safe beside the window's own; a closed Store or a
    changed account gives a ValueError the tool reports. QImage, unlike QPixmap, may be used off
    the GUI thread."""

    def __init__(self, store):
        self.store = store
        self.account = (store.account or {}).get("id")

    def read(self, kind, record_id):
        if (self.store.account or {}).get("id") != self.account:
            raise ValueError("The account changed while answering.")
        if kind == "path":
            # A file the ticket links on disk (D-107); the tool only names linked ones.
            try:
                path = Path(record_id)
                if path.stat().st_size > MAX_LINKED_BYTES:
                    raise ValueError("This file is too large to read (over 64 MB).")
                return path.read_bytes()
            except OSError as exc:
                raise ValueError("This file could not be read on this device: " + str(exc)) from None
        try:
            if kind == "attachment":
                record = self.store.read("attachment", record_id)
                if not record:
                    raise ValueError("That screenshot is gone.")
                return base64.b64decode(record["data"])
            return self.store.read_file(record_id)
        except sqlite3.Error as exc:
            raise ValueError("The file could not be read: " + str(exc)) from None

    def picture(self, kind, record_id):
        return self.shrink(self.read(kind, record_id))

    def page_picture(self, kind, record_id, number):
        """One page of a PDF as a picture for the model (D-115)."""
        return self.shrink(PP.render(self.read(kind, record_id), number))

    @staticmethod
    def shrink(data):
        """The picture made small enough for the model, as (bytes, media type)."""
        image = QImage.fromData(data)
        if image.isNull():
            raise ValueError("This image could not be opened.")
        if max(image.width(), image.height()) > PICTURE_SIDE:
            image = image.scaled(PICTURE_SIDE, PICTURE_SIDE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        alpha = image.hasAlphaChannel()
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        image.save(buffer, "PNG" if alpha else "JPEG", -1 if alpha else 90)
        return bytes(buffer.data()), "image/png" if alpha else "image/jpeg"


class ScreenCamera(QObject):
    """Takes screenshots for an answer's worker (D-128). Grabbing the screen or a window has to
    happen on the GUI thread, so take() asks it there with a queued signal and waits for the
    picture. A screenshot of the screen DayFrame is on minimizes DayFrame for a moment first."""

    asked = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.asked.connect(self._take)

    def take(self, what, number=None):
        job = {"what": what, "number": number, "done": threading.Event()}
        if QThread.currentThread() is self.thread():
            # Called on the GUI thread itself (tests): nothing else could draw meanwhile.
            job["now"] = True
            self._take(job)
        else:
            self.asked.emit(job)
            if not job["done"].wait(SCREENSHOT_WAIT):
                raise ValueError("The screenshot took too long.")
        if job.get("error"):
            raise ValueError(job["error"])
        return job["result"]

    def _take(self, job):
        try:
            if job["what"] == "window":
                self._finish(job, self.window.grab().toImage())
                return
            screens = QGuiApplication.screens()
            if not screens:
                raise ValueError("There is no screen to take a picture of.")
            number = job["number"]
            if number is None:
                screen = self.window.screen() or QGuiApplication.primaryScreen()
                number = screens.index(screen) + 1 if screen in screens else 1
            if not 1 <= number <= len(screens):
                raise ValueError(
                    "There %s %d screen%s."
                    % ("is" if len(screens) == 1 else "are", len(screens), "" if len(screens) == 1 else "s")
                )
            screen = screens[number - 1]
            job.update(screen=number, screens=len(screens))
            visible = self.window.isVisible() and not self.window.isMinimized()
            if job.get("now") or not visible or self.window.screen() is not screen:
                self._finish(job, screen.grabWindow(0).toImage())
                return
            # DayFrame steps aside so the screenshot shows what is behind it.
            state = self.window.windowState()
            self.window.showMinimized()

            def grab():
                try:
                    image = screen.grabWindow(0).toImage()
                finally:
                    self.window.setWindowState(state & ~Qt.WindowMinimized)
                    self.window.show()
                    self.window.raise_()
                    self.window.activateWindow()
                self._finish(job, image)

            QTimer.singleShot(STEP_ASIDE_MS, grab)
        except Exception as exc:  # noqa: BLE001 - reported to the model as the tool's error
            job["error"] = str(exc) or "The screenshot could not be taken."
            job["done"].set()

    @staticmethod
    def _finish(job, image):
        try:
            if image.isNull() or not image.width():
                raise ValueError("The screenshot came out empty.")
            picture = prepare_image(image, "screenshot.png")
            job["result"] = {
                "picture": picture,
                "screen": job.get("screen", 1),
                "screens": job.get("screens", 1),
            }
        except ValueError as exc:
            job["error"] = str(exc)
        finally:
            job["done"].set()


def changes_text(proposals):
    """“2 changes made · 1 proposal” for an answer's proposals, or ""."""
    made = sum(1 for p in proposals if p.get("auto") and p.get("status") == "applied")
    waiting = sum(1 for p in proposals if p.get("status", "pending") == "pending")
    parts = []
    if made:
        parts.append("%d change%s made" % (made, "" if made == 1 else "s"))
    if waiting:
        parts.append("%d proposal%s" % (waiting, "" if waiting == 1 else "s"))
    return " · ".join(parts)


STATUS_TEXT = {
    "pending": "Waiting for you",
    "applied": "Applied",
    "skipped": "Skipped",
    "failed": "Could not apply",
    "undone": "Undone",
    "running": "Running…",
}
# The two spaces of the Assistant page: everyday help, and coding in a folder (D-116).
SPACES = (("Assistant", "comments"), ("Coding", "code"))
# Lines of a change or a command's output shown before the box scrolls.
CODE_VIEW_LINES = 14
CHECK_EVERY = 30
# How often the live answer is followed, in milliseconds.
FOLLOW_EVERY = 150
# The transcript shows this many of the latest items at first; older ones on request.
RECENT_ITEMS = 80
# Kept capability checks, one per server and model.
MAX_CAPABILITIES = 6
# How an answer that ended early is noted under it; each note offers Retry.
ENDINGS = {
    "stopped": "Stopped.",
    "closed": "Stopped because DayFrame was closing.",
    "logout": "Stopped when you logged out.",
}
PARTIAL = {
    "stopped": "Incomplete: stopped before the answer was finished.",
    "closed": "Incomplete: DayFrame was closing.",
    "interrupted": "Incomplete: the connection to the local model was lost.",
    "failed": "Incomplete.",
}
CONTINUE_TEXT = "Continue from where your last answer stopped."
# What each version of the latest turn is called beside its arrows.
VERSION_NAMES = {
    "first": "First answer",
    "again": "Asked again",
    "harder": "Thought harder",
    "edit": "Edited",
}
DAY_MS = 86_400_000
# An answer that took at least this many seconds is announced under the bell when it
# finishes while the owner is elsewhere.
SLOW_ANSWER = 30
# Answers that keep the Inspector's data on this device, newest first.
INSPECTED_ANSWERS = 5
STATS = (
    "model",
    "level",
    "seconds",
    "first_word",
    "answer_tokens",
    "thinking_tokens",
    "speed",
    "per_round",
    "left_out",
)


def caps_key(url, model):
    return (url or "") + "|" + (model or "")


def run_setup(level, model, url, kept, launcher):
    """(capabilities, Run settings) for an answer at this level from this model: the thinking
    budget, the server's budget message and the context, from the kept capability check and
    LLMLauncher's presets. No Qt, so the worker can call it once it knows the model."""
    caps = dict((kept or {}).get(caps_key(url, model)) or {})
    presets = llm.launcher_presets(launcher, model)
    extra, cut_at = A.thinking_controls(level, caps)
    budget = whole(presets.get("reasoning-budget"))
    if cut_at:
        budget = cut_at
    elif extra and level in ("quick", "deep"):
        budget = T.QUICK_BUDGET if level == "quick" else T.DEEP_BUDGET
    elif extra and level == "off":
        budget = 0
    context = caps.get("context") or whole(presets.get("fit-ctx")) or whole(presets.get("ctx-size"))
    setup = {
        "budget": budget,
        "budget_message": presets.get("reasoning-budget-message", ""),
        "context": context,
        "cut_at": cut_at,
    }
    return caps, setup


def whole(value):
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def new_chat(mode="", model=""):
    """A new conversation. model is the model or mode chosen in the header ("use_model");
    "model" is kept for the one that answered last, so a change of model gets a note."""
    chat = {"id": str(uuid.uuid4()), "title": "New chat", "messages": [], "items": [], "proposals": []}
    if mode and mode != "general":
        chat["mode"] = mode
    if model:
        chat["use_model"] = model
    return chat


def centered(widget):
    """The widget in the middle of a row that grows with the page; the widget's own maximum
    width decides how wide it gets."""
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.addStretch(1)
    layout.addWidget(widget, 1000)
    layout.addStretch(1)
    return holder


class DiffHighlighter(QSyntaxHighlighter):
    """Added lines in green and removed ones in red, as in a code review."""

    def __init__(self, document):
        super().__init__(document)
        self.added, self.removed, self.meta = QTextCharFormat(), QTextCharFormat(), QTextCharFormat()
        self.added.setForeground(QColor("#3fb950" if CURRENT["dark"] else "#1a7f37"))
        self.removed.setForeground(QColor("#f85149" if CURRENT["dark"] else "#cf222e"))
        self.meta.setForeground(QColor(CURRENT["muted"]))

    def highlightBlock(self, text):
        if text.startswith(("+++", "---", "@@")):
            self.setFormat(0, len(text), self.meta)
        elif text.startswith("+"):
            self.setFormat(0, len(text), self.added)
        elif text.startswith("-"):
            self.setFormat(0, len(text), self.removed)


def run_end(run):
    """How a command ended, for its card: Stopped, Timed out or Exit code N."""
    if run.get("stopped"):
        return "Stopped"
    return "Timed out" if run.get("timed_out") else "Exit code %s" % run.get("exit")


def code_box(text, diff=False):
    """A read-only, monospaced box for a proposed change or a command's output."""
    box = QPlainTextEdit(text)
    box.setObjectName("codeView")
    box.setReadOnly(True)
    box.setLineWrapMode(QPlainTextEdit.NoWrap)
    font = box.font()
    font.setFamily(CURRENT["mono"])
    box.setFont(font)
    if diff:
        box._highlighter = DiffHighlighter(box.document())
    lines = min(CODE_VIEW_LINES, max(2, text.rstrip("\n").count("\n") + 1))
    # Room for the document margin, the frame and the stylesheet's padding around the lines.
    margins = 2 * (box.document().documentMargin() + box.frameWidth()) + 12
    box.setFixedHeight(int(box.fontMetrics().lineSpacing() * lines + margins))
    return box


def chat_button(text, action, glyph, tip):
    """A quiet button for the transcript and its header: transparent until pointed at, all one
    size, so message actions do not crowd the text."""
    made = button(text, action, glyph)
    made.setProperty("chat", True)
    if tip:
        made.setToolTip(tip)
    return made


def transcript_width(widget):
    """The widest the transcript and message box get: a comfortable reading measure that
    follows the text size, so a wide window does not stretch every line across it."""
    widget.ensurePolished()
    return max(560, widget.fontMetrics().averageCharWidth() * 96)


class PromptBox(QPlainTextEdit):
    """The message box: Shift+Enter or Ctrl+Enter sends, Enter starts a new line. Esc stops an
    answer, Ctrl+Shift+T opens or folds all thinking and Ctrl+F finds, as anywhere on the page."""

    def __init__(self, text, send, escape=None, toggle=None, undo=None, find=None):
        super().__init__(text)
        self.send, self.escape, self.toggle, self.undo, self.find = send, escape, toggle, undo, find

    def keyPressEvent(self, event):
        modifiers = event.modifiers()
        if event.matches(QKeySequence.Find) and self.find:
            event.accept()
            self.find()
            return
        if event.matches(QKeySequence.Undo) and self.undo and not self.document().isUndoAvailable():
            # Nothing typed to undo: Ctrl+Z undoes the page's last action, such as an edit.
            event.accept()
            self.undo()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and modifiers & (
            Qt.ShiftModifier | Qt.ControlModifier
        ):
            event.accept()
            self.send()
            return
        if event.key() == Qt.Key_Escape and self.escape:
            event.accept()
            self.escape()
            return
        if (
            event.key() == Qt.Key_T
            and modifiers & Qt.ControlModifier
            and modifiers & Qt.ShiftModifier
            and self.toggle
        ):
            event.accept()
            self.toggle()
            return
        super().keyPressEvent(event)


class AssistantPage:
    assistant_chat = None
    assistant_status = None
    assistant_checked = 0.0
    assistant_checking = False
    assistant_job = None
    assistant_draft = ""
    assistant_live = None
    assistant_items = None
    assistant_jump = None
    assistant_probe = None
    # The conversation whose last message is being edited, when it is.
    assistant_editing = None
    assistant_turn_buttons = ()
    # The open find bar's text, matches and place, or None.
    assistant_find = None
    assistant_widgets = None
    # Check what the server supports after the first answer from a model (tests turn it off).
    probe_after_answer = True

    # State ----------------------------------------------------------------------------------

    def ai_client(self, chat=None):
        """A client for the conversation's model (a model or LLMLauncher mode chosen in the
        Assistant header), else the one set in Settings, else whatever the server has loaded."""
        settings = self.data["settings"]
        return llm.Client(settings["aiUrl"], (chat or {}).get("use_model") or settings["aiModel"])

    def current_chat(self):
        if self.assistant_chat is None:
            chats = self.store.chats()
            self.assistant_chat = (chats and self.store.chat(chats[0]["id"])) or new_chat()
        return self.assistant_chat

    def save_chat(self, chat):
        chat["messages"] = A.compact_messages(chat["messages"])
        try:
            self.store.save_chat(chat)
        except ValueError as exc:
            self.toast.setText(str(exc))

    def reset_assistant(self):
        """Forget the conversation and stop an answer, on log out or close."""
        self.abort_assistant()
        self.assistant_chat = None
        self.assistant_status = None
        self.assistant_checked = 0.0
        self.assistant_draft = ""
        self.assistant_editing = None

    def abort_assistant(self):
        job = self.assistant_job
        if job:
            job["client"].abort()
        if self.assistant_probe is not None:
            self.assistant_probe.abort()

    def opened_steps(self):
        """Ids of finished thinking sections the owner opened, so a refresh keeps them open."""
        return self.__dict__.setdefault("_opened_steps", set())

    # What the server supports -------------------------------------------------------------

    def ai_model(self):
        chosen = (self.assistant_chat or {}).get("use_model") or self.data["settings"]["aiModel"]
        return chosen or (self.assistant_status or {}).get("model", "")

    def ai_caps(self, model=None):
        """The kept capability check for the configured server and this model ({} when none)."""
        settings = self.data["settings"]
        model = self.ai_model() if model is None else model
        return dict((settings.get("aiCapabilities") or {}).get(caps_key(settings["aiUrl"], model)) or {})

    def remember_caps(self, caps):
        if not caps or not caps.get("url"):
            return
        stored = dict(self.data["settings"].get("aiCapabilities") or {})
        key = caps_key(caps["url"], caps.get("model", ""))
        old = stored.get(key) or {}
        if (
            old.get("probed")
            and not caps.get("probed")
            and (old.get("build") or "") == (caps.get("build") or "")
        ):
            caps = {**old, **{k: caps[k] for k in ("checked_at", "context", "slots", "server") if k in caps}}
        stored[key] = {k: v for k, v in caps.items() if v is None or isinstance(v, (bool, int, float, str))}
        for extra in sorted(stored, key=lambda k: stored[k].get("checked_at", 0))[:-MAX_CAPABILITIES]:
            stored.pop(extra)
        try:
            self.store.settings({"aiCapabilities": stored})
        except ValueError:
            return
        self.data["settings"]["aiCapabilities"] = stored

    def probe_ai(self, model, done=None):
        """Learn what the server and model support (llm.Client.capabilities) in the background;
        False when a check is already running."""
        if self.assistant_probe is not None:
            return False
        try:
            client = self.ai_client()
        except ValueError as exc:
            if done:
                done({"error": str(exc)})
            return True
        client.model = model
        self.assistant_probe = client
        account = self.store.account["id"]

        def work():
            try:
                if not client.model:
                    client.model = client.status()["model"]
                return client.capabilities()
            except llm.LocalModelError as exc:
                return {"error": str(exc)}

        def finished(caps):
            self.assistant_probe = None
            if not self.store.account or self.store.account["id"] != account:
                return
            if not caps.get("error"):
                self.remember_caps(caps)
            if done:
                done(caps)

        self.run_async(work, finished, guard=False)
        return True

    def assistant_trace(self, level, model):
        """A run for the next answer at this level, and the capabilities it was set up with."""
        settings = self.data["settings"]
        caps, setup = run_setup(
            level, model, settings["aiUrl"], settings.get("aiCapabilities"), settings["aiLauncher"]
        )
        return A.Trace(level=level, model=model, **setup), caps

    def chat_level(self, chat=None):
        """The thinking level for the next answer in this conversation: one the server honours."""
        chat = chat or self.current_chat()
        level = self.__dict__.get("_next_level") or chat.get("level") or self.data["settings"]["aiThinking"]
        return level if level in A.levels(self.ai_caps()) else "normal"

    # Page -----------------------------------------------------------------------------------

    def show_assistant(self):
        self.prune_thinking()
        chat = self.current_chat()
        self.check_assistant()
        self.work_layout.addWidget(self.assistant_spaces(chat))
        self.work_layout.addWidget(self.assistant_header(chat))
        if A.mode_of(chat) == "code":
            self.work_layout.addWidget(self.coding_banner(chat))
        content, body = column(spacing=8)
        content.setObjectName("assistantTranscript")
        # Under Ukiyo-e the transcript paints its own paper column; other themes leave it bare.
        content.setAttribute(Qt.WA_StyledBackground, True)
        content.setMaximumWidth(transcript_width(content))
        if not chat["items"]:
            mode = A.MODES[A.mode_of(chat)]
            intro = label(
                "Ask about your projects, tickets, calendar and time, or ask for changes. The assistant "
                "runs on this computer through LLMLauncher. It reads DayFrame freely; every change it "
                "suggests appears as a card that you apply or skip.",
                "muted",
            )
            if A.mode_of(chat) == "code":
                intro.setText(
                    "The local AI reads, searches and changes the code in the folder above, and files and "
                    "updates tickets. It reads freely; every edit, command and ticket change waits as a "
                    "card with its changes, for you to apply or skip, and applied edits can be undone."
                )
            intro.setWordWrap(True)
            body.addWidget(intro)
            if A.mode_of(chat) not in ("general", "code"):
                focus = label(mode["name"] + " mode: " + mode["about"], "muted")
                focus.setWordWrap(True)
                body.addWidget(focus)
            about = self.chat_ticket(chat)
            if about:
                ticket = button(
                    "About " + self.ticket_key(about) + " · " + about["title"],
                    lambda _=False, i=about["id"]: self.open_ticket_details(i),
                    "ticket-alt",
                )
                ticket.setObjectName("assistantTicket")
                ticket.setToolTip("The assistant answers about this ticket; click to open its page.")
                body.addWidget(row(ticket, None))
            suggestions = QWidget()
            suggestions.setObjectName("assistantSuggestions")
            flow = FlowLayout(suggestions)
            flow.setSpacing(6)
            for text in A.TICKET_SUGGESTIONS if about else mode["suggestions"]:
                # A suggestion ending in a space is the start of a question: it goes in the box.
                action = (
                    (lambda _=False, t=text: self.start_assistant_message(t))
                    if text.endswith(" ")
                    else (lambda _=False, t=text: self.send_assistant(t))
                )
                flow.addWidget(button(text.strip(), action))
            body.addWidget(suggestions)
        items = chat["items"]
        start = 0 if self.__dict__.get("_all_items") == chat["id"] else max(0, len(items) - RECENT_ITEMS)
        if start:
            earlier = button("Show %d earlier items" % start, self.show_earlier_items, "angle-double-up")
            earlier.setObjectName("assistantEarlier")
            body.addWidget(row(None, earlier, None))
        holder, self.assistant_items = column(spacing=8)
        body.addWidget(holder)
        proposals = {p["id"]: p for p in chat["proposals"]}
        self.assistant_turn_buttons = []
        self.assistant_widgets = {}
        marks = self.turn_marks(chat)
        for item in items[start:]:
            widget = self.assistant_item(item, proposals, item is items[-1], marks)
            if widget is not None:
                self.assistant_items.addWidget(widget)
                self.assistant_widgets[id(item)] = widget
        self.assistant_pending = QWidget()
        pending = QVBoxLayout(self.assistant_pending)
        pending.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self.assistant_pending)
        self.fill_pending_row()
        self.assistant_live = None
        job = self.assistant_job
        if job and "trace" in job and job["chat_id"] == chat["id"]:
            body.addWidget(self.live_view(job))
        body.addStretch()
        area = scroll(centered(content))
        area.setObjectName("assistantScroll")
        self.assistant_scroll = area
        self.assistant_jump = JumpChip(area, self.jump_to_latest)
        # The transcript stays pinned to its end while the owner is there: it follows the
        # scroll range as the layout grows, which a check before adding content cannot see.
        self.__dict__["_pinned"] = True
        bar = area.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high, bar=bar: self._assistant_range(bar, high))
        bar.valueChanged.connect(lambda value, bar=bar: self._assistant_scrolled(bar, value))
        self.assistant_find_holder = QWidget()
        found = QVBoxLayout(self.assistant_find_holder)
        found.setContentsMargins(0, 0, 0, 0)
        self.work_layout.addWidget(self.assistant_find_holder)
        self.work_layout.addWidget(area, 1)
        inputs = self.assistant_input_row()
        inputs.setMaximumWidth(transcript_width(self))
        self.work_layout.addWidget(centered(inputs))
        for keys, action in (
            ("Esc", self.escape_assistant),
            ("Ctrl+Shift+T", self.toggle_all_thinking),
            ("Ctrl+F", self.open_find),
        ):
            QShortcut(QKeySequence(keys), area, action, context=Qt.WidgetWithChildrenShortcut)
        if self.assistant_find is not None:
            self.show_find_bar(focus=False)
        QTimer.singleShot(0, self.scroll_assistant_down)

    def show_earlier_items(self):
        self.__dict__["_all_items"] = self.current_chat()["id"]
        self.refresh_page()

    def live_view(self, job):
        trace = job["trace"]
        display = self.data["settings"]["aiThinkingDisplay"]
        caps = job.get("caps") or {}
        live = RunView(
            live=True,
            opened=display != "closed",
            on_stop=self.stop_assistant,
            on_answer_now=self.answer_now,
            on_proposal=self.show_proposal_card,
            model=trace.model,
        )
        if live.answer_now is not None and not caps.get("thinking_off"):
            live.answer_now.setToolTip(
                "Ask for the answer now, without more tools. This server cannot switch thinking off, "
                "so the model may still think briefly."
            )
        live.follow(trace.changes(), trace.sizes)
        self.assistant_live = live
        return live

    def fill_pending_row(self):
        holder = getattr(self, "assistant_pending", None)
        if holder is None:
            return
        layout = holder.layout()
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        pending = [
            p
            for p in A.shown_proposals(self.current_chat())
            if p["status"] == "pending" and p["method"] != "code.run"
        ]
        if len(pending) > 1:
            layout.addWidget(
                row(
                    None,
                    button("Skip all", lambda: self.skip_proposals([p["id"] for p in pending]), "times"),
                    button("Apply all (%d)" % len(pending), self.apply_all_proposals, "check-double", True),
                )
            )

    def assistant_header(self, chat):
        status = self.assistant_status
        if status is None:
            text, color = "Checking the local AI…", CURRENT["muted"]
        elif status["running"]:
            state = (status.get("states") or {}).get(status["model"], "")
            text, color = "Ready · " + (status["model"] or "local model"), CURRENT["accent"]
            if state == "loading":
                text, color = "Loading " + status["model"] + "…", CURRENT["muted"]
            elif not status.get("loaded", True):
                text += " (loads with the first answer)"
        else:
            text, color = "Local AI is not running", CURRENT["warning"]
        dot = QLabel()
        dot.setPixmap(icon("circle", color).pixmap(10, 10))
        state = label(text, "muted")
        state.setObjectName("assistantState")
        if status and status.get("error"):
            state.setToolTip(status["error"])
        picker = QPushButton(icon("thumbtack" if chat.get("pinned") else "comments"), "")
        picker.setObjectName("assistantConversations")
        picker.setAccessibleName("Conversations")
        picker.setToolTip("Conversations on this device: search, open, rename, pin or delete")
        picker.setMaximumWidth(300)
        picker.setText(picker.fontMetrics().elidedText(chat["title"], Qt.ElideRight, 250))
        picker.clicked.connect(lambda: self.show_conversations(picker))
        parts = [dot, state]
        if status is not None and not status["running"]:
            parts.append(button("Start LLMLauncher", self.start_llm_launcher, "play"))
        parts.append(chat_button("", lambda: self.check_assistant(force=True), "sync-alt", ""))
        parts[-1].setToolTip("Check the connection again")
        parts[-1].setAccessibleName("Check the connection")
        parts += [None]
        if status and status["running"] and len(status["models"]) > 1:
            parts.append(self.model_picker(chat))
        parts.append(self.level_picker(chat))
        if self.context_collapsed:
            # The side pane lists the conversations; folded away, the header offers them instead.
            mode = A.MODES[A.mode_of(chat)]
            picker.setToolTip(picker.toolTip() + "\nMode: " + mode["name"])
            parts += [picker, button("New chat", self.new_assistant_chat, "plus")]
        parts.append(self.chat_menu(chat))
        return row(*parts)

    # Coding (D-116) ----------------------------------------------------------------------------

    def assistant_spaces(self, chat):
        """Assistant and Coding as two tabs, so it is plain which one a conversation is in."""
        bar = QTabBar()
        bar.setObjectName("assistantSpaces")
        bar.setAccessibleName("Assistant or Coding")
        bar.setDrawBase(False)
        bar.setExpanding(False)
        for name, glyph in SPACES:
            bar.addTab(icon(glyph, CURRENT["code"] if name == "Coding" else None), name)
        bar.setTabToolTip(0, "Help with your work in DayFrame: tickets, calendar, time and notes")
        bar.setTabToolTip(1, "Read and change code in a folder on this computer")
        bar.setCurrentIndex(1 if A.mode_of(chat) == "code" else 0)
        bar.currentChanged.connect(lambda index: QTimer.singleShot(0, lambda: self.switch_space(index == 1)))
        return row(bar, None)

    def switch_space(self, coding):
        """Go to the most recent conversation of the other space, or start one there (an empty
        conversation just changes its mode)."""
        chat = self.current_chat()
        if (A.mode_of(chat) == "code") == coding:
            return
        found = next(
            (c for c in self.store.chats() if (c["mode"] == "code") == coding and c["id"] != chat["id"]),
            None,
        )
        if found:
            self.open_chat(found["id"])
            return
        if not chat["items"]:
            self.set_chat_mode("code" if coding else "general")
            if coding and not chat.get("code_folder"):
                chat["code_folder"] = self.last_code_folder()
            self.refresh_page()
            return
        self.assistant_chat = new_chat("code" if coding else "", chat.get("use_model", ""))
        if coding:
            self.assistant_chat["code_folder"] = self.last_code_folder()
        self.assistant_find = None
        self.assistant_editing = None
        self.refresh_page()

    def last_code_folder(self):
        """The folder the last coding conversation worked in, if it is still there."""
        for summary in self.store.chats():
            if summary["mode"] == "code":
                folder = (self.store.chat(summary["id"]) or {}).get("code_folder", "")
                if folder and Path(folder).is_dir():
                    return folder
        return ""

    def coding_banner(self, chat):
        """Which folder a coding conversation works in, with a way to choose another."""
        banner = QFrame()
        banner.setObjectName("codingBanner")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(10, 5, 6, 5)
        layout.setSpacing(8)
        mark = QLabel()
        mark.setPixmap(icon("code", CURRENT["code"]).pixmap(14, 14))
        title = QLabel("Coding")
        title.setObjectName("codingTitle")
        folder = chat.get("code_folder", "")
        where = label(
            (Path(folder).name + "  ·  " + folder) if folder else "Choose the folder to work in", "muted"
        )
        where.setObjectName("codingFolder")
        where.setToolTip(folder or "The local AI only reads and changes files inside this folder.")
        if folder and not Path(folder).is_dir():
            where.setText("Missing folder: " + folder)
            where.setObjectName("warning")
        choose = button("Change folder…" if folder else "Choose folder…", None, "folder-open")
        choose.setObjectName("codingFolderButton")
        choose.clicked.connect(lambda: self.choose_code_folder(choose))
        safe = label("Safe mode", "muted")
        safe.setObjectName("codingSafeMode")
        safe.setToolTip(
            "The local AI reads anything in the folder. Edits, moves, deletions and commands wait for "
            "your Apply or Run; a command runs in the folder without the environment's tokens and "
            "passwords, one at a time, and Stop or its time limit ends everything it started."
        )
        for widget in (mark, title, where):
            layout.addWidget(widget)
        layout.addStretch()
        layout.addWidget(safe)
        layout.addWidget(choose)
        return banner

    def code_folders(self):
        """The Code page's checkouts on this device: [(name, path)]."""
        paths = self.data["settings"].get("repoPaths", {})
        found = []
        for repo in self.data.get("repo", []):
            path = paths.get(repo["id"], "")
            if path and not repo.get("archived") and Path(path).is_dir():
                found.append((repo["name"], path))
        return sorted(found, key=lambda pair: pair[0].lower())

    def choose_code_folder(self, anchor=None):
        menu = QMenu(anchor or self)
        for name, path in self.code_folders():
            action = menu.addAction(icon("code-branch"), name)
            action.setToolTip(path)
            action.triggered.connect(lambda _=False, p=path: self.set_code_folder(p))
        if not menu.isEmpty():
            menu.addSeparator()
        menu.addAction(icon("folder-open"), "Other folder…", self.browse_code_folder)
        if anchor is not None:
            menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        else:
            self.browse_code_folder()

    def browse_code_folder(self):
        start = self.current_chat().get("code_folder") or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Folder for the local AI to work in", start)
        if chosen:
            self.set_code_folder(chosen)

    def set_code_folder(self, folder):
        try:
            folder = str(CG.Folder(folder).root)
        except CG.CodeError as exc:
            error(self, exc)
            return
        chat = self.current_chat()
        chat["code_folder"] = folder
        if chat["items"]:
            self.store.save_chat(chat, touch=False)
        self.toast.setText("The local AI works in " + folder)
        QTimer.singleShot(0, self.refresh_page)

    def run_code_proposal(self, p):
        """Run a proposed command in the background; its output joins the card and the next
        answer."""
        if CG.running():
            self.toast.setText("Another command is still running. Wait for it or stop it first.")
            return
        chat = self.current_chat()
        chat_id, proposal_id = chat["id"], p["id"]
        p["status"], p["error"] = "running", ""
        self.save_chat(chat)
        self.refresh_page()
        payload = dict(p["payload"])

        def done(result):
            current = self.assistant_chat if (self.assistant_chat or {}).get("id") == chat_id else None
            owner = current or self.store.chat(chat_id)
            if owner is None:
                return
            found = next((x for x in owner["proposals"] if x["id"] == proposal_id), None)
            if found is None:
                return
            if result.get("error"):
                found["status"], found["error"] = "failed", result["error"]
            else:
                found["status"], found["run"] = "applied", result
                found["applied_at"] = int(time.time() * 1000)
            self.store.save_chat(owner, touch=False)
            if current is not None and self.page == "Assistant":
                self.refresh_page()
                self.toast.setText(
                    "Command " + run_end(result).lower() if "exit" in result else "Command failed"
                )

        def work():
            try:
                return CG.run(payload, proposal_id)
            except (CG.CodeError, OSError) as exc:
                return {"error": str(exc)}

        self.run_async(work, done, guard=False)

    def stop_code_run(self, p):
        """Stop a running command, or free a card left running when DayFrame closed during it."""
        if CG.stop(p["id"]):
            self.toast.setText("Stopping the command…")
            return
        p["status"], p["error"] = "failed", "It was no longer running (DayFrame closed while it ran?)."
        self.save_chat(self.current_chat())
        QTimer.singleShot(0, self.refresh_page)

    def continue_after_run(self):
        self.send_assistant("I ran it; the output is with the command. Continue.")

    def chat_menu(self, chat):
        """The conversation's menu: find, copy, export, rename, pin and delete."""
        tool = QToolButton()
        tool.setObjectName("assistantChatMenu")
        tool.setIcon(icon("ellipsis-h"))
        tool.setPopupMode(QToolButton.InstantPopup)
        tool.setAccessibleName("Conversation menu")
        tool.setToolTip("Find, copy, export, rename, pin or delete this conversation")
        menu = QMenu(tool)
        some = bool(chat["items"])
        for entry in (
            ("Find in conversation…\tCtrl+F", "search", self.open_find, some),
            ("Copy conversation", "copy", self.copy_assistant_chat, some),
            ("Export as Markdown…", "file-export", lambda: self.export_assistant_chat(), some),
            ("Export with thinking…", "file-export", lambda: self.export_assistant_chat(True), some),
            (
                "Export with thinking and tool calls…",
                "file-export",
                lambda: self.export_assistant_chat(True, True),
                some,
            ),
            None,
            ("Rename…", "pen", lambda: self.rename_assistant_chat(chat["id"]), some),
            (
                "Unpin" if chat.get("pinned") else "Pin",
                "thumbtack",
                lambda: self.pin_assistant_chat(chat["id"], not chat.get("pinned")),
                some,
            ),
            ("Delete conversation", "trash-alt", lambda: self.delete_assistant_chat(chat["id"]), some),
        ):
            if entry is None:
                menu.addSeparator()
                continue
            text, glyph, action, enabled = entry
            # The menu is still open while its action runs; act afterwards.
            made = menu.addAction(icon(glyph), text, lambda a=action: QTimer.singleShot(0, a))
            made.setEnabled(enabled)
        tool.setMenu(menu)
        return tool

    def launcher_notes(self):
        """LLMLauncher's notes on its models and modes, read at most once a minute."""
        cached = self.__dict__.get("_launcher_notes")
        if not cached or time.monotonic() - cached[0] > 60:
            cached = (time.monotonic(), llm.launcher_models(self.data["settings"]["aiLauncher"]))
            self.__dict__["_launcher_notes"] = cached
        return cached[1]

    def model_picker(self, chat):
        """Which of the server's models (and LLMLauncher's modes, listed as model@mode) answers
        in this conversation; the default is the model set in Settings or the one loaded."""
        status = self.assistant_status or {}
        states = status.get("states") or {}
        notes = self.launcher_notes()
        default = self.data["settings"]["aiModel"]
        loaded = next((name for name in status["models"] if states.get(name, "") in ("", "loaded")), "")
        box = QComboBox()
        box.setObjectName("assistantModel")
        box.setAccessibleName("The model that answers in this conversation")
        box.addItem("Model: default · " + (default or loaded or "the loaded one"), "")
        box.setItemData(
            0, "The model set in Settings > Integrations > Local AI, else the one in memory.", Qt.ToolTipRole
        )
        for name in status["models"]:
            mark = {"loaded": "● ", "": "● ", "loading": "◐ "}.get(states.get(name, ""), "")
            box.addItem(mark + name, name)
            tip = notes.get(name, "")
            if states.get(name):
                tip = (tip + "\n\n" if tip else "") + "Now: " + states[name]
            if (status.get("vision") or {}).get(name):
                tip += "\nReads images."
            box.setItemData(box.count() - 1, tip.strip(), Qt.ToolTipRole)
        chosen = chat.get("use_model", "")
        if chosen and box.findData(chosen) < 0:
            box.addItem(chosen + " (not on the server)", chosen)
        box.setCurrentIndex(max(0, box.findData(chosen)))
        box.setToolTip(
            "The model or LLMLauncher mode that answers here. ● is in memory; choosing another loads "
            "it now. Modes run the same model with more context or more speed."
        )
        fit_combo_width(box)
        box.currentIndexChanged.connect(lambda _: self.choose_ai_model(box.currentData()))
        return box

    def choose_ai_model(self, model):
        """Answer this conversation with another model or mode, and ask the server to load it."""
        chat = self.current_chat()
        if (chat.get("use_model") or "") == (model or ""):
            return
        if self.assistant_job and self.assistant_job.get("chat_id") == chat["id"]:
            self.toast.setText("Wait for the current answer, or press Stop")
            QTimer.singleShot(0, self.refresh_page)
            return
        if model:
            chat["use_model"] = model
        else:
            chat.pop("use_model", None)
        if chat["items"]:
            self.store.save_chat(chat, touch=False)
        target = model or self.data["settings"]["aiModel"]
        if not target:
            self.check_assistant(force=True)
            return
        try:
            client = self.ai_client(chat)
        except ValueError as exc:
            error(self, exc)
            return
        account = self.store.account["id"]
        self.toast.setText("Loading " + target + "… it answers once it is in memory")

        def work():
            try:
                return {"loaded": client.load_model(target)}
            except llm.LocalModelError as exc:
                return {"error": str(exc)}

        def done(result):
            if not self.store.account or self.store.account["id"] != account:
                return
            if result.get("error"):
                self.toast.setText(result["error"])
            self.check_assistant(force=True)
            # Loading takes a few seconds; look again so the header says when it is ready.
            QTimer.singleShot(
                6000, self, lambda: self.page == "Assistant" and self.check_assistant(force=True)
            )

        self.run_async(work, done, guard=False)
        QTimer.singleShot(0, self.refresh_page)

    def level_picker(self, chat):
        """The conversation's thinking level, from the levels this server can honour."""
        available = A.levels(self.ai_caps())
        level = chat.get("level") or self.data["settings"]["aiThinking"]
        level = level if level in available else "normal"
        if len(available) < 2:
            note = label("Thinking: " + T.LEVEL_NAMES[level], "muted")
            note.setObjectName("assistantLevel")
            note.setToolTip(
                "The local server decides how long the model thinks; LLMLauncher's settings set its "
                "thinking budget. DayFrame checks what the server supports after the first answer "
                "(Settings > Integrations > Local AI)."
            )
            return note
        box = combo([(key, "Thinking: " + T.LEVEL_NAMES[key]) for key in available], level)
        box.setObjectName("assistantLevel")
        box.setAccessibleName("How hard the local AI thinks in this conversation")
        for index, key in enumerate(available):
            box.setItemData(index, T.LEVEL_HELP[key], Qt.ToolTipRole)
        box.setToolTip(T.LEVEL_HELP[level])
        fit_combo_width(box)

        def chosen(_):
            chat["level"] = box.currentData()
            box.setToolTip(T.LEVEL_HELP[chat["level"]])
            if chat["items"]:
                self.save_chat(chat)

        box.currentIndexChanged.connect(chosen)
        return box

    def turn_marks(self, chat):
        """The latest turn's owner message and answer, which get Edit and the answer actions."""
        start, _ = A.turn_start(chat)
        if start is None:
            return {}
        items = chat["items"]
        answer = next(
            (i for i in reversed(items[start:]) if i.get("type") == "assistant" and not i.get("partial")),
            None,
        )
        return {"user": items[start], "answer": answer}

    def turn_button(self, text, action, glyph, tip):
        """A button for the latest turn, off while an answer is written."""
        made = chat_button(text, action, glyph, tip)
        made.setEnabled(self.assistant_job is None)
        self.assistant_turn_buttons.append(made)
        return made

    def answer_actions(self, chat):
        """Versions, Ask again and Think harder under the latest answer."""
        parts = []
        alt = A.versions(chat)
        if alt:
            current, count = alt["current"], len(alt["versions"])
            back = self.turn_button(
                "", lambda: self.show_version(current - 1), "chevron-left", "Earlier version"
            )
            back.setAccessibleName("Earlier version")
            back.setEnabled(back.isEnabled() and current > 0)
            ahead = self.turn_button(
                "", lambda: self.show_version(current + 1), "chevron-right", "Later version"
            )
            ahead.setAccessibleName("Later version")
            ahead.setEnabled(ahead.isEnabled() and current < count - 1)
            version = alt["versions"][current]
            name = VERSION_NAMES.get(version.get("how"), "")
            if version.get("how") == "harder" and version.get("level"):
                name += ": " + T.LEVEL_NAMES.get(version["level"], version["level"])
            where = label("%d / %d · %s" % (current + 1, count, name), "muted")
            where.setObjectName("assistantVersion")
            parts += [back, where, ahead]
        parts.append(
            self.turn_button(
                "Ask again", self.regenerate_answer, "redo", "Ask the same question again at the same level"
            )
        )
        level = self.answer_level(chat)
        harder = A.next_level(level, A.levels(self.ai_caps()))
        if harder:
            parts.append(
                self.turn_button(
                    "Think harder",
                    self.think_harder,
                    "lightbulb",
                    "Ask again with %s thinking: %s" % (T.LEVEL_NAMES[harder], T.LEVEL_HELP[harder]),
                )
            )
        return parts

    def copy_buttons(self, item):
        """Copy for an answer, and a small menu with Copy with thinking and the Inspector."""
        copy = chat_button("Copy", lambda: self.copy_answer(item), "copy", "Copy the answer as Markdown")
        copy.setObjectName("assistantCopy")
        copy.setAccessibleName("Copy the answer")
        more = QToolButton()
        more.setProperty("chat", True)
        more.setIcon(icon("ellipsis-h"))
        more.setPopupMode(QToolButton.InstantPopup)
        more.setAccessibleName("More for this answer")
        more.setToolTip(
            "Copy with thinking"
            + (" or inspect what was sent" if self.data["settings"]["aiInspector"] else "")
        )
        menu = QMenu(more)
        menu.addAction(icon("copy"), "Copy answer", lambda: self.copy_answer(item))
        menu.addAction(icon("lightbulb"), "Copy with thinking", lambda: self.copy_answer(item, True))
        if self.data["settings"]["aiInspector"]:
            menu.addSeparator()
            menu.addAction(
                icon("microscope"),
                "Inspect what was sent…",
                lambda: QTimer.singleShot(0, lambda: self.inspect_answer(item)),
            )
        more.setMenu(menu)
        return [copy, more]

    def answer_run_id(self, item):
        """The kept run behind an answer: its own, or its turn's thinking."""
        if item.get("run"):
            return item["run"]
        items = self.current_chat()["items"]
        index = next((i for i, x in enumerate(items) if x is item), None)
        for earlier in reversed(items[:index] if index is not None else []):
            if earlier.get("type") in ("user", "assistant"):
                break
            if earlier.get("type") == "thinking" and earlier.get("run"):
                return earlier["run"]
        return ""

    def inspect_answer(self, item):
        run_id = self.answer_run_id(item)
        record = self.store.run(run_id) if run_id else None
        if not record or not record.get("inspect"):
            self.toast.setText(
                "The Inspector has nothing for this answer: it keeps the latest %d answers asked "
                "while it is on." % INSPECTED_ANSWERS
            )
            return None
        dialog = InspectorDialog(self, record, self.current_chat()["title"])
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()
        self.assistant_inspector = dialog
        return dialog

    def answer_level(self, chat):
        marks = self.turn_marks(chat)
        stats = (marks.get("answer") or {}).get("stats") or {}
        return stats.get("level") or self.chat_level(chat)

    def assistant_item(self, item, proposals, last=False, marks=None):
        """One transcript item's widget. The last item, when it is a note about an answer that
        ended early or was cut at the length limit, offers Retry or Continue; the latest turn's
        message offers Edit and its answer Ask again, Think harder and its versions."""
        marks = marks or {}
        kind = item.get("type")
        if kind == "proposal":
            proposal = proposals.get(item["id"])
            return self.proposal_card(proposal) if proposal else None
        if kind == "thinking":
            return self.thinking_view(item)
        if kind == "activity":
            line = label("· " + item["text"], "muted")
            line.setWordWrap(True)
            return line
        if kind in ("error", "note"):
            line = label(item["text"], "warning" if kind == "error" else "muted")
            line.setWordWrap(True)
            if last and self.assistant_job is None and (item.get("retry") or item.get("continue")):
                if item.get("retry"):
                    again = button("Retry", self.retry_assistant, "redo")
                    again.setToolTip("Ask the local AI the same question again")
                else:
                    again = button("Continue", self.continue_assistant, "angle-double-right")
                    again.setToolTip("Ask the local AI to go on from where the answer stopped")
                again.setObjectName("assistantRetry")
                holder, layout = column(spacing=4)
                layout.addWidget(line)
                layout.addWidget(again, 0, Qt.AlignLeft)
                return holder
            return line
        who = "You" if kind == "user" else "Local AI"
        heading = QLabel(
            who
            + ("  ·  " + time.strftime("%H:%M", time.localtime(item["at"] / 1000)) if item.get("at") else "")
        )
        heading.setObjectName("chatWho")
        if kind == "user":
            # The owner's message: a quiet block marked at its edge, not a bubble.
            card = QFrame()
            card.setObjectName("userMessage")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(12, 7, 8, 9)
            layout.setSpacing(4)
            if item is marks.get("user"):
                edit = self.turn_button(
                    "Edit", self.edit_last_message, "pen", "Change this message and ask again"
                )
                edit.setObjectName("assistantEdit")
                layout.addWidget(row(heading, None, edit))
            else:
                layout.addWidget(heading)
            text = QLabel(item.get("text", ""))
            text.setObjectName("userText")
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            layout.addWidget(text)
            return card
        # An answer reads as text on the page, like the live answer before it, so nothing
        # jumps when it finishes.
        card = QWidget()
        card.setObjectName("answerBlock")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(2, 4, 2, 6)
        layout.setSpacing(5)
        layout.addWidget(heading)
        text = TextView(
            link_answer(item.get("text", ""), self.answer_link_keys()), markdown=True, name="answerText"
        )
        text.setAccessibleName("Answer from the local AI")
        text.anchorClicked.connect(self.open_answer_link)
        layout.addWidget(text)
        if item.get("partial"):
            cut = label(PARTIAL.get(item["partial"], PARTIAL["failed"]), "warning")
            cut.setWordWrap(True)
            layout.addWidget(cut)
        stats = item.get("stats")
        if stats:
            footer = label(footer_text(stats), "muted")
            footer.setObjectName("answerFooter")
            footer.setToolTip(footer_details(stats))
            footer.setWordWrap(True)
            layout.addWidget(footer)
        actions = self.copy_buttons(item)
        if item is marks.get("answer"):
            actions += self.answer_actions(self.current_chat())
        layout.addWidget(row(*actions, None))
        return card

    def thinking_view(self, item):
        """A finished answer's thinking: its kept summary, with the run loaded when a row opens."""
        opened = self.opened_steps()
        key = item.get("id", "")
        settings = self.data["settings"]

        def remember(visible):
            (opened.add if visible else opened.discard)(key)

        if "summary" in item:
            summary = item["summary"]
            run_id = item.get("run") or ""

            def loader():
                return self.store.run(run_id) if run_id else None

        else:
            summary, steps = legacy_summary(item)

            def loader():
                return {"steps": steps}

        view = RunView(
            summary,
            opened=key in opened or settings["aiThinkingDisplay"] == "open",
            loader=loader,
            on_toggle=remember,
            on_proposal=self.show_proposal_card,
        )
        return view

    def proposal_card(self, p):
        card, layout = panel()
        card.setObjectName("panel")
        card.setProperty("proposalId", p["id"])
        card.setAccessibleName("Proposal: " + p["summary"])
        glyph = {
            "applied": "check-circle",
            "skipped": "minus-circle",
            "failed": "exclamation-triangle",
            "undone": "undo",
        }.get(p["status"], "pen")
        mark = QLabel()
        mark.setPixmap(icon(glyph, CURRENT["warning"] if p["status"] == "failed" else None).pixmap(14, 14))
        summary = label(p["summary"])
        summary.setWordWrap(True)
        summary.setToolTip(p["method"] + "\n" + json.dumps(p["payload"], ensure_ascii=False, indent=1)[:1500])
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(mark, 0, Qt.AlignTop)
        line.addWidget(summary, 1)
        layout.addLayout(line)
        state = STATUS_TEXT.get(p["status"], p["status"])
        if p.get("applied_at") and p["status"] == "applied":
            state += " " + time.strftime("%H:%M", time.localtime(p["applied_at"] / 1000))
        actions = [label(state, "muted"), None]
        pid = p["id"]
        if p["status"] == "pending":
            actions += [
                button("Skip", lambda: self.skip_proposals([pid]), "times"),
                button(
                    "Run" if p["method"] == "code.run" else "Apply",
                    lambda: self.apply_proposal(pid),
                    "play" if p["method"] == "code.run" else "check",
                    True,
                ),
            ]
        elif p["status"] == "running" and p["method"] == "code.run":
            stop = button("Stop", lambda: self.stop_code_run(p), "stop")
            stop.setToolTip("End the command and everything it started")
            actions.append(stop)
        elif p["status"] == "applied" and p.get("undo"):
            actions.append(button("Undo", lambda: self.undo_proposal(pid), "undo"))
        elif p["status"] in ("failed", "skipped"):
            actions.append(button("Apply", lambda: self.apply_proposal(pid), "check"))
        if p["method"] == "code.run" and p["status"] == "applied" and p.get("run") and self.is_last_run(p):
            go = button("Continue", self.continue_after_run, "forward")
            go.setToolTip("Tell the local AI the command finished, so it reads the output and goes on")
            actions.append(go)
        layout.addWidget(row(*actions))
        if p["method"] == "code.run" and p["status"] == "pending":
            where = label(
                "Runs in %s, stops after %s s, without the environment's tokens and passwords."
                % (p["payload"].get("folder", ""), p["payload"].get("timeout", CG.RUN_TIMEOUT)),
                "muted",
            )
            where.setWordWrap(True)
            layout.addWidget(where)
        if p.get("diff"):
            layout.addWidget(
                self.foldable("Changes", code_box(p["diff"], diff=True), p["status"] == "pending")
            )
        run = p.get("run")
        if run:
            layout.addWidget(
                self.foldable(
                    "%s · %ss" % (run_end(run), run.get("seconds", 0)),
                    code_box(run.get("output") or "(no output)"),
                    True,
                )
            )
        if p.get("error"):
            problem = label(p["error"], "warning")
            problem.setWordWrap(True)
            layout.addWidget(problem)
        return card

    def is_last_run(self, p):
        runs = [x for x in self.current_chat()["proposals"] if x["method"] == "code.run"]
        return (
            bool(runs)
            and runs[-1] is p
            and not any(x["status"] in ("pending", "running") for x in self.current_chat()["proposals"])
        )

    def foldable(self, title, widget, opened):
        """A small heading that shows or hides what is under it."""
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(3)
        toggle = QToolButton()
        toggle.setProperty("chat", True)
        toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        toggle.setText(title)

        def show(state):
            widget.setVisible(state)
            toggle.setIcon(icon("chevron-down" if state else "chevron-right"))

        toggle.clicked.connect(lambda: show(widget.isHidden()))
        layout.addWidget(toggle, 0, Qt.AlignLeft)
        layout.addWidget(widget)
        show(opened)
        return holder

    def next_level_button(self):
        """A one-off thinking level for the next answer only."""
        available = A.levels(self.ai_caps())
        once = self.__dict__.get("_next_level")
        tool = QToolButton()
        tool.setObjectName("assistantNextLevel")
        tool.setIcon(icon("lightbulb"))
        tool.setPopupMode(QToolButton.InstantPopup)
        tool.setText(T.LEVEL_NAMES[once] + " once" if once in available else "")
        tool.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if once in available else Qt.ToolButtonIconOnly)
        tool.setAccessibleName("Thinking for the next answer")
        tool.setToolTip("How hard the local AI thinks for the next answer only")
        menu = QMenu(tool)
        default = menu.addAction("This conversation's level")
        default.triggered.connect(lambda: self.set_next_level(""))
        menu.addSeparator()
        for key in available:
            action = menu.addAction(T.LEVEL_NAMES[key] + " for the next answer")
            action.setToolTip(T.LEVEL_HELP[key])
            action.triggered.connect(lambda _=False, k=key: self.set_next_level(k))
        tool.setMenu(menu)
        tool.setVisible(len(available) > 1)
        return tool

    def set_next_level(self, level):
        if level:
            self.__dict__["_next_level"] = level
        else:
            self.__dict__.pop("_next_level", None)
        self.refresh_page()

    def assistant_input_row(self):
        box = PromptBox(
            self.assistant_draft,
            self.send_assistant,
            self.escape_assistant,
            self.toggle_all_thinking,
            self.undo,
            self.open_find,
        )
        box.setObjectName("assistantInput")
        box.setAccessibleName("Message to the local AI")
        box.setPlaceholderText(
            "Ask about your work or ask for changes. Shift+Enter sends; Enter starts a new line."
        )
        box.ensurePolished()
        box.setFixedHeight(max(70, box.fontMetrics().lineSpacing() * 4 + 12))
        box.textChanged.connect(lambda: setattr(self, "assistant_draft", box.toPlainText()))
        self.assistant_input = box
        coding = A.mode_of(self.current_chat()) == "code"
        if coding:
            box.setPlaceholderText(
                "Describe the change or ask about the code. Shift+Enter sends; Enter starts a new line."
            )
        send = button("Send", self.send_assistant, "paper-plane", True)
        send.setEnabled(self.assistant_job is None)
        send.setObjectName("assistantSend")
        self.assistant_send = send
        frame = QFrame()
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 6, 0, 4)
        outer.setSpacing(4)
        if self.assistant_editing and self.assistant_editing == self.current_chat()["id"]:
            note = label(
                "Editing your last message: Send replaces its answer, and Ctrl+Z brings it back.", "muted"
            )
            note.setObjectName("assistantEditing")
            outer.addWidget(row(note, None, button("Cancel", self.cancel_edit, "times")))
            send.setText("Send edit")
        composer = QFrame()
        composer.setObjectName("composer")
        composer.setProperty("coding", coding)
        inside = QVBoxLayout(composer)
        inside.setContentsMargins(8, 6, 6, 6)
        inside.setSpacing(2)
        inside.addWidget(box)
        hint = QLabel(("Coding · " if coding else "") + "Shift+Enter to send")
        hint.setObjectName("muted")
        level = self.next_level_button()
        level.setProperty("chat", True)
        inside.addWidget(row(hint, None, level, send))
        outer.addWidget(composer)
        QTimer.singleShot(0, lambda: box.setFocus() if self.page == "Assistant" else None)
        return frame

    def scroll_assistant_down(self):
        area = getattr(self, "assistant_scroll", None)
        try:
            if area is not None and self.page == "Assistant":
                self.__dict__["_pinned"] = True
                area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
                if self.assistant_jump is not None:
                    self.assistant_jump.show_if(False)
        except RuntimeError:
            pass

    def _assistant_range(self, bar, high):
        if self.__dict__.get("_pinned"):
            bar.setValue(high)

    def _assistant_scrolled(self, bar, value):
        pinned = value >= bar.maximum() - 4
        self.__dict__["_pinned"] = pinned
        if pinned and self.assistant_jump is not None:
            try:
                self.assistant_jump.show_if(False)
            except RuntimeError:
                self.assistant_jump = None

    def jump_to_latest(self):
        self.scroll_assistant_down()

    def show_proposal_card(self, proposal_id):
        """Scroll to a proposal card, from the tool call that made it."""
        area = getattr(self, "assistant_scroll", None)
        for card in self.findChildren(QFrame):
            if card.property("proposalId") == proposal_id and card.isVisible():
                area.ensureWidgetVisible(card, 0, 40)
                card.setFocus()
                return
        self.toast.setText("That proposal is no longer shown")

    def escape_assistant(self):
        if self.assistant_job and "trace" in self.assistant_job:
            self.stop_assistant()
        elif self.assistant_editing:
            self.cancel_edit()

    def toggle_all_thinking(self):
        """Ctrl+Shift+T: open all thinking on the page, or fold it all when all is open."""
        views = [v for v in self.findChildren(RunView) if v.isVisible()]
        opened = not all(v.is_open() for v in views)
        for view in views:
            view.set_open(opened)

    # Connection -------------------------------------------------------------------------------

    def check_assistant(self, force=False):
        if self.assistant_checking or (not force and time.monotonic() - self.assistant_checked < CHECK_EVERY):
            return
        try:
            client = self.ai_client(self.assistant_chat)
        except ValueError as exc:
            self.assistant_status = {"running": False, "models": [], "model": "", "error": str(exc)}
            self.assistant_checked = time.monotonic()
            return
        self.assistant_checking = True
        account = self.store.account["id"]

        def done(status):
            self.assistant_checking = False
            if not self.store.account or self.store.account["id"] != account:
                return
            self.assistant_status = status
            self.assistant_checked = time.monotonic()
            if self.page == "Assistant":
                QTimer.singleShot(0, self.refresh_page)

        self.run_async(client.status, done, guard=False)

    def start_llm_launcher(self):
        try:
            llm.start_launcher(self.data["settings"]["aiLauncher"])
        except (ValueError, OSError) as exc:
            error(self, exc)
            return
        self.toast.setText("Starting LLMLauncher… the model loads in about 10 seconds")
        self.assistant_status = None
        # Look again once the server has had time to start.
        QTimer.singleShot(8000, lambda: self.check_assistant(force=True))
        QTimer.singleShot(20000, lambda: self.check_assistant(force=True))
        self.refresh_page()

    # Conversations ----------------------------------------------------------------------------

    def open_chat(self, chat_id):
        if not chat_id or (self.assistant_chat and chat_id == self.assistant_chat["id"]):
            return
        self.assistant_chat = self.store.chat(chat_id) or new_chat()
        self.assistant_find = None
        self.assistant_editing = None
        QTimer.singleShot(0, self.refresh_page)

    def new_assistant_chat(self):
        if self.assistant_chat and not self.assistant_chat["items"]:
            if self.page == "Assistant":
                QTimer.singleShot(
                    0, lambda: getattr(self, "assistant_input", None) and self.assistant_input.setFocus()
                )
            return
        self.assistant_chat = new_chat(
            A.mode_of(self.assistant_chat), (self.assistant_chat or {}).get("use_model", "")
        )
        self.assistant_find = None
        self.assistant_editing = None
        self.refresh_page()

    def ask_about_ticket(self, ticket_id):
        """Open a new conversation about one ticket (D-109): the model is told which ticket
        "this" is, and the empty conversation offers questions about it."""
        if not self.data or not any(t["id"] == ticket_id for t in self.data["ticket"]):
            return
        chat = self.assistant_chat
        if not (chat and not chat["items"] and chat.get("ticket_id") == ticket_id):
            self.assistant_chat = new_chat("", (chat or {}).get("use_model", ""))
            self.assistant_chat["ticket_id"] = ticket_id
        self.assistant_find = None
        self.assistant_editing = None
        if self.page != "Assistant":
            self.navigate("Assistant")
        else:
            self.refresh_page()

    def chat_ticket(self, chat):
        """The ticket a conversation is about, or None."""
        ticket_id = (chat or {}).get("ticket_id")
        return next((t for t in self.data["ticket"] if t["id"] == ticket_id), None) if ticket_id else None

    def shortcut_new_chat(self):
        """Ctrl+Shift+O: a new conversation, opening the Assistant page from anywhere."""
        if not self.data:
            return
        if self.page != "Assistant":
            self.navigate("Assistant")
        self.new_assistant_chat()

    def assistant_context(self):
        """The side pane: New chat, the conversation's mode and every conversation on this
        device, to open, rename, pin, file in folders or delete."""
        chat = self.current_chat()
        sidebar = ChatSidebar(
            self,
            self.store.chats(),
            chat["id"],
            self.data["settings"]["timezone"],
            int(time.time() * 1000),
            A.mode_of(chat),
            A.MODES,
            self.__dict__.get("_chat_search", ""),
        )
        sidebar.search.textChanged.connect(lambda text: self.__dict__.__setitem__("_chat_search", text))
        self.context_layout.addWidget(sidebar, 1)
        self.assistant_sidebar = sidebar

    def set_chat_mode(self, mode):
        """Switch the open conversation to a mode: what the assistant focuses on and which tools
        it is sent. The mode stays with the conversation."""
        chat = self.current_chat()
        if mode not in A.MODES or A.mode_of(chat) == mode:
            return
        if self.assistant_job and self.assistant_job["chat_id"] == chat["id"]:
            self.toast.setText("Wait for the current answer, or press Stop")
            self.refresh_page()
            return
        if mode == "general":
            chat.pop("mode", None)
        else:
            chat["mode"] = mode
        if chat["items"]:
            self.store.save_chat(chat, touch=False)
        self.toast.setText(A.MODES[mode]["name"] + " mode for this conversation")
        self.refresh_page()

    def start_assistant_message(self, text):
        self.assistant_draft = text
        self.refresh_page()
        box = getattr(self, "assistant_input", None)
        if box is not None:
            box.setFocus()
            box.moveCursor(QTextCursor.End)

    def file_assistant_chats(self, chat_ids, folder):
        """Put conversations in a folder, or take them out with an empty name. Filed ones are
        kept however many newer conversations follow."""
        moved = 0
        for chat_id in chat_ids:
            chat = self.stored_chat(chat_id)
            if chat is None:
                continue
            if folder:
                chat["folder"] = folder
            else:
                chat.pop("folder", None)
            if chat["items"]:
                self.store.save_chat(chat, touch=False)
                moved += 1
        if moved:
            self.toast.setText(
                ("Moved to “%s”" % folder if folder else "Taken out of the folder")
                + (" (%d conversations)" % moved if moved > 1 else "")
            )
        self.refresh_page()

    def show_conversations(self, anchor):
        chats = self.store.chats()
        current = self.current_chat()["id"]
        popup = ConversationList(
            self, chats, current, self.data["settings"]["timezone"], int(time.time() * 1000)
        )
        popup.move(anchor.mapToGlobal(anchor.rect().bottomRight()) - popup.rect().topRight())
        popup.show()
        self.assistant_conversations = popup

    def stored_chat(self, chat_id):
        """The open conversation when it is this one, else the stored one."""
        chat = self.assistant_chat
        return chat if chat and chat["id"] == chat_id else self.store.chat(chat_id)

    def rename_assistant_chat(self, chat_id):
        chat = self.stored_chat(chat_id)
        if chat is None:
            return
        title, ok = QInputDialog.getText(self, "Rename conversation", "Name", text=chat["title"])
        title = " ".join(title.split())[:200]
        if ok and title:
            chat["title"] = title
            self.store.save_chat(chat, touch=False)
            self.refresh_page()

    def pin_assistant_chat(self, chat_id, pinned):
        chat = self.stored_chat(chat_id)
        if chat is None:
            return
        chat["pinned"] = bool(pinned)
        self.store.save_chat(chat, touch=False)
        self.toast.setText("Pinned: it stays in the list" if pinned else "Unpinned")
        self.refresh_page()

    def delete_assistant_chat(self, chat_id=None):
        """Delete a conversation and its kept thinking from this device; Ctrl+Z brings it back."""
        self.delete_assistant_chats([chat_id or self.current_chat()["id"]])

    def delete_assistant_chats(self, chat_ids):
        """Delete conversations and their kept thinking from this device; Ctrl+Z brings them
        all back."""
        if self.assistant_job and self.assistant_job["chat_id"] in chat_ids:
            self.toast.setText("Stop the answer before deleting this conversation")
            return
        gone = []
        for chat_id in chat_ids:
            chat = self.store.chat(chat_id)
            if chat is None:
                continue
            gone.append((chat, [self.store.run(r["id"]) for r in self.store.runs(chat_id)]))
            self.store.remove_chat(chat_id)
        if self.assistant_chat and self.assistant_chat["id"] in chat_ids:
            self.assistant_chat = None
            self.assistant_find = None
        if gone:
            self.undo_action = lambda: self.restore_assistant_chats(gone)
            self.toast.setText(
                "Deleted “%s”. Ctrl+Z brings it back." % gone[0][0]["title"]
                if len(gone) == 1
                else "Deleted %d conversations. Ctrl+Z brings them back." % len(gone)
            )
        self.refresh_page()

    def restore_assistant_chat(self, chat, runs):
        self.restore_assistant_chats([(chat, runs)])

    def restore_assistant_chats(self, gone):
        for chat, runs in gone:
            self.store.save_chat(chat, touch=False)
            for run in runs:
                if run:
                    self.store.save_run(chat["id"], run)
        chat = gone[0][0]
        self.assistant_chat = self.store.chat(chat["id"])
        self.toast.setText(
            "“%s” is back" % chat["title"] if len(gone) == 1 else "%d conversations are back" % len(gone)
        )
        if self.page == "Assistant":
            self.refresh_page()
        else:
            self.navigate("Assistant")

    # Copying, exporting and finding -----------------------------------------------------------

    def chat_runs(self, chat, items=None):
        """The kept runs of a conversation's thinking items, by id."""
        runs = {}
        for item in chat["items"] if items is None else items:
            if item.get("type") == "thinking" and item.get("run") and item["run"] not in runs:
                runs[item["run"]] = self.store.run(item["run"])
        return runs

    def copy_assistant_chat(self):
        copy_text(T.markdown(self.current_chat(), thinking=False, tools=False))
        self.toast.setText("Copied the conversation")

    def answer_markdown(self, item, thinking=False):
        """An answer as Markdown, with the thinking of its turn before it when asked."""
        if not thinking:
            return item.get("text", "")
        chat = self.current_chat()
        index = next((i for i, x in enumerate(chat["items"]) if x is item), None)
        if index is None:
            return item.get("text", "")
        start = max((i for i in range(index) if chat["items"][i].get("type") == "user"), default=0)
        turn = chat["items"][start:index]
        runs = self.chat_runs(chat, turn)
        lines = []
        for x in turn:
            if x.get("type") == "thinking":
                run = runs.get(x.get("run")) if x.get("run") else None
                steps = (run or {}).get("steps") or T.legacy_steps(x.get("steps")) or T.summary_steps(x)
                lines += T.steps_markdown(steps)
        return "\n".join(lines + [item.get("text", "")]).strip()

    def copy_answer(self, item, thinking=False):
        copy_text(self.answer_markdown(item, thinking))
        self.toast.setText("Copied the answer" + (" with its thinking" if thinking else ""))

    def export_assistant_chat(self, thinking=False, tools=False):
        chat = self.current_chat()
        if not chat["items"]:
            return
        name = re.sub(r'[\\/:*?"<>|]+', " ", chat["title"]).strip()[:80] or "Conversation"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export conversation", str(Path.home() / (name + ".md")), "Markdown (*.md)"
        )
        if not path:
            return
        runs = self.chat_runs(chat) if thinking or tools else {}
        try:
            Path(path).write_text(T.markdown(chat, runs, thinking, tools), encoding="utf-8")
        except OSError as exc:
            error(self, exc)
            return
        self.toast.setText("Exported to " + path)

    def open_find(self):
        if self.page != "Assistant" or not self.current_chat()["items"]:
            return
        if self.assistant_find is None:
            self.assistant_find = {"text": "", "matches": [], "index": 0}
        self.show_find_bar(focus=True)

    def show_find_bar(self, focus):
        holder = getattr(self, "assistant_find_holder", None)
        if holder is None:
            return
        layout = holder.layout()
        bar = holder.findChild(FindBar)
        if bar is None:
            state = self.assistant_find
            bar = FindBar(state["text"], self.find_in_chat, self.find_step, self.close_find)
            layout.addWidget(bar)
            bar.show_count(state["index"], len(state["matches"]), state["text"])
        if focus:
            bar.field.setFocus()
            bar.field.selectAll()

    def close_find(self):
        self.assistant_find = None
        self.clear_found()
        holder = getattr(self, "assistant_find_holder", None)
        bar = holder.findChild(FindBar) if holder is not None else None
        if bar is not None:
            bar.hide()
            bar.deleteLater()
        box = getattr(self, "assistant_input", None)
        if box is not None:
            box.setFocus()

    def find_steps(self, item):
        if "summary" in item:
            run = self.store.run(item["run"]) if item.get("run") else None
            return (run or {}).get("steps") or T.summary_steps(item)
        return T.legacy_steps(item.get("steps"))

    def find_matches(self, chat, text):
        """[(item index, step index or None)] of the places the text occurs, case ignored."""
        needle = text.casefold()
        proposals = {p["id"]: p for p in chat["proposals"]}
        found = []
        for index, item in enumerate(chat["items"]):
            kind = item.get("type")
            if kind == "thinking":
                for number, step in enumerate(self.find_steps(item)):
                    hay = " ".join(str(step.get(k) or "") for k in ("text", "title", "name", "result"))
                    if needle in hay.casefold():
                        found.append((index, number))
            elif kind == "proposal":
                if needle in (proposals.get(item["id"]) or {}).get("summary", "").casefold():
                    found.append((index, None))
            elif needle in (item.get("text") or "").casefold():
                found.append((index, None))
        return found

    def find_in_chat(self, text):
        state = self.assistant_find
        if state is None:
            return
        state["text"] = text
        state["matches"] = self.find_matches(self.current_chat(), text) if text.strip() else []
        state["index"] = 0
        self.show_found()

    def find_step(self, step):
        state = self.assistant_find
        if not state or not state["matches"]:
            return
        state["index"] = (state["index"] + step) % len(state["matches"])
        self.show_found()

    def clear_found(self):
        for widget in self.__dict__.pop("_found", []):
            try:
                for view in widget.findChildren(TextView):
                    view.mark_found("")
                for text in widget.findChildren(QLabel) + ([widget] if isinstance(widget, QLabel) else []):
                    if text.hasSelectedText():
                        text.setText(text.text())
            except RuntimeError:
                pass

    def show_found(self):
        """Show the current match: scroll to it, open the thinking it is in, highlight it."""
        state = self.assistant_find
        holder = getattr(self, "assistant_find_holder", None)
        bar = holder.findChild(FindBar) if holder is not None else None
        self.clear_found()
        if bar is not None:
            bar.show_count(state["index"], len(state["matches"]), state["text"])
        if not state["matches"]:
            return
        chat = self.current_chat()
        index, step = state["matches"][state["index"]]
        item = chat["items"][index]
        widget = (self.assistant_widgets or {}).get(id(item))
        if widget is None:
            # The match is older than the items shown: show them all, then look again.
            if self.__dict__.get("_all_items") != chat["id"]:
                self.__dict__["_all_items"] = chat["id"]
                self.refresh_page()
                QTimer.singleShot(0, self.show_found)
            return
        target = widget
        if step is not None and isinstance(widget, RunView):
            widget.set_open(True)
            if step < len(widget.rows):
                target = widget.rows[step]
                target.mark_found(state["text"])
        else:
            for view in widget.findChildren(TextView):
                view.mark_found(state["text"])
            for text in widget.findChildren(QLabel) + ([widget] if isinstance(widget, QLabel) else []):
                where = text.text().casefold().find(state["text"].casefold())
                if where >= 0 and text.textInteractionFlags() & Qt.TextSelectableByMouse:
                    text.setSelection(where, len(state["text"]))
        self.__dict__["_found"] = [widget]
        area = getattr(self, "assistant_scroll", None)
        if area is not None:
            QTimer.singleShot(0, lambda: self._scroll_to(area, target))

    def _scroll_to(self, area, target):
        try:
            area.ensureWidgetVisible(target, 0, 80)
        except RuntimeError:
            pass

    # Asking -----------------------------------------------------------------------------------

    def send_assistant(self, text=None):
        if not isinstance(text, str):
            text = self.assistant_draft
        text = text.strip()
        if not text:
            return
        if self.assistant_job:
            self.toast.setText("Wait for the current answer, or press Stop")
            return
        try:
            client = self.ai_client(self.current_chat())
        except ValueError as exc:
            error(self, exc)
            return
        chat = self.current_chat()
        if A.mode_of(chat) == "code" and not Path(chat.get("code_folder") or "/nonexistent").is_dir():
            self.toast.setText("Choose the folder for the local AI to work in first")
            self.choose_code_folder(self.findChild(QPushButton, "codingFolderButton"))
            return
        now = int(time.time() * 1000)
        if self.assistant_editing == chat["id"]:
            self.send_edit(chat, client, text)
            return
        self.assistant_editing = None
        runs, _ = A.settle_versions(chat)
        if runs:
            self.store.remove_runs(ids=runs)
        chat["messages"].append({"role": "user", "content": text})
        chat["items"].append({"type": "user", "text": text, "at": now})
        if chat["title"] == "New chat":
            about = self.chat_ticket(chat)
            chat["title"] = A.chat_title((self.ticket_key(about) + ": " if about else "") + text)
        self.assistant_draft = ""
        self.save_chat(chat)
        self.ask_assistant(chat, client)

    # Versions of the latest turn ------------------------------------------------------------

    def edit_last_message(self):
        chat = self.current_chat()
        marks = self.turn_marks(chat)
        if self.assistant_job or not marks.get("user"):
            return
        self.assistant_editing = chat["id"]
        self.assistant_draft = marks["user"]["text"]
        self.refresh_page()

    def cancel_edit(self):
        self.assistant_editing = None
        self.assistant_draft = ""
        self.refresh_page()

    def send_edit(self, chat, client, text):
        """Ask again with the edited message, as a new version of the turn; Ctrl+Z goes back."""
        before = (chat.get("alt") or {}).get("current", 0)
        level = self.chat_level(chat)
        made = A.new_version(chat, "edit", level, text)
        self.assistant_editing = None
        self.assistant_draft = ""
        self.save_chat(chat)
        chat_id = chat["id"]
        self.undo_action = lambda: self.undo_edit(chat_id, before, made)
        self.ask_assistant(chat, client, level)
        self.toast.setText("Asking again with your edit… Ctrl+Z brings the earlier message back")

    def undo_edit(self, chat_id, before, made):
        chat = self.current_chat()
        if chat["id"] != chat_id or (chat.get("alt") or {}).get("current") != made:
            return
        job = self.assistant_job
        if job and job.get("chat_id") == chat_id:
            # The edited message's answer is dropped with it.
            self.assistant_job = None
            job["client"].abort()
        A.switch_version(chat, before)
        gone = A.drop_version(chat, made) or {}
        runs = [i["run"] for i in gone.get("items") or [] if i.get("type") == "thinking" and i.get("run")]
        dropped = {i["id"] for i in gone.get("items") or [] if i.get("type") == "proposal"}
        chat["proposals"] = [
            p for p in chat["proposals"] if p["id"] not in dropped or p["status"] != "pending"
        ]
        if runs:
            self.store.remove_runs(ids=runs)
        self.save_chat(chat)
        self.refresh_page()
        self.toast.setText("Your earlier message is back")

    def regenerate_answer(self):
        self.answer_again("again", self.answer_level(self.current_chat()))

    def think_harder(self):
        chat = self.current_chat()
        harder = A.next_level(self.answer_level(chat), A.levels(self.ai_caps()))
        if harder:
            self.answer_again("harder", harder)

    def answer_again(self, how, level):
        if self.assistant_job:
            self.toast.setText("Wait for the current answer, or press Stop")
            return
        try:
            client = self.ai_client(self.current_chat())
        except ValueError as exc:
            error(self, exc)
            return
        chat = self.current_chat()
        try:
            A.new_version(chat, how, level)
        except ValueError as exc:
            self.toast.setText(str(exc))
            return
        self.save_chat(chat)
        self.ask_assistant(chat, client, level)

    def show_version(self, index):
        if self.assistant_job:
            self.toast.setText("Wait for the current answer, or press Stop")
            return
        chat = self.current_chat()
        if A.switch_version(chat, index):
            self.save_chat(chat)
            self.refresh_page()

    def ask_assistant(self, chat, client, level=None):
        """Answer the conversation's last owner message in the background, at the given
        thinking level or the conversation's."""
        settings = self.data["settings"]
        level = level or self.chat_level(chat)
        self.__dict__.pop("_next_level", None)
        model = client.model or self.ai_model()
        trace, caps = self.assistant_trace(level, model)
        client.llama = caps.get("server") == "llama.cpp"
        job = {
            "chat_id": chat["id"],
            "client": client,
            "account": self.store.account["id"],
            "trace": trace,
            "caps": caps,
            "level": level,
        }
        self.assistant_job = job
        history = list(chat["messages"])
        snapshot = self.data
        mode = A.mode_of(chat)
        tools = A.mode_tools(mode)
        notes = "\n\n".join(
            n
            for n in (
                A.MODES[mode]["notes"],
                A.ticket_note(snapshot, chat["ticket_id"]) if chat.get("ticket_id") else "",
                A.proposal_notes(A.shown_proposals(chat)),
            )
            if n
        )
        inspect = settings["aiInspector"]
        knowledge = self.assistant_knowledge()
        files = TicketFiles(self.store)
        kept = dict(settings.get("aiCapabilities") or {})
        where = (settings["aiUrl"], settings["aiLauncher"])
        # One OCR reader per window, so the engine is looked for once (D-115).
        ocr = self.__dict__.setdefault("_ocr_reader", OCR.Reader())
        code_folder = chat.get("code_folder", "") if mode == "code" else ""
        rounds = A.MODES[mode].get("rounds", A.MAX_ROUNDS)
        auto = A.AUTO_TOOLS if settings["aiAutoApply"] else ()
        camera = self.screen_camera() if settings["aiScreenshots"] else None
        skill_folders = self.skill_folders() if settings["aiSkills"] else []
        # The Translation and General modes read and propose in the translation workbench (D-132).
        translation_setup = (
            (self.store.root, dict(self.store.account))
            if mode in ("translation", "general") and self.translate_supported() and self.workbench_ready()
            else None
        )
        web_setup = (
            (settings["aiSearchEngine"], settings["aiSearchUrl"], self.store.account["id"])
            if settings["aiWeb"]
            else None
        )

        def work():
            found = {}
            try:
                code = None
                run_notes = notes
                if code_folder:
                    # Looking at the folder runs git, so it happens here rather than on the GUI thread.
                    code = CG.Folder(code_folder)
                    run_notes = A.code_notes(code) + "\n\n" + notes
                # Skills are looked for again for each answer, so a skill dropped into the
                # folder works at once; only their front matter is read here (D-129).
                skills = SK.find(skill_folders) if skill_folders else []
                web = None
                if web_setup:
                    engine, searx, account = web_setup
                    web = WEB.Web(engine, WEB.search_key(account), searx)
                status = client.status()
                if status["running"]:
                    client.model = client.model or status["model"]
                    if client.model != model:
                        # The model was not known yet: set the run up for the one the server has.
                        fresh, setup = run_setup(level, client.model, where[0], kept, where[1])
                        caps.clear()
                        caps.update(fresh)
                        with trace.lock:
                            for name, value in setup.items():
                                setattr(trace, name, value)
                        client.llama = caps.get("server") == "llama.cpp"
                    trace.model = trace.model or client.model
                    trace.loading = not status.get("loaded", True)
                    # The router says which models read images; a single model's /props does.
                    found["vision"] = (status.get("vision") or {}).get(client.model)
                    if found["vision"] is None and status.get("loaded", True):
                        found["vision"] = bool((client.props().get("modalities") or {}).get("vision"))
                    if status.get("loaded", True) and not caps.get("server"):
                        found["caps"] = fresh = client.capabilities(probe=False)
                        trace.context = trace.context or fresh["context"]
                        client.llama = fresh["server"] == "llama.cpp"
                result = A.answer(
                    client,
                    history,
                    snapshot,
                    tools=tools,
                    notes=run_notes,
                    trace=trace,
                    level=level,
                    caps=caps,
                    inspect=inspect,
                    knowledge=knowledge,
                    files=files,
                    vision=bool(found.pop("vision", False)),
                    web=web,
                    ocr=ocr,
                    code=code,
                    rounds=rounds,
                    auto=auto,
                    camera=camera,
                    skills=skills,
                    translation=(
                        WB.AssistantAccess(*translation_setup, client.model or model or "local")
                        if translation_setup
                        else None
                    ),
                )
                return {**result, **found}
            except (llm.Aborted, A.Cancelled):
                return {"cancelled": True, **found}
            except llm.LocalModelError as exc:
                return {"error": str(exc), **found}
            except CG.CodeError as exc:
                return {"error": str(exc), **found}

        self.run_async(work, lambda result: self.assistant_answered(job, result), guard=False)
        timer = self.__dict__.get("_assistant_timer")
        if timer is None:
            timer = self.__dict__["_assistant_timer"] = QTimer(self)
            timer.timeout.connect(self.follow_answer)
        timer.start(FOLLOW_EVERY)
        self.refresh_page()

    def skills_folder(self):
        """The profile's own skills folder (D-129), beside the database and outside backups."""
        return Path(self.store.root) / "skills"

    def skill_folders(self):
        """Where skills come from: DayFrame's own, then the owner's, which win on a name."""
        return [(SK.builtin_folder(), "DayFrame"), (self.skills_folder(), "yours")]

    def screen_camera(self):
        camera = self.__dict__.get("_camera")
        if camera is None:
            camera = self.__dict__["_camera"] = ScreenCamera(self)
        return camera

    def follow_answer(self):
        """Bring the live answer up to date with what its run has added."""
        job, live = self.assistant_job, self.assistant_live
        if job is None or "trace" not in job:
            self.__dict__["_assistant_timer"].stop()
            return
        if live is None or self.page != "Assistant":
            return
        trace = job["trace"]
        if trace.version == live.version and int(trace.elapsed()) == int(live.seconds):
            return
        try:
            live.follow(trace.changes(live.known()), trace.sizes)
        except RuntimeError:
            self.assistant_live = None
            return
        # While pinned, the scroll range change brings the end into view by itself.
        if not self.__dict__.get("_pinned", True) and self.assistant_jump is not None:
            try:
                self.assistant_jump.show_if(True)
            except RuntimeError:
                self.assistant_jump = None

    def stop_assistant(self):
        self.abort_assistant()
        self.toast.setText("Stopping the answer…")

    def answer_now(self):
        job = self.assistant_job
        if job and "trace" in job and job["trace"].request_answer_now():
            self.toast.setText("Answering now from what it has so far…")

    def assistant_answered(self, job, result):
        if job is not self.assistant_job:
            return
        self.assistant_job = None
        if not self.store.account or self.store.account["id"] != job["account"]:
            return
        if result.get("caps"):
            self.remember_caps(result["caps"])
        chat = (
            self.assistant_chat
            if self.assistant_chat and self.assistant_chat["id"] == job["chat_id"]
            else None
        )
        chat = chat or self.store.chat(job["chat_id"])
        if chat is None:
            return
        trace = job["trace"]
        if result.get("cancelled"):
            trace.finish("stopped")
        elif result.get("error"):
            trace.finish("interrupted" if trace.received() else "failed", result["error"])
        record = result.get("run") or trace.record()
        if result.get("cancelled") or result.get("error"):
            result["partial"] = trace.partial()
        items = self.answer_items(chat, record, result)
        chat["items"] += items
        made = self.save_made_changes(chat, result.get("proposals") or [])
        self.save_chat(chat)
        self.keep_run(chat, items, record)
        self.show_new_items(chat, items, result)
        self.announce_answer(chat, record, result)
        if made and self.page != "Assistant":
            QTimer.singleShot(0, self.refresh_page)
        model = trace.model or job["client"].model
        if (
            self.probe_after_answer
            and not result.get("error")
            and not result.get("cancelled")
            and model
            and not self.ai_caps(model).get("probed")
        ):
            self.probe_ai(model)

    def answer_items(self, chat, record, result):
        """The transcript items for a finished answer: a note when the model changed, its
        thinking, then the answer (or what it got to and what stopped it, with Retry), then its
        proposals. Only a complete answer's messages join the conversation."""
        now = int(time.time() * 1000)
        summary = T.summary(record)
        items = []
        model = record.get("model") or ""
        if model and chat.get("model") and model != chat["model"]:
            items.append(
                {"type": "note", "text": "Now answering with %s (before: %s)." % (model, chat["model"])}
            )
        if model:
            chat["model"] = model
        keep = self.data["settings"]["aiKeepThinking"]
        if any(r["kind"] != "answer" for r in summary["rows"]) or summary["outcome"] != "answered":
            items.append(
                {
                    "type": "thinking",
                    "id": str(uuid.uuid4()),
                    "run": record["id"] if keep else "",
                    "summary": summary,
                }
            )
        stats = {k: summary[k] for k in STATS}
        if result.get("cancelled") or result.get("error") or result.get("ended"):
            if result.get("partial"):
                items.append(
                    {
                        "type": "assistant",
                        "text": result["partial"],
                        "at": now,
                        "stats": stats,
                        "partial": summary["outcome"],
                    }
                )
            if result.get("error"):
                items.append({"type": "error", "text": result["error"], "retry": True})
                self.assistant_status = None
                self.assistant_checked = 0.0
            else:
                items.append(
                    {"type": "note", "text": ENDINGS[result.get("ended") or "stopped"], "retry": True}
                )
            return items
        chat["messages"].extend(result["messages"])
        answer = {"type": "assistant", "text": result["reply"], "at": now, "stats": stats}
        if keep and record.get("inspect"):
            # An answer without thinking still points at its run for the Inspector.
            answer["run"] = record["id"]
        items.append(answer)
        chat["proposals"] += result["proposals"]
        items += [{"type": "proposal", "id": p["id"]} for p in result["proposals"]]
        if result.get("rounds_used"):
            items.append(
                {
                    "type": "note",
                    "text": "It used all %d tool rounds one answer may use. Continue lets it carry on."
                    % result["rounds_used"],
                    "continue": True,
                }
            )
        if result.get("outcome") == "length":
            limit = whole(llm.launcher_presets(self.data["settings"]["aiLauncher"], model).get("n-predict"))
            items.append(
                {
                    "type": "note",
                    "text": "The answer reached the length limit%s and stops there."
                    % (" of %s tokens" % "{:,}".format(limit) if limit else ""),
                    "continue": True,
                }
            )
        elif result.get("outcome") == "repeating":
            items.append(
                {
                    "type": "note",
                    "text": "The local AI began repeating itself, so the answer was stopped there. "
                    "Ask again or Think harder may go better.",
                }
            )
        return items

    def keep_unfinished_answer(self, ended):
        """Stop an answer in progress and keep what it had, when DayFrame closes ("closed") or
        the owner logs out ("logout"); the worker's own result is then ignored."""
        job = self.assistant_job
        if not job or "trace" not in job:
            return
        self.assistant_job = None
        job["client"].abort()
        if not self.store.account or self.store.account["id"] != job["account"]:
            return
        trace = job["trace"]
        trace.finish("closed" if ended == "closed" else "stopped")
        chat = self.assistant_chat
        if not chat or chat["id"] != job["chat_id"]:
            chat = self.store.chat(job["chat_id"])
        if chat is None:
            return
        record = trace.record()
        items = self.answer_items(chat, record, {"ended": ended, "partial": trace.partial()})
        chat["items"] += items
        self.save_chat(chat)
        self.keep_run(chat, items, record)

    def retry_assistant(self):
        """Ask the conversation's last question again after an answer that ended early."""
        if self.assistant_job:
            self.toast.setText("Wait for the current answer, or press Stop")
            return
        chat = self.current_chat()
        if not chat["messages"] or chat["messages"][-1].get("role") != "user":
            text = next((i["text"] for i in reversed(chat["items"]) if i.get("type") == "user"), "")
            if text:
                self.send_assistant(text)
            return
        try:
            client = self.ai_client(self.current_chat())
        except ValueError as exc:
            error(self, exc)
            return
        self.ask_assistant(chat, client)

    def continue_assistant(self):
        self.send_assistant(CONTINUE_TEXT)

    def prune_thinking(self):
        """Remove kept thinking older than the retention setting, once per sign-in."""
        account = (self.store.account or {}).get("id")
        days = self.data["settings"]["aiThinkingDays"]
        if not account or not days or self.__dict__.get("_pruned") == account:
            return
        self.__dict__["_pruned"] = account
        try:
            self.store.remove_runs(before=int(time.time() * 1000) - days * DAY_MS)
        except ValueError:
            pass

    def keep_run(self, chat, items, record):
        """Keep the answer's full run when its thinking or answer item points at it. Only the
        latest answers keep what the Inspector shows."""
        if not any(i.get("run") == record["id"] for i in items if i.get("type") in ("thinking", "assistant")):
            return
        try:
            self.store.save_run(chat["id"], T.fit(record))
        except ValueError as exc:
            self.toast.setText(str(exc))
            return
        if record.get("inspect"):
            self.store.drop_inspected(keep=INSPECTED_ANSWERS)

    def announce_answer(self, chat, record, result):
        """A notice under the bell (and a desktop toast) when an answer that took a while
        finishes while the owner is on another page, in another conversation or away from
        DayFrame. A stopped answer is not announced."""
        if (record.get("seconds") or 0) < SLOW_ANSWER or result.get("cancelled"):
            return False
        here = self.page == "Assistant" and self.assistant_chat is chat
        if here and self.isActiveWindow() and not self.isMinimized():
            return False
        if result.get("error"):
            title = "The local AI could not finish its answer"
        elif record.get("outcome") == "length":
            title = "The local AI's answer reached the length limit"
        else:
            title = "The local AI answered"
        body = "“%s” · %s" % (chat["title"], seconds_text(record["seconds"]))
        counts = changes_text(result.get("proposals") or [])
        if counts:
            body += " · " + counts
        return self.announce("assistant:" + record["id"], "assistant", title, body, "assistant:" + chat["id"])

    def answer_link_keys(self):
        """{"WRK-1A2B3C": ticket id} for linking ticket keys in answers, kept per snapshot."""
        cached = getattr(self, "assistant_link_keys", None)
        if cached is None or cached[0] is not self.data:
            keys = {
                W.ticket_key(self.data, t).upper(): t["id"]
                for t in self.data["ticket"]
                if not t.get("archived")
            }
            cached = self.assistant_link_keys = (self.data, keys)
        return cached[1]

    def open_answer_link(self, url):
        """A link in an answer: a ticket key opens the ticket, a date the calendar on that
        day, a web address the browser."""
        if url.scheme() == "dayframe":
            kind, _, value = url.path().partition("/")
            if kind == "ticket":
                if self.find_ticket(value):
                    QTimer.singleShot(0, lambda: self.open_ticket(value))
                else:
                    self.toast.setText("That ticket is no longer in DayFrame")
            elif kind == "day":
                QTimer.singleShot(0, lambda: self.home_open_calendar(value))
        elif url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    def show_new_items(self, chat, items, result):
        """Add the finished answer's items to the page without building it again."""
        if self.page != "Assistant" or self.assistant_chat is not chat or self.assistant_items is None:
            if self.page == "Assistant":
                QTimer.singleShot(0, self.refresh_page)
            else:
                counts = changes_text(result.get("proposals") or [])
                self.toast.setText("The local AI answered" + (" · " + counts if counts else ""))
            return
        try:
            live = self.assistant_live
            if live is not None:
                live.hide()
                live.deleteLater()
            self.assistant_live = None
            if self.assistant_jump is not None:
                self.assistant_jump.show_if(False)
            proposals = {p["id"]: p for p in chat["proposals"]}
            for made in self.assistant_turn_buttons:
                made.setEnabled(True)
            marks = self.turn_marks(chat)
            for item in items:
                widget = self.assistant_item(item, proposals, item is chat["items"][-1], marks)
                if widget is not None:
                    self.assistant_items.addWidget(widget)
                    if self.assistant_widgets is not None:
                        self.assistant_widgets[id(item)] = widget
            self.fill_pending_row()
            send = getattr(self, "assistant_send", None)
            if send is not None:
                send.setEnabled(True)
        except RuntimeError:
            QTimer.singleShot(0, self.refresh_page)
            return
        QTimer.singleShot(0, self.scroll_assistant_down)
        if result.get("error"):
            self.check_assistant(force=True)

    # Proposals --------------------------------------------------------------------------------

    def find_proposal(self, proposal_id):
        chat = self.current_chat()
        return next((p for p in chat["proposals"] if p["id"] == proposal_id), None)

    def _apply(self, p):
        """Run one proposal's command; returns the record before and after (for undo). A code
        change is written to its file, with its own undo plan in place of the records."""
        if p["method"] == "code.change":
            # A file in the coding folder: its undo plan puts the old text back (D-116).
            return "note", CG.apply_change(p["payload"])
        kind, record_id = p.get("kind"), p.get("record_id")
        before = self.store.read(kind, record_id) if kind and record_id else None
        with self.store.atomic():
            result = self.store.command(p["method"], p["payload"])
            for f in p.get("files") or []:
                # A note's pictures (D-128), with the ids its text already links to.
                content = base64.b64decode(f["data"])
                self.store.command(
                    "file.add", {**{k: v for k, v in f.items() if k != "data"}, "content": content}
                )
        if p["method"] in A.RESULT_UNDO:
            # What changed across several records; its undo plan is made from it.
            p["result"] = json.loads(json.dumps(result, default=str))
        after = self.store.read(kind, record_id) if kind and record_id else None
        return before, after

    def _applied(self, p, before, after):
        p["status"] = "applied"
        p["error"] = ""
        p["applied_at"] = int(time.time() * 1000)
        if before == "note":
            p["undo"] = after
        else:
            p["undo"] = A.with_files_undo(
                A.undo_plan(p, before, after), [f["id"] for f in p.get("files") or []]
            )
        # Applied pictures live in the database now; the conversation keeps only their names.
        for f in p.get("files") or []:
            f.pop("data", None)
        if p["method"] == "post.capture":
            for picture in p["payload"].get("attachments") or []:
                picture["data"] = ""

    def apply_proposal(self, proposal_id):
        p = self.find_proposal(proposal_id)
        if not p or p["status"] in ("applied", "running"):
            return
        if p["method"] == "code.run":
            self.run_code_proposal(p)
            return
        try:
            before, after = self._apply(p)
        except Exception as exc:
            p["status"] = "failed"
            p["error"] = str(exc)
        else:
            self._applied(p, before, after)
            if p["undo"]:
                self.undo_action = lambda: self.undo_proposal(proposal_id)
        self.save_chat(self.current_chat())
        self.refresh()
        if p["status"] == "applied":
            self.toast.setText("Applied" + (" · Ctrl+Z to undo" if p["undo"] else ""))

    def apply_all_proposals(self):
        """Apply every waiting proposal together: all of them, or none if one fails."""
        pending = [p for p in A.shown_proposals(self.current_chat()) if p["status"] == "pending"]
        if not pending:
            return
        results = []
        failed = None
        # Code changes are files, outside the transaction: they are written once the rest
        # succeeded. Commands run one at a time, from their own cards.
        notes = [p for p in pending if p["method"] == "code.change"]
        pending = [p for p in pending if p not in notes and p["method"] != "code.run"]
        try:
            with self.store.atomic():
                for p in pending:
                    failed = p
                    results.append((p, *self._apply(p)))
                failed = None
        except Exception as exc:
            if failed is not None:
                failed["error"] = str(exc)
            self.save_chat(self.current_chat())
            self.refresh()
            self.toast.setText("Nothing was applied: one change could not be made")
            return
        for p in notes:
            try:
                results.append((p, *self._apply(p)))
            except Exception as exc:
                p["status"] = "failed"
                p["error"] = str(exc)
        for p, before, after in results:
            self._applied(p, before, after)
        self.save_chat(self.current_chat())
        self.refresh()
        self.toast.setText("Applied %d changes" % len(results))

    def save_made_changes(self, chat, proposals):
        """Save the changes an answer made itself (D-128): all of them together, or none if one
        fails, and then they wait on their cards like any proposal. Ctrl+Z undoes them."""
        made = [p for p in proposals if p.get("auto") and p["status"] == "pending"]
        if not made:
            return 0
        results = []
        failed = None
        try:
            with self.store.atomic():
                for p in made:
                    failed = p
                    results.append((p, *self._apply(p)))
                failed = None
        except Exception as exc:
            for p in made:
                p["auto"] = False
            if failed is not None:
                failed["error"] = str(exc)
            self.data = self.store.snapshot()
            self.toast.setText("The local AI's changes could not be saved; they wait for you to apply them")
            return 0
        for p, before, after in results:
            self._applied(p, before, after)
        self.data = self.store.snapshot()
        undoable = [p["id"] for p in made if p.get("undo")]
        if undoable:
            self.undo_action = lambda: self.undo_made_changes(chat["id"], undoable)
        return len(made)

    def undo_made_changes(self, chat_id, ids):
        """Ctrl+Z after an answer that made changes: undo them, the latest first."""
        chat = self.current_chat() if self.current_chat()["id"] == chat_id else self.store.chat(chat_id)
        if chat is None:
            return
        for proposal_id in reversed(ids):
            self.undo_proposal(proposal_id, chat)

    def skip_proposals(self, ids):
        for proposal_id in ids:
            p = self.find_proposal(proposal_id)
            if p and p["status"] == "pending":
                p["status"] = "skipped"
        self.save_chat(self.current_chat())
        self.refresh_page()

    def undo_proposal(self, proposal_id, chat=None):
        chat = chat or self.current_chat()
        p = next((x for x in chat["proposals"] if x["id"] == proposal_id), None)
        if not p or p["status"] != "applied":
            return
        plan = p.get("undo")
        if plan and plan["method"] == "code.restore":
            try:
                CG.restore(plan)
            except Exception as exc:
                error(self, exc)
                return
            p["status"] = "undone"
            self.save_chat(chat)
            self.refresh()
            self.toast.setText("Undone")
            return
        current = self.store.read(plan["kind"], plan["id"]) if plan and plan.get("kind") else None
        problem = A.undo_blocker(plan, current)
        if problem:
            error(self, problem)
            return
        try:
            with self.store.atomic():
                for method, payload in A.undo_steps(plan):
                    self.store.command(method, payload)
        except Exception as exc:
            error(self, exc)
            return
        p["status"] = "undone"
        self.save_chat(chat)
        self.refresh()
        self.toast.setText("Undone")

    # Weekly summary ---------------------------------------------------------------------------

    def draft_summary_with_ai(self):
        """Fill the weekly summary box with a draft from the local model; saving stays manual."""
        if self.assistant_job:
            self.toast.setText("The local AI is answering in the Assistant; try again when it finishes")
            return
        try:
            client = self.ai_client()
        except ValueError as exc:
            error(self, exc)
            return
        sheet = self.week_sheet()
        messages = A.summary_messages(W.plain_text(sheet), sheet["lang"])
        job = {
            "chat_id": "",
            "client": client,
            "account": self.store.account["id"],
            "week": sheet["week_start"],
        }
        self.assistant_job = job
        self.toast.setText("Asking the local AI for a summary…")
        buttons = getattr(self, "week_summary_actions", None)
        if buttons is not None:
            buttons.setEnabled(False)

        def work():
            try:
                if not client.model:
                    client.model = client.status()["model"]
                return {"text": A.clean_summary(client.chat(messages)["content"])}
            except llm.Aborted:
                return {"cancelled": True}
            except llm.LocalModelError as exc:
                return {"error": str(exc)}

        self.run_async(work, lambda result: self.summary_drafted(job, result), guard=False)

    def summary_drafted(self, job, result):
        if job is not self.assistant_job:
            return
        self.assistant_job = None
        if not self.store.account or self.store.account["id"] != job["account"]:
            return
        editor = getattr(self, "week_summary", None)
        try:
            same_week = (
                self.page == "Time" and editor is not None and self.time_sunday().isoformat() == job["week"]
            )
            if same_week:
                self.week_summary_actions.setEnabled(True)
        except RuntimeError:
            same_week = False
        if result.get("cancelled"):
            return
        if result.get("error"):
            error(self, result["error"])
            return
        if not result["text"]:
            self.toast.setText("The local AI returned an empty summary")
            return
        if not same_week:
            self.toast.setText("The summary draft arrived after you left that week; ask again there")
            return
        current = editor.toPlainText().strip()
        editor.setPlainText(current + ("\n\n" if current else "") + result["text"])
        self.toast.setText("Draft added. Edit it, then Save summary")
