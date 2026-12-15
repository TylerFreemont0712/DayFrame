"""Work hours: the weekly schedule, clocking in and out, and when the timer stops for the day.

The schedule keeps local wall-clock times ("09:00") per weekday, Sunday first like every
week in DayFrame. Instants are milliseconds since the epoch, converted with the workspace
time zone, so a day keeps its hours across daylight-saving changes. Nothing here touches
Qt or SQLite; Store and the window call these rules (D-092, D-093).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
WEEKDAYS_JA = ("日", "月", "火", "水", "木", "金", "土")
DEFAULT_DAY = {"start": "09:00", "end": "18:00", "breaks": [["12:00", "13:00"]]}
DEFAULT_DAYS = [None] + [DEFAULT_DAY] * 5 + [None]
HARD_STOP = "22:00"
WARN_MINUTES = 10
MAX_BREAKS = 4
# A timer started after the hard stop is deliberate late work; it still stops after this long
# so a forgotten one never runs through the night.
LATE_SESSION_MS = 4 * 3600 * 1000
# On the clock with no timer this long gives one nudge per idle stretch.
NUDGE_MS = 15 * 60 * 1000
SCHEDULE_ID = "work"
# Why a timer stopped by itself.
STOP_REASONS = {
    "end": "the end of your work hours",
    "hard": "your hard stop",
    "late": "four hours after a start past your hard stop",
}


def clock(value):
    """True for a 24-hour time written HH:MM."""
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        return False
    digits = value[:2] + value[3:]
    return digits.isascii() and digits.isdigit() and int(value[:2]) < 24 and int(value[3:]) < 60


def minutes(value):
    return int(value[:2]) * 60 + int(value[3:])


def check_days(days):
    """Raise ValueError unless days is a Sunday-first list of seven day plans (or None)."""
    if not isinstance(days, list) or len(days) != 7:
        raise ValueError("Work hours need a plan for each of the seven weekdays.")
    for name, plan in zip(WEEKDAYS, days):
        if plan is None:
            continue
        if not isinstance(plan, dict) or set(plan) - {"start", "end", "breaks"}:
            raise ValueError("Invalid work hours for " + name + ".")
        start, end = plan.get("start"), plan.get("end")
        if not clock(start) or not clock(end):
            raise ValueError("Use times such as 09:00 for " + name + ".")
        if minutes(end) <= minutes(start):
            raise ValueError(name + "'s work hours must end after they start.")
        breaks = plan.get("breaks", [])
        if not isinstance(breaks, list) or len(breaks) > MAX_BREAKS:
            raise ValueError("Up to %d breaks a day." % MAX_BREAKS)
        previous = minutes(start)
        for item in breaks:
            if (
                not isinstance(item, list)
                or len(item) != 2
                or not all(clock(x) for x in item)
                or minutes(item[1]) <= minutes(item[0])
            ):
                raise ValueError("Each break on " + name + " needs a start and a later end.")
            if minutes(item[0]) < previous or minutes(item[1]) > minutes(end):
                raise ValueError(name + "'s breaks must be in order and inside the work hours.")
            previous = minutes(item[1])
    return days


def check_schedule(record):
    """Cross-field rule: the hard stop comes at or after every day's end time."""
    days = record.get("days")
    hard = record.get("hard_stop")
    if days is not None and hard is not None:
        if not clock(hard):
            raise ValueError("The hard stop must be a time such as 22:00.")
        late = [n for n, p in zip(WEEKDAYS, days) if p and minutes(p["end"]) > minutes(hard)]
        if late:
            raise ValueError("The hard stop must be at or after the end of work on " + late[0] + ".")
    warn = record.get("warn_minutes")
    if warn is not None and not 0 <= warn <= 120:
        raise ValueError("Warn between 0 and 120 minutes before the end of the day.")


# Days and instants -----------------------------------------------------------------------------


def weekday_index(day):
    """0 for Sunday, as in every Sunday-first week in DayFrame."""
    return (day.weekday() + 1) % 7


def local_day(ms, zone):
    return datetime.fromtimestamp(ms / 1000, ZoneInfo(zone)).date()


def instant(day, hhmm, zone):
    """Milliseconds for a local time on a day."""
    clock_time = time(int(hhmm[:2]), int(hhmm[3:]))
    return int(datetime.combine(day, clock_time, ZoneInfo(zone)).timestamp() * 1000)


def day_plan(schedule, day):
    """The day's hours ({"start", "end", "breaks"}) or None on a day off or without a schedule."""
    if not schedule or not schedule.get("enabled"):
        return None
    days = schedule.get("days") or DEFAULT_DAYS
    return days[weekday_index(day)]


