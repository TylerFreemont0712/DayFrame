"""The weekly "What I did" sheet (D-094): hours, time per ticket and project, completed work.

`build()` turns a snapshot into plain data for one Sunday-first week. The Time page shows
it and `rows()` lays it out for the Excel file, in English or Japanese. Time is clipped to
each day in the workspace time zone, like the bottom bar's daily total.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import domain as D
from . import planning
from . import workhours as WH

LANGUAGES = (("en", "English"), ("ja", "日本語"))

TEXT = {
    "en": {
        "title": "What I did",
        "week": "Week",
        "summary": "Summary",
        "totals": "Totals",
        "scheduled": "Scheduled",
        "worked": "Worked",
        "tracked": "Tracked",
        "on_tickets": "On tickets",
        "general": "General work",
        "difference": "Worked − scheduled to date",
        "to_describe": "Still to describe",
        "day": "Day",
        "date": "Date",
        "hours": "Hours",
        "clock_in": "In",
        "clock_out": "Out",
        "late": "Worked late",
        "auto": "Stopped automatically",
        "project": "Project",
        "ticket": "Ticket",
        "key": "Key",
        "status": "Status",
        "time": "Time",
        "notes": "Notes",
        "start": "Start",
        "end": "End",
        "completed": "Completed this week",
        "completed_on": "Completed",
        "by_project": "Time per project",
        "by_ticket": "Time per ticket",
        "days": "Days",
        "entries": "Sessions",
        "none": "None",
        "day_off": "Day off",
        "no_project": "No project",
        "yes": "Yes",
        "comments": "Comments posted",
    },
    "ja": {
        "title": "週次業務報告",
        "week": "週",
        "summary": "概要",
        "totals": "合計",
        "scheduled": "所定時間",
        "worked": "勤務時間",
        "tracked": "記録時間",
        "on_tickets": "チケット作業",
        "general": "一般業務",
        "difference": "勤務 − 所定（本日まで）",
        "to_describe": "未記入",
        "day": "曜日",
        "date": "日付",
        "hours": "勤務予定",
        "clock_in": "出勤",
        "clock_out": "退勤",
        "late": "残業",
        "auto": "自動終了",
        "project": "プロジェクト",
        "ticket": "チケット",
        "key": "キー",
        "status": "状態",
        "time": "時間",
        "notes": "メモ",
        "start": "開始",
        "end": "終了",
        "completed": "今週完了",
        "completed_on": "完了日",
        "by_project": "プロジェクト別時間",
        "by_ticket": "チケット別時間",
        "days": "日別",
        "entries": "作業記録",
        "none": "なし",
        "day_off": "休日",
        "no_project": "プロジェクトなし",
        "yes": "はい",
        "comments": "コメント数",
    },
}
STATUS_JA = {"inbox": "未着手", "ready": "進行中", "doing": "処理済み", "review": "レビュー", "done": "完了"}


def words(lang):
    return TEXT.get(lang, TEXT["en"])


def weekday(day, lang):
    return WH.WEEKDAYS_JA[WH.weekday_index(day)] if lang == "ja" else WH.WEEKDAYS[WH.weekday_index(day)][:3]


def status_name(status, lang):
    return STATUS_JA.get(status, status) if lang == "ja" else D.STATUS_NAMES.get(status, status)


def ticket_key(snapshot, ticket):
    project = next((p for p in snapshot["project"] if p["id"] == ticket["project_id"]), {})
    return project.get("project_key", "T") + "-" + ticket["id"][:6].upper()


def hours(ms):
    """Hours and minutes for the sheet, such as 7:45."""
    minutes = round(max(0, ms) / 60_000)
    return "%d:%02d" % (minutes // 60, minutes % 60)


def signed_hours(ms):
    return ("−" if ms < 0 else "+") + hours(abs(ms))


def clock_text(ms, zone):
    return datetime.fromtimestamp(ms / 1000, ZoneInfo(zone)).strftime("%H:%M") if ms else ""


def week_start(day):
    return planning.sunday(day)


def needs_description(entry):
    """General work with no note yet (D-093)."""
    return not entry["ticket_id"] and not entry.get("note", "").strip()


# A session longer than this is flagged on the Time page: usually a timer left running.
LONG_SESSION_MS = 12 * 3_600_000


def review_notes(entries):
    """{entry id: why it needs a look} for sessions that are suspiciously long or overlap
    another session."""
    notes = {}
    ordered = sorted(entries, key=lambda e: (e["start_at"], e["end_at"]))
    latest = None  # the session that ends last among those seen so far
    for entry in ordered:
        if latest is not None and entry["start_at"] < latest["end_at"]:
            notes.setdefault(entry["id"], "Overlaps another session")
            notes.setdefault(latest["id"], "Overlaps another session")
        if latest is None or entry["end_at"] > latest["end_at"]:
            latest = entry
    for entry in entries:
        length = entry["end_at"] - entry["start_at"]
        if length > LONG_SESSION_MS:
            notes[entry["id"]] = "Longer than %d hours: %s" % (
                LONG_SESSION_MS // 3_600_000,
                D.short_time(length),
            )
    return notes


def entries_with_timer(snapshot, now_ms):
    """Saved sessions plus the running timer's current segment, marked running."""
    entries = list(snapshot["entry"])
    timer = WH.find(snapshot, "timer", "active")
    if timer and timer["start_at"] and now_ms > timer["start_at"]:
        entries.append(
            {
                "id": "running",
                "ticket_id": timer["ticket_id"],
                "start_at": timer["start_at"],
                "end_at": now_ms,
                "note": "",
                "running": True,
            }
        )
    return entries


