"""Assistant page (D-095): chat with the local model that LLMLauncher runs on this computer.

The model reads DayFrame through tools and proposes changes; nothing is written until the
owner applies a proposal. Applied proposals keep an undo plan. Conversations are stored on
this device only (Store.save_chat). Answers run in a worker that never touches the Store, so a
slow model never keeps DayFrame from closing; Stop and closing abort the request.
"""

from __future__ import annotations

import json
import time
import uuid

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout

from ...core import weekly as W
from ...integrations import assistant as A
from ...integrations import llm
from ..code_dialogs import confirm
from ..theme import CURRENT, icon
from ..views.thinking import ThinkingSection
from ..widgets import button, column, combo, error, fit_combo_width, label, panel, row, scroll

SUGGESTIONS = (
    "What is due this week?",
    "Plan my day around my calendar",
    "Which tickets have no due date?",
    "Draft this week's summary",
)
STATUS_TEXT = {
    "pending": "Waiting for you",
    "applied": "Applied",
    "skipped": "Skipped",
    "failed": "Could not apply",
    "undone": "Undone",
}
CHECK_EVERY = 30
# How often the open thinking section follows the answer, in milliseconds.
FOLLOW_EVERY = 250


def new_chat():
    return {"id": str(uuid.uuid4()), "title": "New chat", "messages": [], "items": [], "proposals": []}