def find(snapshot, kind, record_id):
    return next((r for r in snapshot.get(kind, []) if r["id"] == record_id), None)


def schedule_of(snapshot):
    return find(snapshot, "schedule", SCHEDULE_ID)


def workday_of(snapshot, day):
    return find(snapshot, "workday", day.isoformat() if isinstance(day, date) else day)


# The timer's cut-off ---------------------------------------------------------------------------


def cutoff(schedule, workday, start_ms, zone):
    """When a timer segment that started at start_ms stops by itself: (ms, reason) or (None, "").

    The end of the work day stops it unless the owner chose Working late; the hard stop
    always does; a segment started after the hard stop runs at most LATE_SESSION_MS.
    """
    if not schedule or not schedule.get("enabled") or not schedule.get("auto_stop") or not start_ms:
        return None, ""
    day = local_day(start_ms, zone)
    plan = day_plan(schedule, day)
    late = bool(workday and workday.get("date") == day.isoformat() and workday.get("late"))
    if plan and not late:
        end = instant(day, plan["end"], zone)
        if start_ms < end:
            return end, "end"
    hard = instant(day, schedule.get("hard_stop") or HARD_STOP, zone)
    if start_ms < hard:
        return hard, "hard"
    return start_ms + LATE_SESSION_MS, "late"


def timer_cutoff(snapshot):
    """The running timer's cut-off from a snapshot: (ms, reason, timer) or (None, "", timer)."""
    timer = find(snapshot, "timer", "active")
    if not timer or not timer["start_at"]:
        return None, "", timer
    zone = snapshot["settings"]["timezone"]
    day = local_day(timer["start_at"], zone)
    cut, reason = cutoff(schedule_of(snapshot), workday_of(snapshot, day), timer["start_at"], zone)
    return cut, reason, timer


def next_cutoff(snapshot):
    """The earliest automatic stop ahead, for the timer or an open work day: (ms, reason)."""
    zone = snapshot["settings"]["timezone"]
    schedule = schedule_of(snapshot)
    found = [timer_cutoff(snapshot)[:2]]
    found += [clock_cutoff(schedule, w, zone) for w in snapshot.get("workday", []) if on_clock(w)]
    found = [f for f in found if f[0] is not None]
    return min(found) if found else (None, "")


def warning_at(schedule, cut, reason):
    """When to warn before a cut-off; only the end of the day and the hard stop warn."""
    if cut is None or reason not in ("end", "hard"):
        return None
    return cut - int(schedule.get("warn_minutes", WARN_MINUTES)) * 60_000


def auto_entry_id(timer):
    """The time entry an automatic stop writes. Derived from the timer segment, so two
    devices that stop the same timer write the same record instead of two."""
    return "auto-" + (timer.get("device_id") or "device") + "-" + str(int(timer["start_at"]))


# Clocked time ----------------------------------------------------------------------------------
#
# A work day keeps its clock spans: [[in, out], ...] in order, with out = 0 while clocked in.
# Clocking out at noon and back in at 19:00 leaves a gap that is not counted as work.

MAX_SPANS = 50


def check_spans(spans):
    if not isinstance(spans, list) or len(spans) > MAX_SPANS:
        raise ValueError("Too many clock-in periods in one day.")
    previous = 0
    for index, span in enumerate(spans):
        if (
            not isinstance(span, list)
            or len(span) != 2
            or not all(not isinstance(x, bool) and isinstance(x, (int, float)) for x in span)
        ):
            raise ValueError("Invalid clock-in period.")
        start, end = span
        if start <= 0 or start < previous or (end and end < start):
            raise ValueError("Clock-in periods must be in order, each ending after it starts.")
        if not end and index != len(spans) - 1:
            raise ValueError("Only the last clock-in period can still be open.")
        previous = end or start
    return spans


def _clipped(start, end, ranges):
    return sum(max(0, min(end, b) - max(start, a)) for a, b in ranges)


def break_ranges(plan, day, zone):
    if not plan:
        return []
    return [(instant(day, a, zone), instant(day, b, zone)) for a, b in plan.get("breaks", [])]


def work_spans(plan):
    """The day's working time as [(start minute, end minute)]: its hours with the breaks taken
    out. Breaks are checked to lie inside the hours and not to overlap (check_days)."""
    if not plan:
        return []
    spans, start = [], minutes(plan["start"])
    for a, b in sorted(plan.get("breaks", [])):
        if minutes(a) > start:
            spans.append((start, minutes(a)))
        start = max(start, minutes(b))
    if minutes(plan["end"]) > start:
        spans.append((start, minutes(plan["end"])))
    return spans


