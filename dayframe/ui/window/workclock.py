"""Work hours in the window (D-092, D-093).

The bottom bar gets a clock button (clock in/out, working late, work hours) and, during
the end-of-day warning, a Working late button. The one-second tick stops the timer and
closes the work day at their cut-off, warns before the end of the day and nudges once
when the owner is on the clock with no timer running. The rules live in core/workhours.py;
every change goes through Store commands.
"""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from PySide6.QtCore import QTime, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSpinBox,
    QTimeEdit,
)

from ...core import domain as D
from ...core import workhours as WH
from ..theme import CURRENT, icon
from ..widgets import FormDialog, button, error, fit_text_width, label

ANNOUNCED_STOPS = 50


def clock_text(ms, zone):
    return datetime.fromtimestamp(ms / 1000, ZoneInfo(zone)).strftime("%H:%M")


class WorkClockMixin:
    work_warned = None
    idle_since = None
    idle_nudged = False
    auto_stop_tried = 0

    # Bottom bar ------------------------------------------------------------------------------

    def build_clock_controls(self, layout):
        self.clock_button = button("Clock in", None, "business-time")
        self.clock_button.setAccessibleName("Work clock")
        self.clock_menu = QMenu(self)
        self.clock_menu.setObjectName("clockMenu")
        self.clock_menu.aboutToShow.connect(self.fill_clock_menu)
        self.clock_button.setMenu(self.clock_menu)
        fit_text_width(self.clock_button, "On · 10h 59m", 34, fixed=False)
        self.late_button = button("Working late", self.work_late, "moon", True)
        self.late_button.setToolTip("Keep the timer running past the end of your work hours")
        self.late_button.setVisible(False)
        layout.addWidget(self.clock_button)
        layout.addWidget(self.late_button)

    def work_state(self, now=None):
        """Schedule, today's work day and the zone, for the controls and the Time page."""
        now = int(time.time() * 1000) if now is None else now
        zone = self.data["settings"]["timezone"]
        schedule = WH.schedule_of(self.data)
        today = WH.local_day(now, zone)
        return schedule, WH.workday_of(self.data, today), zone, today

    def fill_clock_menu(self):
        menu = self.clock_menu
        menu.clear()
        schedule, record, zone, today = self.work_state()
        plan = WH.day_plan(schedule, today)
        menu.addAction("Today: " + WH.hours_text(plan)).setEnabled(False)
        if WH.on_clock(record):
            menu.addAction("Clocked in at " + clock_text(WH.open_span(record), zone)).setEnabled(False)
            menu.addAction(icon("sign-out-alt"), "Clock out", lambda: self.clock_action("out"))
        else:
            menu.addAction(icon("sign-in-alt"), "Clock in", lambda: self.clock_action("in"))
        if record and record["late"]:
            menu.addAction(
                icon("sun"), "Stop at the end of my hours again", lambda: self.clock_action("on_time")
            )
        elif plan:
            hard = (schedule or {}).get("hard_stop", WH.HARD_STOP)
            menu.addAction(icon("moon"), "Working late (until %s)" % hard, self.work_late)
        menu.addSeparator()
        menu.addAction(icon("clock"), "Work hours…", self.edit_work_hours)
        menu.addAction(icon("table"), "This week's sheet", lambda: self.open_time_view("Week"))

    def clock_action(self, action):
        if self.execute("workday.clock", {"action": action}):
            self.toast.setText(
                {
                    "in": "Clocked in",
                    "out": "Clocked out; the timer stopped",
                    "on_time": "The timer stops at the end of your hours again",
                }.get(action, "Saved")
            )
            self.idle_since = None

    def work_late(self):
        schedule, record, zone, today = self.work_state()
        if self.execute("workday.clock", {"action": "late"}):
            hard = (schedule or {}).get("hard_stop", WH.HARD_STOP)
            self.toast.setText("Working late: the timer keeps going until " + hard)
            self.late_button.setVisible(False)

    # The one-second check ----------------------------------------------------------------------

    def work_tick(self, now=None):
        if not self.data or not hasattr(self, "clock_button"):
            return
        now = int(time.time() * 1000) if now is None else now
        schedule, record, zone, today = self.work_state(now)
        enabled = bool(schedule and schedule["enabled"])
        self.clock_button.setVisible(enabled)
        if not enabled:
            self.late_button.setVisible(False)
            return
        cut, reason = WH.next_cutoff(self.data)
        if cut is not None and now >= cut and now - self.auto_stop_tried >= 60_000:
            self.auto_stop_tried = now
            self.run_auto_stop(now)
            return
        warn = WH.warning_at(schedule, cut, reason)
        warning = warn is not None and warn <= now < cut
        self.late_button.setVisible(warning and reason == "end")
        if warning and self.work_warned != cut:
            self.work_warned = cut
            self.warn_end_of_day(cut, reason, schedule)
        worked = WH.worked_ms(schedule, record, zone, now)
        if WH.on_clock(record):
            self.clock_button.setText("On · " + D.short_time(worked))
            self.clock_button.setToolTip(
                "On the clock since %s. Worked %s today."
                % (clock_text(WH.open_span(record), zone), D.short_time(worked))
            )
        else:
            self.clock_button.setText("Off · " + D.short_time(worked) if worked else "Clock in")
            self.clock_button.setToolTip("Off the clock. Starting a timer clocks you in.")
        self.check_idle(schedule, record, zone, now)

    def run_auto_stop(self, now):
        try:
            result = self.store.command("work.auto_stop", {"now": now})
        except Exception as exc:
            self.toast.setText("The timer could not stop by itself: " + str(exc))
            return None
        if result["timer"] or result["days"]:
            self.data = self.store.snapshot()
            # Rebuild after this tick finishes, never inside it.
            QTimer.singleShot(0, self.refresh)
            self.announce_auto_stop(result)
        return result

    def announce_auto_stop(self, result):
        zone = self.data["settings"]["timezone"]
        stop = result["timer"]
        if stop:
            title = "Timer stopped at " + clock_text(stop["at"], zone)
            body = "It stopped at %s and the time until then is saved." % WH.STOP_REASONS[stop["reason"]]
            notice_id = "auto-stop:" + stop["entry_id"]
        else:
            day = result["days"][0]
            title = "Clocked out at " + clock_text(day["at"], zone)
            body = "Your work day ended at %s." % WH.STOP_REASONS[day["reason"]]
            notice_id = "auto-out:" + day["date"]
        if result["days"] and stop:
            body += " You were clocked out too."
        self.notify_work(notice_id, title, body, "work:time")
        self.toast.setText(title)

    def warn_end_of_day(self, cut, reason, schedule):
        zone = self.data["settings"]["timezone"]
        minutes = max(1, round((cut - int(time.time() * 1000)) / 60_000))
        if reason == "end":
            body = "Choose Working late in the bottom bar to keep going until %s." % schedule.get(
                "hard_stop", WH.HARD_STOP
            )
            target = "work:late"
        else:
            body = "This is your hard stop; the timer and the work day end then."
            target = "work:time"
        self.notify_work(
            "work-warn:%d" % cut,
            "Work day ends at %s (in %d min)" % (clock_text(cut, zone), minutes),
            body,
            target,
        )

    def check_idle(self, schedule, record, zone, now):
        timer = WH.find(self.data, "timer", "active")
        running = bool(timer and timer["start_at"])
        idle = (
            WH.on_clock(record)
            and not running
            and WH.within_hours(schedule, now, zone)
            and not WH.in_break(schedule, now, zone)
        )
        if not idle:
            self.idle_since, self.idle_nudged = None, False
            self.clock_button.setIcon(icon("business-time"))
            return
        if self.idle_since is None:
            self.idle_since = now
        if now - self.idle_since >= WH.NUDGE_MS:
            self.clock_button.setIcon(icon("business-time", CURRENT["warning"]))
            self.clock_button.setToolTip(
                "On the clock with no timer running. Start General work or a ticket."
            )
            if not self.idle_nudged:
                self.idle_nudged = True
                self.notify_work(
                    "work-idle:%d" % self.idle_since,
                    "No timer running",
                    "You are on the clock. Start General work or a ticket's timer so the time is recorded.",
                    "work:time",
                )

    def notify_work(self, notice_id, title, body, target):
        if self.store.add_notice(notice_id, "work", title, body, target):
            self.update_bell()
            from ...core import reminders as R
            from .notifications import local_time

            settings = self.data["settings"]
            now = local_time(int(time.time() * 1000), settings["timezone"])
            if not R.quiet(now, settings["quietStart"], settings["quietEnd"]):
                self.notify_desktop([{"title": title, "body": body}])

    def open_work_notice(self, what):
        if what == "late":
            schedule, record, zone, today = self.work_state()
            if not (record and record["late"]):
                hard = (schedule or {}).get("hard_stop", WH.HARD_STOP)
                choice = QMessageBox.question(self, "Working late", "Keep the timer running until %s?" % hard)
                if choice == QMessageBox.Yes:
                    self.work_late()
                    return
        self.open_time_view("Week" if what == "time" else "Sessions")

    # Work hours dialog -------------------------------------------------------------------------

    def edit_work_hours(self):
        schedule = WH.schedule_of(self.data) or {}
        defaults = D.DEFINITIONS["schedule"]["defaults"]
        days = schedule.get("days") or defaults["days"]
        dialog = FormDialog(self, "Work hours")
        dialog.resize(620, 470)
        enabled = QCheckBox("Use work hours (clock in and out, end-of-day stop, weekly sheet hours)")
        enabled.setChecked(bool(schedule.get("enabled")))
        dialog.layout.addWidget(enabled)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        for column_, title in enumerate(("Day", "Start", "End", "Breaks")):
            grid.addWidget(label(title, "muted"), 0, column_)
        rows = []
        for index, name in enumerate(WH.WEEKDAYS):
            plan = days[index]
            works = QCheckBox(name)
            works.setChecked(plan is not None)
            plan = plan or WH.DEFAULT_DAY
            start = QTimeEdit(QTime.fromString(plan["start"], "HH:mm"))
            end = QTimeEdit(QTime.fromString(plan["end"], "HH:mm"))
            for edit in (start, end):
                edit.setDisplayFormat("HH:mm")
                fit_text_width(edit, "88:88", 36)
            breaks = QLineEdit(WH.breaks_text(plan.get("breaks", [])))
            breaks.setPlaceholderText("12:00-13:00, 15:00-15:15")
            breaks.setAccessibleName(name + " breaks")
            for widget in (start, end, breaks):
                widget.setEnabled(works.isChecked())
                works.toggled.connect(widget.setEnabled)
            for column_, widget in enumerate((works, start, end, breaks)):
                grid.addWidget(widget, index + 1, column_)
            rows.append((works, start, end, breaks))
        grid.setColumnStretch(3, 1)
        dialog.layout.addLayout(grid)
        hard = QTimeEdit(QTime.fromString(schedule.get("hard_stop", defaults["hard_stop"]), "HH:mm"))
        hard.setDisplayFormat("HH:mm")
        fit_text_width(hard, "88:88", 36)
        warn = QSpinBox()
        warn.setRange(0, 120)
        warn.setSuffix(" min")
        warn.setValue(int(schedule.get("warn_minutes", defaults["warn_minutes"])))
        auto = QCheckBox("Stop the timer and clock out at the end of the day")
        auto.setChecked(bool(schedule.get("auto_stop", defaults["auto_stop"])))
        grid2 = QGridLayout()
        grid2.addWidget(label("Hard stop"), 0, 0)
        grid2.addWidget(hard, 0, 1)
        grid2.addWidget(label("Warn before the end"), 1, 0)
        grid2.addWidget(warn, 1, 1)
        grid2.setColumnStretch(2, 1)
        dialog.layout.addWidget(auto)
        dialog.layout.addLayout(grid2)
        note = label(
            "Starting a timer clocks you in. Before the end of your hours DayFrame warns you; "
            "without Working late the timer stops at the end time and you are clocked out. "
            "Working late keeps it going until the hard stop, which always stops it. A timer "
            "started after the hard stop stops four hours later. A timer left running while "
            "DayFrame is closed still ends at its cut-off.",
            "muted",
        )
        note.setWordWrap(True)
        dialog.layout.addWidget(note)
        dialog.finish_form()
        while dialog.exec() == QDialog.Accepted:
            try:
                plans = []
                for works, start, end, breaks in rows:
                    if not works.isChecked():
                        plans.append(None)
                        continue
                    plans.append(
                        {
                            "start": start.time().toString("HH:mm"),
                            "end": end.time().toString("HH:mm"),
                            "breaks": WH.parse_breaks(breaks.text()),
                        }
                    )
                payload = {
                    "enabled": 1 if enabled.isChecked() else 0,
                    "days": plans,
                    "hard_stop": hard.time().toString("HH:mm"),
                    "warn_minutes": warn.value(),
                    "auto_stop": 1 if auto.isChecked() else 0,
                }
                self.store.command("schedule.save", payload)
            except ValueError as exc:
                error(self, exc)
                continue
            self.data = self.store.snapshot()
            self.refresh_page()
            self.tick()
            self.toast.setText("Work hours saved")
            return True
        return False