def build(snapshot, sunday, now_ms, lang="en"):
    zone = snapshot["settings"]["timezone"]
    schedule = WH.schedule_of(snapshot)
    tickets = {t["id"]: t for t in snapshot["ticket"]}
    projects = {p["id"]: p for p in snapshot["project"]}
    text = words(lang)
    first, _ = D.day_bounds(sunday.isoformat(), zone)
    _, last = D.day_bounds((sunday + timedelta(days=6)).isoformat(), zone)
    entries = [
        e for e in entries_with_timer(snapshot, now_ms) if e["end_at"] > first and e["start_at"] < last
    ]
    entries.sort(key=lambda e: (e["start_at"], e["id"]))

    def describe(entry, start, end):
        ticket = tickets.get(entry["ticket_id"])
        project = projects.get(ticket["project_id"]) if ticket else None
        return {
            "id": entry["id"],
            "start": start,
            "end": end,
            "start_text": clock_text(start, zone),
            "end_text": clock_text(end, zone),
            "ms": end - start,
            "ticket_id": entry["ticket_id"],
            "key": ticket_key(snapshot, ticket) if ticket else "",
            "title": ticket["title"] if ticket else text["general"],
            "project": project["name"] if project else "",
            "note": entry.get("note", ""),
            "running": bool(entry.get("running")),
        }

    days, sessions = [], []
    for day in WH.week_days(sunday):
        d0, d1 = D.day_bounds(day.isoformat(), zone)
        plan = WH.day_plan(schedule, day)
        record = WH.workday_of(snapshot, day)
        pieces = [
            describe(e, max(e["start_at"], d0), min(e["end_at"], d1))
            for e in entries
            if e["end_at"] > d0 and e["start_at"] < d1
        ]
        sessions += pieces
        tracked = sum(x["ms"] for x in pieces)
        general = sum(x["ms"] for x in pieces if not x["ticket_id"])
        days.append(
            {
                "date": day.isoformat(),
                "weekday": weekday(day, lang),
                "hours": WH.hours_text(plan) if plan else text["day_off"],
                "scheduled": WH.scheduled_ms(plan),
                "clock_in": clock_text(WH.first_in(record), zone),
                "clock_out": clock_text(WH.last_out(record), zone) if not WH.on_clock(record) else "",
                "open": WH.on_clock(record),
                "worked": WH.worked_ms(schedule, record, zone, now_ms),
                "tracked": tracked,
                "general": general,
                "on_tickets": tracked - general,
                "late": bool(record and record["late"]),
                "auto": bool(record and record["auto_out"]),
                "sessions": pieces,
            }
        )

    by_ticket = {}
    for s in sessions:
        item = by_ticket.setdefault(
            s["ticket_id"],
            {
                "ticket_id": s["ticket_id"],
                "key": s["key"],
                "title": s["title"],
                "project": s["project"] or ("" if not s["ticket_id"] else text["no_project"]),
                "ms": 0,
                "notes": [],
                "status": "",
            },
        )
        item["ms"] += s["ms"]
        note = s["note"].strip()
        if note and note not in item["notes"]:
            item["notes"].append(note)
        ticket = tickets.get(s["ticket_id"])
        if ticket:
            item["status"] = status_name(ticket["status"], lang)
    ticket_rows = sorted(by_ticket.values(), key=lambda x: (-x["ms"], x["key"]))

    by_project = {}
    for item in ticket_rows:
        name = item["project"] or text["general"]
        by_project[name] = by_project.get(name, 0) + item["ms"]
    project_rows = sorted(by_project.items(), key=lambda x: (-x[1], x[0]))

    completed = sorted(
        (
            t
            for t in snapshot["ticket"]
            if not t["archived"] and t["status"] == "done" and first <= t.get("completed_at", 0) < last
        ),
        key=lambda t: t["completed_at"],
    )
    completed_rows = [
        {
            "key": ticket_key(snapshot, t),
            "title": t["title"],
            "project": projects.get(t["project_id"], {}).get("name", ""),
            "date": D.day_key(zone, t["completed_at"]),
            "ms": sum(e["end_at"] - e["start_at"] for e in snapshot["entry"] if e["ticket_id"] == t["id"]),
        }
        for t in completed
    ]
    posts = sum(
        1
        for p in snapshot.get("post", [])
        if not p.get("archived") and first <= p.get("created_at", 0) < last
    )
    summary = WH.find(snapshot, "workweek", sunday.isoformat())
    totals = {
        "scheduled": sum(d["scheduled"] for d in days),
        "worked": sum(d["worked"] for d in days),
        "tracked": sum(d["tracked"] for d in days),
        "general": sum(d["general"] for d in days),
        "on_tickets": sum(d["on_tickets"] for d in days),
    }
    # Mid-week, worked time is compared with the hours scheduled up to and including today.
    today = WH.local_day(now_ms, zone).isoformat()
    totals["scheduled_to_date"] = sum(d["scheduled"] for d in days if d["date"] <= today)
    totals["difference"] = totals["worked"] - totals["scheduled_to_date"]
    return {
        "lang": lang,
        "zone": zone,
        "week_start": sunday.isoformat(),
        "week_end": (sunday + timedelta(days=6)).isoformat(),
        "hours_on": bool(schedule and schedule["enabled"]),
        "days": days,
        "totals": totals,
        "tickets": ticket_rows,
        "projects": project_rows,
        "completed": completed_rows,
        "comments": posts,
        "to_describe": [s for s in sessions if needs_description(s) and not s["running"]],
        "summary": summary["summary"] if summary else "",
    }