class PromptBox(QPlainTextEdit):
    """The message box: Shift+Enter or Ctrl+Enter sends, Enter starts a new line."""

    def __init__(self, text, send):
        super().__init__(text)
        self.send = send

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and event.modifiers() & (
            Qt.ShiftModifier | Qt.ControlModifier
        ):
            event.accept()
            self.send()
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

    # State ----------------------------------------------------------------------------------

    def ai_client(self):
        settings = self.data["settings"]
        return llm.Client(settings["aiUrl"], settings["aiModel"])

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

    def abort_assistant(self):
        job = self.assistant_job
        if job:
            job["client"].abort()

    def opened_steps(self):
        """Ids of finished thinking sections the owner opened, so a refresh keeps them open."""
        return self.__dict__.setdefault("_opened_steps", set())

    # Page -----------------------------------------------------------------------------------

    def show_assistant(self):
        chat = self.current_chat()
        self.check_assistant()
        self.work_layout.addWidget(self.assistant_header(chat))
        content, body = column(spacing=8)
        content.setObjectName("assistantTranscript")
        if not chat["items"]:
            intro = label(
                "Ask about your projects, tickets, calendar and time, or ask for changes. The assistant "
                "runs on this computer through LLMLauncher. It reads DayFrame freely; every change it "
                "suggests appears as a card that you apply or skip.",
                "muted",
            )
            intro.setWordWrap(True)
            body.addWidget(intro)
            suggestions = row(
                *[button(text, lambda _=False, t=text: self.send_assistant(t)) for text in SUGGESTIONS]
            )
            suggestions.layout().addStretch()
            body.addWidget(suggestions)
        proposals = {p["id"]: p for p in chat["proposals"]}
        for item in chat["items"]:
            widget = self.assistant_item(item, proposals)
            if widget is not None:
                body.addWidget(widget)
        pending = [p for p in chat["proposals"] if p["status"] == "pending"]
        if len(pending) > 1:
            body.addWidget(
                row(
                    None,
                    button("Skip all", lambda: self.skip_proposals([p["id"] for p in pending]), "times"),
                    button("Apply all (%d)" % len(pending), self.apply_all_proposals, "check-double", True),
                )
            )
        self.assistant_live = None
        job = self.assistant_job
        if job and job["chat_id"] == chat["id"]:
            live = ThinkingSection([], live=True, on_stop=self.stop_assistant)
            live.follow(job["trace"].view())
            if not live.steps:
                hint = label(
                    "The first answer after LLMLauncher unloads an idle model waits for it to load.", "muted"
                )
                hint.setWordWrap(True)
                hint.setObjectName("assistantWaitHint")
                body.addWidget(hint)
            body.addWidget(live)
            self.assistant_live = live
        body.addStretch()
        area = scroll(content)
        area.setObjectName("assistantScroll")
        self.assistant_scroll = area
        self.work_layout.addWidget(area, 1)
        self.work_layout.addWidget(self.assistant_input_row())
        QTimer.singleShot(0, self.scroll_assistant_down)

    def assistant_header(self, chat):
        status = self.assistant_status
        if status is None:
            text, color = "Checking the local AI…", CURRENT["muted"]
        elif status["running"]:
            text, color = "Ready · " + (status["model"] or "local model"), CURRENT["accent"]
        else:
            text, color = "Local AI is not running", CURRENT["warning"]
        dot = QLabel()
        dot.setPixmap(icon("circle", color).pixmap(10, 10))
        state = label(text, "muted")
        state.setObjectName("assistantState")
        if status and status.get("error"):
            state.setToolTip(status["error"])
        chats = self.store.chats()
        items = [(c["id"], c["title"]) for c in chats]
        if chat["id"] not in [c["id"] for c in chats]:
            items.insert(0, (chat["id"], chat["title"]))
        picker = combo(items, chat["id"])
        picker.setAccessibleName("Conversation")
        picker.setMaximumWidth(320)
        fit_combo_width(picker)
        picker.currentIndexChanged.connect(lambda _: self.open_chat(picker.currentData()))
        parts = [dot, state]
        if status is not None and not status["running"]:
            parts.append(button("Start LLMLauncher", self.start_llm_launcher, "play"))
        parts.append(button("", lambda: self.check_assistant(force=True), "sync-alt"))
        parts[-1].setToolTip("Check the connection again")
        parts[-1].setAccessibleName("Check the connection")
        parts += [None, picker, button("New chat", self.new_assistant_chat, "plus")]
        remove = button("", self.delete_assistant_chat, "trash-alt")
        remove.setToolTip("Delete this conversation")
        remove.setAccessibleName("Delete conversation")
        remove.setEnabled(bool(chat["items"]))
        parts.append(remove)
        return row(*parts)

    def assistant_item(self, item, proposals):
        kind = item.get("type")
        if kind == "proposal":
            proposal = proposals.get(item["id"])
            return self.proposal_card(proposal) if proposal else None
        if kind == "thinking":
            opened = self.opened_steps()
            key = item.get("id", "")

            def remember(visible):
                (opened.add if visible else opened.discard)(key)

            return ThinkingSection(item["steps"], item.get("seconds", 0), key in opened, on_toggle=remember)
        if kind == "activity":
            line = label("· " + item["text"], "muted")
            line.setWordWrap(True)
            return line
        if kind in ("error", "note"):
            line = label(item["text"], "warning" if kind == "error" else "muted")
            line.setWordWrap(True)
            return line
        card = QFrame()
        card.setObjectName("postCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 6, 10, 8)
        layout.setSpacing(3)
        who = "You" if kind == "user" else "Local AI"
        layout.addWidget(
            label(
                who
                + (
                    "  ·  " + time.strftime("%H:%M", time.localtime(item["at"] / 1000))
                    if item.get("at")
                    else ""
                ),
                "muted",
            )
        )
        text = QLabel(item.get("text", ""))
        text.setTextFormat(Qt.PlainText if kind == "user" else Qt.MarkdownText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        text.setOpenExternalLinks(False)
        layout.addWidget(text)
        if kind == "user":
            wrapper = QFrame()
            outer = QHBoxLayout(wrapper)
            outer.setContentsMargins(60, 0, 0, 0)
            outer.addWidget(card)
            return wrapper
        return card

    def proposal_card(self, p):
        card, layout = panel()
        card.setObjectName("panel")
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
                button("Apply", lambda: self.apply_proposal(pid), "check", True),
            ]
        elif p["status"] == "applied" and p.get("undo"):
            actions.append(button("Undo", lambda: self.undo_proposal(pid), "undo"))
        elif p["status"] in ("failed", "skipped"):
            actions.append(button("Apply", lambda: self.apply_proposal(pid), "check"))
        layout.addWidget(row(*actions))
        if p.get("error"):
            problem = label(p["error"], "warning")
            problem.setWordWrap(True)
            layout.addWidget(problem)
        return card

    def assistant_input_row(self):
        box = PromptBox(self.assistant_draft, self.send_assistant)
        box.setObjectName("assistantInput")
        box.setAccessibleName("Message to the local AI")
        box.setPlaceholderText(
            "Ask about your work or ask for changes. Shift+Enter sends; Enter starts a new line."
        )
        box.setFixedHeight(max(64, box.fontMetrics().height() * 4))
        box.textChanged.connect(lambda: setattr(self, "assistant_draft", box.toPlainText()))
        self.assistant_input = box
        send = button("Send", self.send_assistant, "paper-plane", True)
        send.setEnabled(self.assistant_job is None)
        send.setObjectName("assistantSend")
        frame = QFrame()
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.addWidget(box, 1)
        layout.addWidget(send, 0, Qt.AlignBottom)
        QTimer.singleShot(0, lambda: box.setFocus() if self.page == "Assistant" else None)
        return frame

    def scroll_assistant_down(self):
        area = getattr(self, "assistant_scroll", None)
        try:
            if area is not None and self.page == "Assistant":
                area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        except RuntimeError:
            pass

    # Connection -------------------------------------------------------------------------------

    def check_assistant(self, force=False):
        if self.assistant_checking or (not force and time.monotonic() - self.assistant_checked < CHECK_EVERY):
            return
        try:
            client = self.ai_client()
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
        QTimer.singleShot(0, self.refresh_page)

    def new_assistant_chat(self):
        if self.assistant_chat and not self.assistant_chat["items"]:
            return
        self.assistant_chat = new_chat()
        self.refresh_page()

    def delete_assistant_chat(self):
        chat = self.current_chat()
        if self.assistant_job and self.assistant_job["chat_id"] == chat["id"]:
            self.toast.setText("Stop the answer before deleting this conversation")
            return
        if not confirm(
            self,
            "Delete conversation",
            "Delete “" + chat["title"] + "” from this device? Changes you applied stay in DayFrame.",
            action="Delete",
        ):
            return
        self.store.remove_chat(chat["id"])
        self.assistant_chat = None
        self.refresh_page()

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
            client = self.ai_client()
        except ValueError as exc:
            error(self, exc)
            return
        chat = self.current_chat()
        now = int(time.time() * 1000)
        chat["messages"].append({"role": "user", "content": text})
        chat["items"].append({"type": "user", "text": text, "at": now})
        if chat["title"] == "New chat":
            chat["title"] = A.chat_title(text)
        self.assistant_draft = ""
        self.save_chat(chat)
        trace = A.Trace()
        job = {"chat_id": chat["id"], "client": client, "account": self.store.account["id"], "trace": trace}
        self.assistant_job = job
        history = list(chat["messages"])
        snapshot = self.data
        notes = A.proposal_notes(chat["proposals"])

        def work():
            try:
                if not client.model:
                    client.model = client.status()["model"]
                return A.answer(client, history, snapshot, notes=notes, trace=trace)
            except llm.Aborted:
                return {"cancelled": True}
            except A.Cancelled:
                return {"cancelled": True}
            except llm.LocalModelError as exc:
                return {"error": str(exc)}

        self.run_async(work, lambda result: self.assistant_answered(job, result), guard=False)
        timer = self.__dict__.get("_assistant_timer")
        if timer is None:
            timer = self.__dict__["_assistant_timer"] = QTimer(self)
            timer.timeout.connect(self.follow_answer)
        timer.start(FOLLOW_EVERY)
        self.refresh_page()

    def follow_answer(self):
        """Bring the open thinking section up to date with the answer in progress."""
        job, live = self.assistant_job, self.assistant_live
        if job is None:
            self.__dict__["_assistant_timer"].stop()
            return
        if live is None or self.page != "Assistant":
            return
        view = job["trace"].view()
        if view[0] == live.version and int(view[3]) == int(live.seconds):
            return
        area = getattr(self, "assistant_scroll", None)
        try:
            at_end = (
                area is not None
                and area.verticalScrollBar().value() >= area.verticalScrollBar().maximum() - 4
            )
            live.version = view[0]
            live.follow(view)
            if view[1]:
                hint = self.findChild(QLabel, "assistantWaitHint")
                if hint is not None:
                    hint.hide()
        except RuntimeError:
            self.assistant_live = None
            return
        if at_end:
            QTimer.singleShot(0, self.scroll_assistant_down)

    def stop_assistant(self):
        self.abort_assistant()
        self.toast.setText("Stopping the answer…")

    def assistant_answered(self, job, result):
        if job is not self.assistant_job:
            return
        self.assistant_job = None
        if not self.store.account or self.store.account["id"] != job["account"]:
            return
        chat = (
            self.assistant_chat
            if self.assistant_chat and self.assistant_chat["id"] == job["chat_id"]
            else None
        )
        chat = chat or self.store.chat(job["chat_id"])
        if chat is None:
            return
        now = int(time.time() * 1000)
        # The steps go with the reply, folded; an answer that was stopped or failed keeps the
        # steps it got to.
        record = result.get("run") or job["trace"].record()
        thinking = {
            "steps": [
                {"kind": s["kind"], "text": s["text"]}
                for s in record["steps"]
                if s["kind"] in ("think", "tool", "note")
            ],
            "seconds": round(record["seconds"]),
        }
        if thinking["steps"]:
            chat["items"].append({"type": "thinking", "id": str(uuid.uuid4()), **thinking})
        if result.get("cancelled"):
            chat["items"].append({"type": "note", "text": "Stopped."})
        elif result.get("error"):
            chat["items"].append({"type": "error", "text": result["error"]})
            self.assistant_status = None
            self.assistant_checked = 0.0
        else:
            chat["messages"].extend(result["messages"])
            chat["items"].append({"type": "assistant", "text": result["reply"], "at": now})
            chat["proposals"] += result["proposals"]
            chat["items"] += [{"type": "proposal", "id": p["id"]} for p in result["proposals"]]
        self.save_chat(chat)
        if self.page == "Assistant":
            QTimer.singleShot(0, self.refresh_page)
        else:
            count = len(result.get("proposals") or [])
            self.toast.setText(
                "The local AI answered"
                + (" with %d proposal%s" % (count, "" if count == 1 else "s") if count else "")
            )

    # Proposals --------------------------------------------------------------------------------

    def find_proposal(self, proposal_id):
        chat = self.current_chat()
        return next((p for p in chat["proposals"] if p["id"] == proposal_id), None)

    def _apply(self, p):
        """Run one proposal's command; returns the record before and after (for undo)."""
        kind, record_id = p.get("kind"), p.get("record_id")
        before = self.store.read(kind, record_id) if kind and record_id else None
        self.store.command(p["method"], p["payload"])
        after = self.store.read(kind, record_id) if kind and record_id else None
        return before, after

    def _applied(self, p, before, after):
        p["status"] = "applied"
        p["error"] = ""
        p["applied_at"] = int(time.time() * 1000)
        p["undo"] = A.undo_plan(p, before, after)

    def apply_proposal(self, proposal_id):
        p = self.find_proposal(proposal_id)
        if not p or p["status"] == "applied":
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
        pending = [p for p in self.current_chat()["proposals"] if p["status"] == "pending"]
        if not pending:
            return
        results = []
        failed = None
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
        for p, before, after in results:
            self._applied(p, before, after)
        self.save_chat(self.current_chat())
        self.refresh()
        self.toast.setText("Applied %d changes" % len(results))

    def skip_proposals(self, ids):
        for proposal_id in ids:
            p = self.find_proposal(proposal_id)
            if p and p["status"] == "pending":
                p["status"] = "skipped"
        self.save_chat(self.current_chat())
        self.refresh_page()

    def undo_proposal(self, proposal_id):
        p = self.find_proposal(proposal_id)
        if not p or p["status"] != "applied":
            return
        plan = p.get("undo")
        current = self.store.read(plan["kind"], plan["id"]) if plan else None
        problem = A.undo_blocker(plan, current)
        if problem:
            error(self, problem)
            return
        try:
            self.store.command(plan["method"], plan["payload"])
        except Exception as exc:
            error(self, exc)
            return
        p["status"] = "undone"
        self.save_chat(self.current_chat())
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
