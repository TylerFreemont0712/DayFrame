"""Ticket statistics for the Tickets overview: counts, trends and breakdowns.

Pure functions over a Store snapshot. Weeks are Sunday-first and days follow the
configured time zone, the same as the calendar and the daily tracked total.
"""

from __future__ import annotations
from datetime import date, timedelta
from statistics import median
from . import domain as D
from . import planning as P

OPEN_STAGES = ("inbox", "ready", "doing", "review")


def is_blocked(ticket, by_id):
    return any(
        by_id.get(dep) and by_id[dep]["status"] != "done" and not by_id[dep].get("deleted_at")
        for dep in ticket["dependencies"]
    )


def day_of(ms, zone):
    return D.day_key(zone, ms) if ms else ""


def overlap(entry, start, end):
    return max(0, min(entry["end_at"], end) - max(entry["start_at"], start))


def overview(snapshot, today, zone, now_ms):
    """Every number and series the Tickets overview shows."""
    tickets = [t for t in snapshot["ticket"] if not t["archived"]]
    by_id = {t["id"]: t for t in snapshot["ticket"]}
    projects = {p["id"]: p for p in snapshot["project"]}
    open_tickets = [t for t in tickets if t["status"] != "done"]
    this_week = P.sunday(today)
    last_week = this_week - timedelta(days=7)
    week_start = D.day_bounds(this_week.isoformat(), zone)[0]
    last_week_start = D.day_bounds(last_week.isoformat(), zone)[0]
    entries = snapshot["entry"]

    def completed_between(start, end):
        return [t for t in tickets if t["completed_at"] and start <= t["completed_at"] < end]

    def tracked_between(start, end):
        return sum(overlap(e, start, end) for e in entries)

    soon = (date.fromisoformat(today) + timedelta(days=7)).isoformat()
    recent = [
        t
        for t in tickets
        if t["completed_at"] and t["created_at"] and now_ms - t["completed_at"] < 30 * 86_400_000
    ]
    cycle = median([(t["completed_at"] - t["created_at"]) / 86_400_000 for t in recent]) if recent else None

    # Daily series for the last 14 days, oldest first.
    days = [(date.fromisoformat(today) - timedelta(days=n)).isoformat() for n in range(13, -1, -1)]
    completed_by_day = {d: 0 for d in days}
    for t in tickets:
        key = day_of(t["completed_at"], zone)
        if key in completed_by_day:
            completed_by_day[key] += 1
    tracked_by_day = []
    for d in days:
        start, end = D.day_bounds(d, zone)
        tracked_by_day.append((d, tracked_between(start, min(end, now_ms)) if start <= now_ms else 0))

    # Weekly created and completed for the last 8 weeks.
    weekly = []
    for n in range(7, -1, -1):
        start_day = this_week - timedelta(days=7 * n)
        start, _ = D.day_bounds(start_day.isoformat(), zone)
        end = D.day_bounds((start_day + timedelta(days=7)).isoformat(), zone)[0]
        created = sum(1 for t in tickets if t["created_at"] and start <= t["created_at"] < end)
        weekly.append((start_day.isoformat(), created, len(completed_between(start, end))))

    by_status = [(D.STATUS_NAMES[s], sum(t["status"] == s for t in open_tickets)) for s in OPEN_STAGES]
    counts = {}
    for t in open_tickets:
        counts[t["project_id"]] = counts.get(t["project_id"], 0) + 1
    # Project rows keep their ids beside their names, so a click can list that project's tickets.
    project_rows = sorted(
        ((projects.get(pid, {}).get("name", "Project"), n, pid) for pid, n in counts.items()),
        key=lambda x: (-x[1], x[0]),
    )
    tracked_by_ticket = {}
    for e in entries:
        tracked_by_ticket[e["ticket_id"]] = (
            tracked_by_ticket.get(e["ticket_id"], 0) + e["end_at"] - e["start_at"]
        )
    effort = {}
    for t in tickets:
        estimate, tracked = effort.get(t["project_id"], (0, 0))
        effort[t["project_id"]] = (
            estimate + t["estimate_min"] * 60_000,
            tracked + tracked_by_ticket.get(t["id"], 0),
        )
    effort_rows = sorted(effort.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:6]
    effort_names = [
        (projects.get(pid, {}).get("name", "Project"), values, pid) for pid, values in effort_rows
    ]
    return {
        "open": len(open_tickets),
        "active": sum(t["status"] in ("ready", "doing", "review") for t in open_tickets),
        "completed_week": len(completed_between(week_start, now_ms + 1)),
        "completed_last_week": len(completed_between(last_week_start, week_start)),
        "created_week": sum(1 for t in tickets if t["created_at"] >= week_start),
        "overdue": sum(1 for t in open_tickets if t["due_date"] and t["due_date"] < today),
        "due_soon": sum(1 for t in open_tickets if t["due_date"] and today <= t["due_date"] <= soon),
        "blocked": sum(1 for t in open_tickets if is_blocked(t, by_id)),
        "tracked_week": tracked_between(week_start, now_ms),
        "tracked_last_week": tracked_between(last_week_start, week_start),
        "estimate_open": sum(t["estimate_min"] for t in open_tickets) * 60_000,
        "cycle_days": cycle,
        "completed_days": [(d, completed_by_day[d]) for d in days],
        "tracked_days": tracked_by_day,
        "weekly": weekly,
        "by_status": by_status,
        "by_project": [(name, n) for name, n, _ in project_rows],
        "by_project_ids": [pid for _, _, pid in project_rows],
        "effort": [(name, values) for name, values, _ in effort_names],
        "effort_ids": [pid for _, _, pid in effort_names],
        "week_start": this_week.isoformat(),
    }


