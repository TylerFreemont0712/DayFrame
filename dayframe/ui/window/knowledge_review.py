"""Knowledge's second phase (docs/product/KNOWLEDGE.md): the Inbox with filing suggestions, the
Review queue for proposals from Claude and the local AI, summaries drafted when a ticket is
finished, a note's version history, the owner's templates, and pictures pasted into notes.

Claude's MCP server never writes the database: it leaves proposals as files in the profile's
review-inbox folder, which collect_reviews moves into the device-only review_items table. A
proposal runs only when the owner applies it, through the same Store commands and undo plans
as the Assistant's proposals.
"""

from __future__ import annotations

import time
from datetime import datetime

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QVBoxLayout,
)

from ...core import domain as D
from ...core import knowledge as KN
from ...data import knowledge as KD
from ...integrations import assistant as A
from ...integrations import llm
from ..theme import icon
from ..widgets import FormDialog, ask_text, button, column, error, label, row, scroll

# How often the review-inbox folder is looked at, in seconds.
REVIEW_CHECK_S = 10
# A finished ticket's summary is asked for this long after, so a ticket finished by mistake and
# reopened costs nothing.
SUMMARY_DELAY_MS = 15000
# Decided review items shown under the waiting ones.
SHOWN_DECIDED = 12
PREVIEW_CHARS = 600
STATE_TEXT = {"applied": "Applied", "skipped": "Skipped", "undone": "Undone"}


def proposal_lines(p):
    """What a proposal would change, in plain lines for its card."""
    payload = p.get("payload") or {}
    lines = []
    if p.get("method") == "note.append":
        if payload.get("heading"):
            lines.append("Under the heading: " + payload["heading"])
        lines.append(str(payload.get("text", ""))[:PREVIEW_CHARS])
    elif p.get("method") == "note.save" and "summary" in payload and "body" not in payload:
        lines.append(str(payload["summary"])[:PREVIEW_CHARS])
    elif p.get("method") == "note.save":
        for field in ("title", "folder", "tags"):
            if payload.get(field):
                value = payload[field]
                lines.append(
                    field.capitalize()
                    + ": "
                    + (" ".join("#" + t for t in value) if field == "tags" else value)
                )
        lines.append(str(payload.get("body", ""))[:PREVIEW_CHARS])
    else:
        fields = payload.get("ticket", payload) if p.get("method") == "ticket.capture" else payload
        for field, value in fields.items():
            if field in ("id", "source", "project_id", "parent_id", "dependencies") or value in (
                "",
                None,
                [],
            ):
                continue
            if field == "status":
                value = D.STATUS_NAMES.get(value, value)
            text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            lines.append("%s: %s" % (field.replace("_", " ").capitalize(), text[:PREVIEW_CHARS]))
    return [line for line in lines if line.strip()]