def scheduled_ms(plan):
    """Planned work in a day: its hours minus its breaks."""
    if not plan:
        return 0
    total = minutes(plan["end"]) - minutes(plan["start"])
    total -= sum(minutes(b) - minutes(a) for a, b in plan.get("breaks", []))
    return total * 60_000


def worked_ms(schedule, workday, zone, now_ms):
    """Clocked time for a day minus the scheduled breaks inside it; an open span counts to now."""
    if not workday or not workday.get("spans"):
        return 0
    day = date.fromisoformat(workday["date"])
    breaks = break_ranges(day_plan(schedule, day), day, zone)
    total = 0
    for start, end in workday["spans"]:
        end = end or max(start, now_ms)
        total += end - start - _clipped(start, end, breaks)
    return total


def open_span(workday):
    """Start of the open clock-in period, or None when clocked out."""
    spans = (workday or {}).get("spans") or []
    return spans[-1][0] if spans and not spans[-1][1] else None


def on_clock(workday):
    return open_span(workday) is not None


def first_in(workday):
    spans = (workday or {}).get("spans") or []
    return spans[0][0] if spans else 0


def last_out(workday):
    spans = (workday or {}).get("spans") or []
    return spans[-1][1] if spans else 0


def clock_in(workday, at):
    """The spans after clocking in at `at` (unchanged when already clocked in)."""
    spans = [list(s) for s in (workday or {}).get("spans") or []]
    if spans and not spans[-1][1]:
        return spans
    # A device whose clock is behind never writes a period that starts before the last one ended.
    start = max(at, spans[-1][1]) if spans else at
    return spans + [[start, 0]]


def clock_out(workday, at):
    """The spans after clocking out at `at` (unchanged when not clocked in)."""
    spans = [list(s) for s in (workday or {}).get("spans") or []]
    if spans and not spans[-1][1]:
        spans[-1][1] = max(at, spans[-1][0])
    return spans


def clock_cutoff(schedule, workday, zone):
    """When an open clock-in period closes by itself: (ms, reason) or (None, "")."""
    start = open_span(workday)
    if start is None:
        return None, ""
    return cutoff(schedule, workday, start, zone)


def in_break(schedule, now_ms, zone):
    day = local_day(now_ms, zone)
    return any(a <= now_ms < b for a, b in break_ranges(day_plan(schedule, day), day, zone))


def within_hours(schedule, now_ms, zone):
    day = local_day(now_ms, zone)
    plan = day_plan(schedule, day)
    return bool(plan) and instant(day, plan["start"], zone) <= now_ms < instant(day, plan["end"], zone)


def parse_breaks(text):
    """ "12:00-13:00, 15:00–15:15" -> [["12:00", "13:00"], ["15:00", "15:15"]]."""
    result = []
    for part in (text or "").replace("、", ",").replace(";", ",").split(","):
        part = part.strip().replace("–", "-").replace("〜", "-").replace("~", "-")
        if not part:
            continue
        pieces = [x.strip() for x in part.split("-")]
        pieces = [("0" + x if len(x) == 4 and x[1] == ":" else x) for x in pieces]
        if len(pieces) != 2 or not all(clock(x) for x in pieces):
            raise ValueError("Write breaks as times such as 12:00-13:00, separated by commas.")
        result.append(pieces)
    return result


def breaks_text(breaks):
    return ", ".join(a + "-" + b for a, b in breaks or [])


def hours_text(plan):
    if not plan:
        return "Day off"
    text = plan["start"] + "–" + plan["end"]
    if plan.get("breaks"):
        text += " (breaks " + ", ".join(a + "–" + b for a, b in plan["breaks"]) + ")"
    return text


# Splitting time --------------------------------------------------------------------------------


def split_entry(entry, pieces):
    """Lay pieces ({"ticket_id", "minutes", "note"}) end to end over an entry.

    The minutes must add up to the entry's length in whole minutes; the last piece ends
    exactly where the entry ended. Returns [(start_ms, end_ms, piece), ...].
    """
    if not isinstance(pieces, list) or not 1 <= len(pieces) <= 20:
        raise ValueError("Split a session into 1 to 20 parts.")
    total = round((entry["end_at"] - entry["start_at"]) / 60_000)
    asked = []
    for piece in pieces:
        value = piece.get("minutes") if isinstance(piece, dict) else None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("Every part needs at least one minute.")
        asked.append(value)
    if sum(asked) != total:
        raise ValueError("The parts add up to %d minutes; the session is %d minutes." % (sum(asked), total))
    result, start = [], entry["start_at"]
    for index, (piece, value) in enumerate(zip(pieces, asked)):
        end = entry["end_at"] if index == len(pieces) - 1 else start + value * 60_000
        result.append((start, end, piece))
        start = end
    return result


def week_days(sunday):
    return [sunday + timedelta(days=n) for n in range(7)]
