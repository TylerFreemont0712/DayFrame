"""Which reminders are due, for events and ticket deadlines.

Only items whose `reminders` list is filled in remind (D-028). A reminder is a number of
minutes before the item starts. A timed event starts at its start time; an all-day event or
a deadline counts as starting at the all-day reminder time (09:00 unless changed) on its day,
so "1 day before" a deadline reminds at 09:00 the day before.

Times are naive wall-clock datetimes in the workspace time zone. Nothing here reads the
clock: the caller passes the last check and now, which keeps the rules testable.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from . import planning

# Reminders missed while DayFrame was closed for longer than this are not shown.
LOOKBACK = timedelta(days=1)
# A reminder shown this long after its time is marked as missed.
LATE = timedelta(minutes=10)
ALL_DAY_AT = "09:00"
CHOICES = (
    (0, "At the start"),
    (5, "5 minutes before"),
    (10, "10 minutes before"),
    (15, "15 minutes before"),
    (30, "30 minutes before"),
    (60, "1 hour before"),
    (120, "2 hours before"),
    (1440, "1 day before"),
    (2880, "2 days before"),
    (10080, "1 week before"),
)
# For all-day items and deadlines, which have no start time of their own.
ALL_DAY_CHOICES = (
    (0, "On the day"),
    (1440, "1 day before"),
    (2880, "2 days before"),
    (10080, "1 week before"),
)


def describe(minutes, all_day=False):
    """A reminder's label, such as "15 minutes before" or "1 day before"."""
    for value, text in ALL_DAY_CHOICES if all_day else CHOICES:
        if value == minutes:
            return text
    if minutes % 1440 == 0:
        days = minutes // 1440
        return "%d day%s before" % (days, "" if days == 1 else "s")
    if minutes % 60 == 0:
        return "%d hours before" % (minutes // 60)
    return "%d minutes before" % minutes


def quiet(now, start, end):
    """True when `now` (a datetime or time) falls in quiet hours from start to end ("HH:MM").

    Quiet hours may cross midnight (22:00 to 07:00). Empty or equal times mean none.
    """
    if not start or not end or start == end:
        return False
    current = (now.time() if isinstance(now, datetime) else now).strftime("%H:%M")
    if start < end:
        return start <= current < end
    return current >= start or current < end


def _when(start, all_day, deadline, now):
    days = (start.date() - now.date()).days
    if days == 0:
        day = "today"
    elif days == 1:
        day = "tomorrow"
    elif days == -1:
        day = "yesterday"
    else:
        day = "on " + start.strftime("%a, %b ") + str(start.day)
    if deadline:
        return "Due " + day
    if all_day:
        return "All day " + day
    clock = start.strftime("%H:%M")
    if start <= now:
        return ("Started at " if days == 0 else "Started " + day + " at ") + clock
    return "Starts " + day + " at " + clock


def due(snapshot, since, now, all_day_at=ALL_DAY_AT):
    """Reminders whose time falls after `since` and at or before `now`, oldest first.

    Each reminder's id names the item, the occurrence and the lead time, so recording it
    as a notice twice is harmless and a reminder is shown once even if checks overlap.
    """
    since = max(since, now - LOOKBACK)
    if now <= since:
        return []
    at_all_day = time.fromisoformat(all_day_at)
    events = [
        e for e in snapshot.get("event", []) if e.get("reminders") and not e.get("archived") and e.get("date")
    ]
    tickets = [
        t
        for t in snapshot.get("ticket", [])
        if t.get("reminders") and not t.get("archived") and t.get("due_date") and t.get("status") != "done"
    ]
    lead = max((m for r in (*events, *tickets) for m in r["reminders"]), default=0)
    first_day, last_day = since.date(), (now + timedelta(minutes=lead)).date()
    found = []

    def add(kind, record, day, start, all_day, deadline):
        for minutes in record["reminders"]:
            at = start - timedelta(minutes=minutes)
            if since < at <= now:
                late = now - at > LATE
                body = _when(start, all_day, deadline, now)
                found.append(
                    {
                        "id": "reminder:%s:%s:%s:%d" % (kind, record["id"], day, minutes),
                        "kind": kind,
                        "record_id": record["id"],
                        "title": record["title"],
                        "body": ("Missed while DayFrame was closed · " if late else "") + body,
                        "at": at,
                        "start": start,
                        "minutes": minutes,
                        "late": late,
                        "target": ("event:" if kind == "event" else "ticket:") + record["id"],
                    }
                )

    for event in events:
        for first, _last in planning.event_occurrences(event, first_day, last_day):
            all_day = not event.get("start_time")
            start_at = at_all_day if all_day else time.fromisoformat(event["start_time"][:5])
            add("event", event, first.isoformat(), datetime.combine(first, start_at), all_day, False)
    for ticket in tickets:
        day = date.fromisoformat(ticket["due_date"])
        if first_day <= day <= last_day:
            add("deadline", ticket, ticket["due_date"], datetime.combine(day, at_all_day), True, True)
    return sorted(found, key=lambda r: (r["at"], r["title"], r["id"]))