class KnowledgeReviewMixin:
    knowledge_mode = ""
    _review_checked = 0.0
    _summary_queue = None
    _summary_running = False

    # Review queue -------------------------------------------------------------------------------

    def collect_reviews(self, force=False):
        """Move proposals the MCP server left in the profile into the Review queue."""
        if not self.store.account or (not force and time.time() - self._review_checked < REVIEW_CHECK_S):
            return 0
        first = not self._review_checked
        self._review_checked = time.time()
        moved = 0
        for path, item in KD.waiting_reviews(self.store.root, self.store.account["id"]):
            try:
                self.store.command("review.add", item)
            except ValueError:
                pass
            try:
                path.unlink()
            except OSError:
                continue
            moved += 1
        if moved:
            self.update_review_count()
            self.toast.setText(
                "Claude proposed %s · see Review in Knowledge"
                % ("a change" if moved == 1 else "%d changes" % moved)
            )
            if self.page == "Knowledge" and self.knowledge_mode == "review":
                QTimer.singleShot(0, self.refresh_page)
        elif first:
            self.update_review_count()
        return moved

    def review_count(self):
        try:
            return len(self.store.review_items("pending"))
        except ValueError:
            return 0

    def update_review_count(self):
        """The rail's Knowledge button says how many proposals wait."""
        nav = getattr(self, "nav", {}).get("Knowledge")
        if nav is None:
            return
        count = self.review_count()
        nav.setToolTip("Knowledge" + (" · %d to review" % count if count else ""))
        nav.setAccessibleName(nav.toolTip())

    def show_review(self):
        items = self.store.review_items()
        waiting = [i for i in items if i["state"] == "pending"]
        decided = [i for i in items if i["state"] != "pending"][:SHOWN_DECIDED]
        content, body = column(spacing=8)
        body.addWidget(label("REVIEW", "section"))
        note = label(
            "Changes Claude and the local AI proposed. Nothing happens until you apply one; Ctrl+Z "
            "takes an applied one back.",
            "muted",
        )
        note.setWordWrap(True)
        body.addWidget(note)
        if not waiting:
            body.addWidget(label("Nothing waits for review.", "muted"))
        for item in waiting:
            body.addWidget(self.review_card(item))
        if decided:
            body.addWidget(label("DECIDED", "section"))
            for item in decided:
                body.addWidget(self.review_card(item))
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def review_card(self, item):
        card = QFrame()
        card.setObjectName("panel")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        when = datetime.fromtimestamp(item["created_at"] / 1000).strftime("%Y-%m-%d %H:%M")
        head = label(item["summary"], "section")
        head.setWordWrap(True)
        layout.addWidget(head)
        state = STATE_TEXT.get(item["state"], "")
        layout.addWidget(
            label("From " + item["source"] + " · " + when + (" · " + state if state else ""), "muted")
        )
        for p in item["proposals"]:
            if len(item["proposals"]) > 1:
                layout.addWidget(label("• " + p.get("summary", p["method"])))
            preview = "\n".join(proposal_lines(p))
            if preview:
                text = label(preview)
                text.setWordWrap(True)
                text.setTextInteractionFlags(Qt.TextSelectableByMouse)
                layout.addWidget(text)
        if item["state"] == "pending":
            layout.addWidget(
                row(
                    None,
                    button("Skip", lambda: self.skip_review(item["id"]), "times"),
                    button("Apply", lambda: self.apply_review(item["id"]), "check", True),
                )
            )
        return card

    def apply_review(self, review_id):
        item = next((i for i in self.store.review_items("pending") if i["id"] == review_id), None)
        if item is None:
            return
        plans = []
        try:
            with self.store.atomic():
                for p in item["proposals"]:
                    kind, record_id = p.get("kind"), p.get("record_id")
                    before = self.store.read(kind, record_id) if kind and record_id else None
                    self.store.command(p["method"], p["payload"])
                    after = self.store.read(kind, record_id) if kind and record_id else None
                    plans.append(A.undo_plan(p, before, after))
                self.store.command(
                    "review.decide", {"id": review_id, "state": "applied", "result": {"undo": plans}}
                )
        except Exception as exc:  # noqa: BLE001 - shown; nothing was applied
            error(self, exc)
            return
        self.refresh()
        self.update_review_count()
        if all(plans):
            self.undo_action = lambda: self.undo_review(review_id)
            self.toast.setText("Applied · Ctrl+Z to undo")
        else:
            self.toast.setText("Applied")

    def undo_review(self, review_id):
        item = next((i for i in self.store.review_items("applied") if i["id"] == review_id), None)
        if item is None or not item["result"]:
            return
        plans = item["result"].get("undo") or []
        for plan in plans:
            current = self.store.read(plan["kind"], plan["id"]) if plan and plan.get("kind") else None
            problem = A.undo_blocker(plan, current)
            if problem:
                error(self, problem)
                return
        try:
            with self.store.atomic():
                for plan in reversed(plans):
                    for method, payload in A.undo_steps(plan):
                        self.store.command(method, payload)
                self.store.command(
                    "review.decide", {"id": review_id, "state": "undone", "result": item["result"]}
                )
        except Exception as exc:  # noqa: BLE001 - shown; nothing was undone
            error(self, exc)
            return
        self.refresh()
        self.update_review_count()
        self.toast.setText("Undone")

    def skip_review(self, review_id):
        if self.execute("review.decide", {"id": review_id, "state": "skipped"}, refresh=False):
            self.undo_action = lambda: self.execute("review.decide", {"id": review_id, "state": "pending"})
            self.update_review_count()
            self.refresh_page()
            self.toast.setText("Skipped · Ctrl+Z puts it back")

    # Summaries when a ticket is finished ---------------------------------------------------------

    def local_ai_ready(self):
        """Whether the Assistant last saw the local AI running with its model loaded. Finished
        tickets never start a model or reach for one the owner has not used this session."""
        status = getattr(self, "assistant_status", None) or {}
        return bool(status.get("running") and status.get("loaded"))

    def knowledge_changed(self, before, after):
        """After a change: tickets that were just finished get a summary drafted by the local AI,
        which waits in Review (D-125)."""
        if not before or not after:
            return
        settings = after["settings"]
        if not (settings.get("notesAssistant", True) and settings.get("knowledgeSummaries", True)):
            return
        if not self.local_ai_ready():
            return
        done = {t["id"] for t in before["ticket"] if t["status"] == "done"}
        finished = [
            t["id"]
            for t in after["ticket"]
            if t["status"] == "done" and t["id"] not in done and not t["archived"] and not t.get("deleted_at")
        ]
        if not finished:
            return
        if self._summary_queue is None:
            self._summary_queue = []
        self._summary_queue.extend(i for i in finished[:5] if i not in self._summary_queue)
        timer = getattr(self, "_summary_timer", None)
        if timer is None:
            # Owned by the window, so it never fires after the window is gone.
            timer = self._summary_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self.next_summary)
        timer.start(SUMMARY_DELAY_MS)

    def next_summary(self):
        if self._summary_running or not self._summary_queue or self.assistant_job or not self.data:
            return
        ticket_id = self._summary_queue.pop(0)
        note_id = D.note_id("ticket", ticket_id)
        brain = self.brain()
        ticket = brain.tickets.get(ticket_id)
        reopened = not ticket or ticket["status"] != "done" or ticket["deleted_at"]
        if (
            reopened
            or note_id not in brain.headers
            or (brain.stored.get(note_id) or {}).get("summary", "").strip()
        ):
            QTimer.singleShot(0, self.next_summary)
            return
        try:
            client = self.ai_client()
        except ValueError:
            self._summary_queue = []
            return
        messages = A.ticket_summary_messages(brain.text(note_id))
        account = self.store.account["id"]
        title = brain.headers[note_id]["title"]

        def work():
            try:
                status = client.status()
                # Only a model that is already loaded: finishing a ticket never starts one.
                if not status.get("running") or not status.get("loaded", True):
                    return {"skip": True}
                client.model = client.model or status["model"]
                return {"text": A.clean_summary(client.chat(messages)["content"])}
            except (llm.LocalModelError, llm.Aborted) as exc:
                return {"error": str(exc)}

        self._summary_running = True
        self.run_async(
            work, lambda result: self.summary_drafted_for(note_id, title, account, result), guard=False
        )

    def summary_drafted_for(self, note_id, title, account, result):
        self._summary_running = False
        if not self.store.account or self.store.account["id"] != account:
            return
        if result.get("skip") or result.get("error"):
            self._summary_queue = []
            return
        text = KN.scrub(result.get("text") or "").strip()
        if text:
            summary = "Summary for " + title
            proposal = {
                "method": "note.save",
                "payload": {"id": note_id, "summary": text[:4000], "source": A.AUTHOR},
                "kind": "note",
                "record_id": note_id,
                "summary": summary,
            }
            try:
                self.store.command(
                    "review.add", {"source": A.AUTHOR, "summary": summary, "proposals": [proposal]}
                )
            except ValueError:
                return
            self.update_review_count()
            self.toast.setText(summary + " waits in Review")
        QTimer.singleShot(0, self.next_summary)

    # Inbox ----------------------------------------------------------------------------------------

    def show_inbox(self):
        brain = self.brain()
        notes = [h for h in brain.notes() if h["inbox"]]
        content, body = column(spacing=8)
        body.addWidget(label("INBOX", "section"))
        hint = label(
            "Notes waiting to be filed. A suggestion files the note there; Filed takes it out of the Inbox.",
            "muted",
        )
        hint.setWordWrap(True)
        body.addWidget(hint)
        if not notes:
            body.addWidget(label("The Inbox is empty.", "muted"))
        for h in notes:
            card = self.note_card(
                h, snippet=KN.first_line(brain.stored.get(h["id"], {}).get("body", ""), 200)
            )
            card.layout().addWidget(self.filing_row(h["id"]))
            body.addWidget(card)
        body.addStretch()
        self.work_layout.addWidget(scroll(content, fit_width=True), 1)

    def filing_row(self, note_id):
        """Suggestion buttons for an Inbox note, then Filed."""
        brain = self.brain()
        buttons = []
        for s in brain.filing_suggestions(note_id):
            b = button(
                s["label"],
                lambda _=False, s=s: self.file_by_suggestion(note_id, s),
                "folder" if s["field"] == "folder" else "tag" if s["field"] == "tags" else "layer-group",
            )
            b.setToolTip("Because " + s["why"])
            buttons.append(b)
        buttons.append(None)
        buttons.append(button("Filed", lambda: self.mark_filed(note_id), "check", True))
        return row(*buttons)

    def file_by_suggestion(self, note_id, suggestion):
        stored = self.brain().stored.get(note_id) or {}
        value = suggestion["value"]
        if suggestion["field"] == "tags":
            value = KN.clean_tags(list(stored.get("tags") or []) + [value])
        self.set_note_field(note_id, suggestion["field"], value, suggestion["label"])

    def mark_filed(self, note_id):
        self.set_note_field(note_id, "inbox", 0, "Filed")

    def quick_note(self):
        """A note straight into the Inbox, to be filed later; it needs no title first."""
        title = "Quick note " + datetime.now().strftime("%Y-%m-%d %H:%M")
        return self.new_note("note", title, fields={"inbox": 1})

    # Version history --------------------------------------------------------------------------

    def note_history(self, note_id):
        versions = self.store.note_versions(note_id)
        h = self.brain().headers.get(note_id, {})
        if not versions:
            self.toast.setText("No earlier versions of this note yet")
            return
        d = FormDialog(self, "History · " + h.get("title", "Note"))
        d.resize(720, 460)
        listing = QListWidget()
        listing.setAccessibleName("Earlier versions")
        names = {
            "edit": "Your typing",
            "sync": "From another device",
            "import": "Before an import",
            "move": "Moved",
            "restore": "Before a restore",
        }
        for v in versions:
            when = datetime.fromtimestamp(v["saved_at"] / 1000).strftime("%Y-%m-%d %H:%M")
            item = QListWidgetItem(when + "  ·  " + names.get(v["source"], v["source"] or "Earlier"))
            item.setData(Qt.UserRole, v["id"])
            listing.addItem(item)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setAccessibleName("Version text")
        listing.currentRowChanged.connect(
            lambda i: preview.setPlainText(versions[i]["body"] if 0 <= i < len(versions) else "")
        )
        d.layout.addWidget(row(listing, preview))
        listing.setMaximumWidth(260)
        listing.setCurrentRow(0)
        d.layout.addWidget(label("A version is the text as it was before that change.", "muted"))
        d.finish_form()
        d.buttons.button(QDialogButtonBox.Save).setText("Restore this version")
        d.resize(720, 460)
        if d.exec() != QDialog.Accepted or listing.currentRow() < 0:
            return
        self.restore_note_version(note_id, versions[listing.currentRow()])

    def restore_note_version(self, note_id, version):
        stored = self.store.read("note", note_id) or {}
        before = stored.get("body", "")
        if not self.execute("note.save", {"id": note_id, "body": version["body"], "source": "restore"}):
            return
        self.undo_action = lambda: self.execute(
            "note.save", {"id": note_id, "body": before, "source": "restore"}
        )
        self.toast.setText("Version restored · Ctrl+Z puts the text back")

    # Templates ------------------------------------------------------------------------------------

    def template_menu(self, menu):
        """Fill a menu with the owner's templates (notes in the Templates folder)."""
        menu.clear()
        templates = self.brain().templates()
        for h in templates:
            menu.addAction(
                icon("clipboard"),
                h["title"],
                lambda n=h["id"]: QTimer.singleShot(0, lambda: self.new_from_note_template(n)),
            )
        if templates:
            menu.addSeparator()
        menu.addAction(icon("plus"), "New template…", lambda: QTimer.singleShot(0, self.new_note_template))

    def new_note_template(self):
        return self.new_note(
            "note",
            text="## {{title}}\n\n{{weekday}}, {{date}}\n\n",
            fields={"folder": KN.TEMPLATE_FOLDER},
        )

    def new_from_note_template(self, template_id):
        brain = self.brain()
        h = brain.headers.get(template_id)
        stored = brain.stored.get(template_id)
        if not h or not stored:
            return None
        title = ask_text(self, "New note from " + h["title"], "Title", KN.fill_template(h["title"]))
        if not title:
            return None
        return self.new_note(
            h["type"],
            title,
            KN.fill_template(stored["body"], title),
            fields={"tags": list(stored.get("tags") or [])},
        )

    def note_template_text(self, kind, fallback):
        """The owner's Meeting or Person template when there is one, else DayFrame's."""
        brain = self.brain()
        h = brain.template_for(kind)
        if h and brain.stored.get(h["id"]):
            return KN.fill_template(brain.stored[h["id"]]["body"])
        return fallback

    # Pictures in notes ----------------------------------------------------------------------------

    def paste_note_image(self, note_id, image):
        """Keep a pasted picture as a file of the note; returns the Markdown that shows it."""
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        image.save(buffer, "PNG")
        name = "picture-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".png"
        created = self.knowledge_write(
            "file.add",
            {
                "owner_kind": "note",
                "owner_id": note_id,
                "name": name,
                "content": bytes(data),
                "role": "other",
            },
        )
        if not created:
            return None
        return "![%s](file:%s)" % (name, created["id"])

    def note_files_menu(self, note_id):
        menu = QMenu(self)
        menu.addAction(icon("paperclip"), "Add files…", lambda: self.pick_files("note", note_id, False))
        return menu
