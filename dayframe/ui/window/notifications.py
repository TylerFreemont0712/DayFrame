"""Notifications: event and deadline reminders, the bell in the masthead and desktop toasts.

Reminders come from core/reminders.py and are recorded once each in this device's notice
history (Store.add_notice), which never syncs. Desktop toasts use the system tray icon when
the desktop has one; the bell always works.
"""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ...core import reminders as R
from ..theme import CURRENT, app_icon, icon
from ..widgets import button

CHECK_EVERY_MS = 30_000
MENU_ITEMS = 15
GLYPHS = {"reminder": "bell", "system": "info-circle", "work": "business-time", "assistant": "robot"}


def local_time(milliseconds, zone):
    """Wall-clock time in the workspace time zone, without the zone attached."""
    return datetime.fromtimestamp(milliseconds / 1000, ZoneInfo(zone)).replace(tzinfo=None)


class NotificationsMixin:
    tray = None
    reminder_timer = None

    # Start and stop ----------------------------------------------------------------------------

    def start_notifications(self):
        """Called after sign-in: show missed reminders once, then check every 30 seconds."""
        if self.reminder_timer is None:
            self.reminder_timer = QTimer(self)
            self.reminder_timer.timeout.connect(self.check_reminders)
        self.reminder_timer.start(CHECK_EVERY_MS)
        self.update_tray()
        QTimer.singleShot(1500, self.check_reminders)

    def stop_notifications(self):
        if self.reminder_timer is not None:
            self.reminder_timer.stop()
        if self.tray is not None:
            self.tray.hide()

    def update_tray(self):
        """Show the tray icon while desktop notifications are on and the desktop has a tray."""
        wanted = bool(self.data and self.data["settings"]["notifyDesktop"])
        if wanted and self.tray is None and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(app_icon(), self)
            self.tray.setToolTip("DayFrame")
            self.tray.messageClicked.connect(self.show_from_tray)
            self.tray.activated.connect(
                lambda reason: self.show_from_tray() if reason == QSystemTrayIcon.Trigger else None
            )
        if self.tray is not None:
            self.tray.setVisible(wanted)

    def show_from_tray(self):
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    # Checking ----------------------------------------------------------------------------------

    def check_reminders(self, now_ms=None):
        """Record and announce reminders that came due since the last check; returns the new ones."""
        if not self.data:
            return []
        settings = self.data["settings"]
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        last = settings.get("remindersCheckedAt")
        zone = settings["timezone"]
        now = local_time(now_ms, zone)
        found = []
        if settings["notifyReminders"] and last is not None:
            found = R.due(self.data, local_time(last, zone), now, settings["allDayReminderAt"])
        new = [
            r for r in found if self.store.add_notice(r["id"], "reminder", r["title"], r["body"], r["target"])
        ]
        self.complete_ended_events(now_ms)
        self.book_imported_meetings(now_ms)
        self.auto_import_meetings()
        # The check time is a device preference: it never syncs and writes no outbox row.
        self.store.settings({"remindersCheckedAt": now_ms})
        settings["remindersCheckedAt"] = now_ms
        if new:
            self.update_bell()
            if not R.quiet(now, settings["quietStart"], settings["quietEnd"]):
                self.notify_desktop(new)
        return new

    def notify_desktop(self, notices):
        """Show a desktop toast; False when desktop notifications are off or unavailable."""
        if not self.data or not self.data["settings"]["notifyDesktop"]:
            return False
        self.update_tray()
        if self.tray is None or not self.tray.isVisible():
            return False
        if len(notices) == 1:
            title, body = notices[0]["title"], notices[0]["body"]
        else:
            title = "%d reminders" % len(notices)
            body = "\n".join(n["title"] for n in notices[:4]) + ("\n…" if len(notices) > 4 else "")
        self.tray.showMessage(title, body, app_icon(), 10_000)
        return True

    def announce(self, notice_id, source, title, body, target):
        """Record a notice once, under the bell and as a desktop toast outside quiet hours;
        False when it was already recorded."""
        if not self.store.add_notice(notice_id, source, title, body, target):
            return False
        self.update_bell()
        settings = self.data["settings"]
        now = local_time(int(time.time() * 1000), settings["timezone"])
        if not R.quiet(now, settings["quietStart"], settings["quietEnd"]):
            self.notify_desktop([{"title": title, "body": body}])
        return True

    def send_test_notification(self):
        now = int(time.time() * 1000)
        notice = {"title": "Test notification", "body": "Notifications from DayFrame appear like this."}
        self.store.add_notice("test:%d" % now, "system", notice["title"], notice["body"])
        self.update_bell()
        if self.notify_desktop([notice]):
            self.toast.setText("Sent a test notification")
        else:
            self.toast.setText(
                "Desktop notifications are off or not available here; the test is under the bell."
            )

    # The bell ----------------------------------------------------------------------------------

    def build_bell(self, layout):
        self.bell = button("", None, "bell")
        self.bell.setAccessibleName("Notifications")
        self.bell.setMinimumWidth(38)
        self.bell_menu = QMenu(self)
        self.bell_menu.setObjectName("notificationsMenu")
        self.bell_menu.aboutToShow.connect(self.fill_bell_menu)
        self.bell.setMenu(self.bell_menu)
        layout.addWidget(self.bell)
        self.update_bell()

    def update_bell(self):
        if not hasattr(self, "bell") or not self.data:
            return
        unread = sum(not n["read"] for n in self.store.notices(100))
        self.bell.setText(str(unread) if unread else "")
        self.bell.setIcon(icon("bell", CURRENT["accent"] if unread else None))
        self.bell.setToolTip("%d unread notifications" % unread if unread else "Notifications")

    def fill_bell_menu(self):
        menu = self.bell_menu
        menu.clear()
        notices = self.store.notices(MENU_ITEMS)
        if not notices:
            menu.addAction("No notifications yet").setEnabled(False)
        for notice in notices:
            text = notice["title"] + ("  ·  " + notice["body"] if notice["body"] else "")
            if len(text) > 80:
                text = text[:79] + "…"
            action = menu.addAction(
                icon(GLYPHS.get(notice["source"], "bell"), None if notice["read"] else CURRENT["accent"]),
                text,
                # The menu is still open while its action runs; open the target afterwards.
                lambda n=notice: QTimer.singleShot(0, lambda: self.open_notice(n)),
            )
            shown = local_time(notice["created_at"], self.data["settings"]["timezone"])
            action.setToolTip(shown.strftime("%Y-%m-%d %H:%M"))
        menu.addSeparator()
        read = menu.addAction(icon("check"), "Mark all as read", self.read_all_notices)
        read.setEnabled(any(not n["read"] for n in notices))
        menu.addAction(icon("cog"), "Notification settings", self.open_notification_settings)

    def read_all_notices(self):
        self.store.mark_notices_read()
        self.update_bell()

    def open_notification_settings(self):
        self.settings_section = "integrations"
        self.navigate("Settings")

    def open_notice(self, notice):
        self.store.mark_notices_read([notice["id"]])
        self.update_bell()
        kind, _, record_id = (notice.get("target") or "").partition(":")
        if kind == "event":
            record = self.store.read("event", record_id)
            if record and not record["archived"] and self.leave_editor():
                self.quick_add("event", record)
        elif kind == "ticket" and self.find_ticket(record_id):
            self.open_ticket_details(record_id)
        elif kind == "work":
            self.open_work_notice(record_id)
        elif kind == "assistant":
            self.open_chat(record_id)
            self.navigate("Assistant")