def chart_tickets(spec, tickets, entries, zone):
    """The tickets behind one mark of the Tickets overview. spec is (kind, value), where value is
    a day, a week's Sunday, a stage or a project id, matching the chart it came from."""
    kind, value = spec
    if kind == "completed_day":
        return [t for t in tickets if t["completed_at"] and day_of(t["completed_at"], zone) == value]
    if kind == "tracked_day":
        start, end = D.day_bounds(value, zone)
        ids = {e["ticket_id"] for e in entries if overlap(e, start, end)}
        return [t for t in tickets if t["id"] in ids]
    if kind in ("created_week", "completed_week"):
        start_day = date.fromisoformat(value)
        start = D.day_bounds(start_day.isoformat(), zone)[0]
        end = D.day_bounds((start_day + timedelta(days=7)).isoformat(), zone)[0]
        if kind == "created_week":
            return [t for t in tickets if t["created_at"] and start <= t["created_at"] < end]
        return [t for t in tickets if t["completed_at"] and start <= t["completed_at"] < end]
    if kind == "status":
        return [t for t in tickets if t["status"] != "done" and t["status"] == value]
    if kind == "open_project":
        return [t for t in tickets if t["status"] != "done" and t["project_id"] == value]
    if kind == "project":
        return [t for t in tickets if t["project_id"] == value]
    return []


QUICK_VIEWS = (
    ("open", "All open"),
    ("mine", "Assigned to me"),
    ("week", "Due this week"),
    ("overdue", "Overdue"),
    ("blocked", "Blocked"),
    ("unscheduled", "No due date"),
    ("done_week", "Completed this week"),
    ("all", "Everything"),
)


def quick_filter(view, tickets, by_id, today, week_start_ms):
    """Tickets for a quick view in the Tickets context pane."""
    week_end = (P.sunday(today) + timedelta(days=6)).isoformat()
    tests = {
        "open": lambda t: t["status"] != "done",
        # A personal workspace: every ticket is yours until team assignment exists.
        "mine": lambda t: t["status"] != "done",
        "week": lambda t: t["status"] != "done" and t["due_date"] and t["due_date"] <= week_end,
        "overdue": lambda t: t["status"] != "done" and t["due_date"] and t["due_date"] < today,
        "blocked": lambda t: t["status"] != "done" and is_blocked(t, by_id),
        "unscheduled": lambda t: t["status"] != "done" and not t["due_date"],
        "done_week": lambda t: t["completed_at"] and t["completed_at"] >= week_start_ms,
        "all": lambda t: True,
    }
    test = tests.get(view, tests["open"])
    return [t for t in tickets if not t["archived"] and test(t)]


