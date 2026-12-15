"""Meetings from classic Outlook (D-119): reading them in the background now and then, and
putting the ones that ended on the timesheet when the rules decide their codes."""

from __future__ import annotations

import time

from PySide6.QtCore import QTimer

from ...integrations import outlook as OL
from .trash import plural

# Outlook is read at most this often while DayFrame is open; Import from Outlook reads at once.
READ_EVERY_S = 15 * 60
ASK_TEXT = (
    "Book this week's meetings that ended and are not on the timesheet yet. For each one whose "
    "PJCD or 業務CD the rules leave open, propose codes from earlier meetings and the title, and "
    "tell me why."
)


def read_outlook(zone):
    """Runs off the GUI thread: the meetings around today, or {"error"}."""
    try:
        first, last = OL.window(zone)
        return {"meetings": OL.read(zone), "first": first, "last": last}
    except Exception as exc:  # noqa: BLE001 - reported in the toast and in Settings
        return {"error": str(exc)}


def import_text(done):
    """ "Outlook meetings: 2 added, 1 changed" for the toast, or "" when nothing changed."""
    parts = [
        "%d %s" % (len(done[key]), words)
        for key, words in (
            ("created", "added"),
            ("linked", "matched to events you entered"),
            ("updated", "changed"),
            ("restored", "back"),
            ("removed", "cancelled or moved away (in the Trash)"),
        )
        if done[key]
    ]
    if done["skipped"]:
        reasons = "; ".join(dict.fromkeys(s["reason"] for s in done["skipped"]))
        parts.append("%d skipped: %s" % (len(done["skipped"]), reasons))
    return ("Outlook meetings: " + ", ".join(parts)) if parts else ""


class MeetingsMixin:
    outlook_reading = False
    outlook_read_at = 0.0
    outlook_state = ""

    def outlook_on(self):
        return bool(self.data and self.data["settings"].get("outlookImport") and OL.available())

    def auto_import_meetings(self):
        """The reminder check calls this: read Outlook when the last read is old enough."""
        if self.outlook_on() and time.monotonic() - self.outlook_read_at >= READ_EVERY_S:
            self.import_meetings(quiet=True)

    def import_meetings(self, quiet=False):
        """Read Outlook in the background and bring its meetings into the calendar."""
        if not self.data:
            return
        if not OL.available():
            self.toast.setText("Reading Outlook needs Windows with classic Outlook")
            return
        if self.outlook_reading:
            if not quiet:
                self.toast.setText("Still reading Outlook…")
            return
        self.outlook_reading, self.outlook_read_at = True, time.monotonic()
        zone, account = self.data["settings"]["timezone"], self.store.account["id"]
        if not quiet:
            self.toast.setText("Reading meetings from Outlook…")
        # A loose job: Outlook can take a while to start, and the window may close meanwhile.
        self.run_async(
            lambda: read_outlook(zone), lambda r: self.meetings_read(r, account, quiet), guard=False
        )

    def meetings_read(self, result, account, quiet):
        self.outlook_reading = False
        if not self.data or not self.store.account or self.store.account["id"] != account:
            return
        stamp = time.strftime("%H:%M")
        if result.get("error"):
            self.outlook_state = "Last try %s: %s" % (stamp, result["error"])
            if not quiet:
                self.toast.setText(result["error"])
            return
        payload = {key: result[key] for key in ("meetings", "first", "last")}
        try:
            done = self.store.command("event.import", payload)
        except Exception as exc:  # noqa: BLE001 - a failed import must not stop the window
            self.outlook_state = "Last try %s: %s" % (stamp, exc)
            self.toast.setText("Meetings from Outlook could not be imported: " + str(exc))
            return
        self.outlook_state = "Last read %s: %s around today" % (
            stamp,
            plural(len(result["meetings"]), "meeting"),
        )
        text = import_text(done)
        booked = self.book_imported_meetings()
        if text and booked:
            self.toast.setText(text + " · " + self.toast.text())
        elif text:
            self.toast.setText(text)
        elif not booked and not quiet:
            self.toast.setText("Outlook: the calendar is up to date")
        if text:
            self.data = self.store.snapshot()
            QTimer.singleShot(0, self.refresh)

    def ask_about_meetings(self):
        """Open the Assistant with a request to code the meetings the rules left open; the owner
        sends it, and the assistant proposes the bookings as cards."""
        self.navigate("Assistant")
        self.start_assistant_message(ASK_TEXT)

    def book_imported_meetings(self, now_ms=None):
        """Put imported meetings that ended this week on the timesheet when the rules decide
        their codes, with Undo; the reminder check calls this every half minute."""
        settings = self.data["settings"] if self.data else {}
        if not settings.get("outlookImport") or not settings.get("outlookAutoBook"):
            return []
        try:
            result = self.store.command("event.book_imported", {"now": now_ms})
        except Exception as exc:  # noqa: BLE001 - reported, and tried again at the next check
            self.toast.setText("Meetings could not be booked: " + str(exc))
            return []
        done = result["done"]
        if done:
            self.data = self.store.snapshot()
            self.undo_action = lambda: self.execute("event.unbook_imported", {"done": done})
            self.toast.setText("Meetings that ended: " + self.booked_text(done, []))
            # Rebuild after the timer's tick finishes, never inside it.
            QTimer.singleShot(0, self.refresh)
        return done