def plain_text(sheet):
    """The sheet as text: the starting point for a summary, and what the local model reads."""
    t = words(sheet["lang"])
    lines = [t["title"] + " · " + sheet["week_start"] + " – " + sheet["week_end"], ""]
    totals = sheet["totals"]
    lines.append(
        "%s %s · %s %s · %s %s · %s %s"
        % (
            t["worked"],
            hours(totals["worked"]),
            t["scheduled"],
            hours(totals["scheduled"]),
            t["on_tickets"],
            hours(totals["on_tickets"]),
            t["general"],
            hours(totals["general"]),
        )
    )
    lines += ["", t["by_ticket"] + ":"]
    for item in sheet["tickets"]:
        label = (item["key"] + " " if item["key"] else "") + item["title"]
        notes = "; ".join(item["notes"])
        lines.append("- %s (%s)%s" % (label, hours(item["ms"]), ": " + notes if notes else ""))
    lines += ["", t["completed"] + ":"]
    lines += ["- %s %s" % (c["key"], c["title"]) for c in sheet["completed"]] or ["- " + t["none"]]
    return "\n".join(lines)


def rows(sheet):
    """Worksheets for the Excel file: [(name, rows, column widths), ...].

    Durations are written as day fractions with an [h]:mm format (see xlsx.Duration).
    """
    from .xlsx import Bold, Duration

    t = words(sheet["lang"])
    totals = sheet["totals"]
    summary = [
        [Bold(t["title"]), sheet["week_start"] + " – " + sheet["week_end"]],
        [],
        [Bold(t["totals"])],
    ]
    if sheet["hours_on"]:
        summary.append([t["scheduled"], Duration(totals["scheduled"])])
        summary.append([t["worked"], Duration(totals["worked"])])
        summary.append([t["difference"], signed_hours(totals["difference"])])
    summary += [
        [t["tracked"], Duration(totals["tracked"])],
        [t["on_tickets"], Duration(totals["on_tickets"])],
        [t["general"], Duration(totals["general"])],
        [t["completed"], len(sheet["completed"])],
        [t["comments"], sheet["comments"]],
        [],
        [Bold(t["summary"])],
    ]
    summary += [[line] for line in (sheet["summary"] or "").splitlines()] or [[""]]
    summary += [[], [Bold(t["by_project"])], [Bold(t["project"]), Bold(t["time"])]]
    summary += [[name, Duration(ms)] for name, ms in sheet["projects"]]
    summary += [[], [Bold(t["completed"])], [Bold(t["key"]), Bold(t["ticket"]), Bold(t["project"])]]
    summary += [[c["key"], c["title"], c["project"]] for c in sheet["completed"]]

    days = [
        [
            Bold(t["date"]),
            Bold(t["day"]),
            Bold(t["hours"]),
            Bold(t["clock_in"]),
            Bold(t["clock_out"]),
            Bold(t["worked"]),
            Bold(t["tracked"]),
            Bold(t["on_tickets"]),
            Bold(t["general"]),
            Bold(t["late"]),
        ]
    ]
    for d in sheet["days"]:
        days.append(
            [
                d["date"],
                d["weekday"],
                d["hours"],
                d["clock_in"],
                d["clock_out"],
                Duration(d["worked"]),
                Duration(d["tracked"]),
                Duration(d["on_tickets"]),
                Duration(d["general"]),
                t["yes"] if d["late"] else "",
            ]
        )

    tickets = [
        [
            Bold(t["key"]),
            Bold(t["ticket"]),
            Bold(t["project"]),
            Bold(t["status"]),
            Bold(t["time"]),
            Bold(t["notes"]),
        ]
    ]
    for item in sheet["tickets"]:
        tickets.append(
            [
                item["key"],
                item["title"],
                item["project"],
                item["status"],
                Duration(item["ms"]),
                "; ".join(item["notes"]),
            ]
        )

    sessions = [
        [
            Bold(t["date"]),
            Bold(t["start"]),
            Bold(t["end"]),
            Bold(t["time"]),
            Bold(t["key"]),
            Bold(t["ticket"]),
            Bold(t["project"]),
            Bold(t["notes"]),
        ]
    ]
    for d in sheet["days"]:
        for s in d["sessions"]:
            sessions.append(
                [
                    d["date"],
                    s["start_text"],
                    s["end_text"],
                    Duration(s["ms"]),
                    s["key"],
                    s["title"],
                    s["project"],
                    s["note"],
                ]
            )
    return [
        (t["summary"], summary, [28, 40, 24]),
        (t["days"], days, [12, 6, 34, 8, 8, 10, 10, 12, 12, 10]),
        (t["by_ticket"], tickets, [14, 44, 22, 12, 10, 60]),
        (t["entries"], sessions, [12, 8, 8, 10, 14, 44, 22, 60]),
    ]