# The Current view: what is being worked on and what comes next --------------------------

CURRENT_GROUPS = (
    ("active", "Working on", "In progress or processed, most urgent first"),
    ("review", "In review", "Finished work waiting for a check"),
    ("waiting", "Waiting", "Blocked by unfinished tickets or waiting on a reply"),
    ("next", "Up next", "Not started, due within two weeks or high priority"),
)
NEXT_DAYS = 14


def is_waiting(ticket):
    """A ticket waiting on someone else: an email or admin ticket marked as waiting."""
    from .kinds import WAITING_STATES

    details = ticket.get("details") or {}
    return ticket.get("ticket_type") in ("email", "admin") and details.get("state") in WAITING_STATES


def progress(ticket, tracked_ms):
    """(fraction 0..1 or None, short text) for how far along a ticket is: translated lines for
    translation jobs, then the checklist, then tracked time against the estimate."""
    details = ticket.get("details") or {}
    segments = details.get("segments") or 0
    if ticket.get("ticket_type") == "translation" and isinstance(segments, (int, float)) and segments > 0:
        done = details.get("approved") or details.get("translated") or 0
        done = done if isinstance(done, (int, float)) else 0
        word = "approved" if details.get("approved") else "translated"
        return min(1.0, done / segments), "%d / %d lines %s" % (done, segments, word)
    if ticket["checklist"]:
        done = sum(bool(step["done"]) for step in ticket["checklist"])
        return done / len(ticket["checklist"]), "%d / %d steps" % (done, len(ticket["checklist"]))
    if ticket["estimate_min"]:
        estimate = ticket["estimate_min"] * 60000
        return min(1.0, tracked_ms / estimate), D.short_time(tracked_ms) + " of " + D.short_time(estimate)
    if tracked_ms:
        return None, D.short_time(tracked_ms) + " tracked"
    return None, ""


def next_step(ticket):
    """The first unchecked checklist step, or ""."""
    return next((step["text"] for step in ticket["checklist"] if not step["done"]), "")


def due_text(due, today):
    """("overdue" | "today" | "soon" | "later" | "", text) for a due date."""
    if not due:
        return "", ""
    days = (date.fromisoformat(due) - date.fromisoformat(today)).days
    if days < 0:
        return "overdue", "%d day%s overdue" % (-days, "" if days == -1 else "s")
    if days == 0:
        return "today", "Due today"
    if days == 1:
        return "soon", "Due tomorrow"
    if days < 7:
        return "soon", "Due in %d days" % days
    return "later", "Due " + due[5:]


def _urgency(ticket, today):
    order = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
    due = ticket["due_date"] or "9999-12-31"
    return (due, order.get(ticket["priority"], 2), -ticket.get("created_at", 0))


def current_groups(tickets, by_id, today, timer_ticket=""):
    """{group: [ticket, ...]} for the Current view; the timer's ticket leads Working on."""
    soon = (date.fromisoformat(today) + timedelta(days=NEXT_DAYS)).isoformat()
    groups = {key: [] for key, _, _ in CURRENT_GROUPS}
    for t in tickets:
        if t["archived"] or t["status"] == "done":
            continue
        if t["status"] != "review" and (is_blocked(t, by_id) or is_waiting(t)):
            groups["waiting"].append(t)
        elif t["status"] in ("ready", "doing") or t["id"] == timer_ticket:
            groups["active"].append(t)
        elif t["status"] == "review":
            groups["review"].append(t)
        elif (t["due_date"] and t["due_date"] <= soon) or t["priority"] in ("high", "urgent"):
            groups["next"].append(t)
    for key, items in groups.items():
        items.sort(key=lambda t: (t["id"] != timer_ticket, *_urgency(t, today)))
    return groups
