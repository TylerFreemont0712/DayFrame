"""Work codes for the timesheet (D-098): PJCD project codes and 業務CD task codes.

The library holds both kinds as `workcode` records. Every session is booked to one PJCD and
one 業務CD: its own codes when it has them, else its ticket's own, else the code one of the
ticket's labels names (D-106: a 業務CD for Meeting), else the work type of the ticket's kind
(a Translation ticket books Translation), else its project's defaults. A work type has a
development code (開発) and an other code (なし); the variant follows the PJCD's
classification, and so does the choice between a label's codes.

`timesheet()` lays a Sunday-first week out as a timesheet: one row per PJCD + 業務CD
pair, each day's time rounded to the nearest half hour, and the totals. When General work
has codes, its row fills each worked day up to the day's hours (D-117). Pure Python.
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import domain as D
from . import weekly
from . import workhours as WH

PROJECT, TASK = D.WORK_CODE_TYPES
VARIANTS = (("dev", "開発 · development"), ("other", "なし · other"), ("", "Either"))
VARIANT_SHORT = {"dev": "開発", "other": "なし", "": ""}
# Ticket kinds whose work type is known (kinds.TICKET_KINDS).
KIND_WORK = {"translation": "Translation"}
STEP_MS = 30 * 60_000
# No codes ship with DayFrame: a workplace's codes are its own, so the owner adds them in the
# library, and sync carries them to other devices.
HEADINGS = {
    PROJECT: ("PJCD", "PJ名"),
    TASK: ("業務CD", "業務内容"),
}


# Lookups ------------------------------------------------------------------------------------


def all_codes(snapshot):
    """{id: record} for every code, removed ones included, so old sessions keep their label."""
    return {c["id"]: c for c in snapshot.get("workcode", [])}


def codes(snapshot, code_type):
    """The library's codes of one type in their order: pinned first, then by code."""
    found = [c for c in snapshot.get("workcode", []) if c["code_type"] == code_type and not c["archived"]]
    return sorted(found, key=lambda c: (not c["pinned"], c["code"].casefold()))


def label(code):
    if not code:
        return ""
    return code["code"] + "  " + code["name"] + ("  (removed)" if code.get("archived") else "")


def work_types(snapshot):
    return sorted({c["work_type"] for c in codes(snapshot, TASK) if c["work_type"]}, key=str.casefold)


def for_work(snapshot, work_type, variant):
    """The 業務CD of a work type in the wanted variant (開発 or なし), else one for either."""
    found = [c for c in codes(snapshot, TASK) if c["work_type"].casefold() == (work_type or "").casefold()]
    for wanted in (variant, ""):
        match = next((c for c in found if c["variant"] == wanted), None)
        if match:
            return match
    return found[0] if found else None


def label_code(snapshot, labels, code_type, variant=""):
    """The library code the first of these labels names (D-106), or None; a ticket keeps its
    labels in alphabetical order, so that is the first in that order. When a label names
    several codes of the type, the one in the wanted variant (開発 or なし) wins, then one for
    either."""
    library = codes(snapshot, code_type)
    for name in labels or ():
        key = name.casefold()
        matches = [c for c in library if key in {x.casefold() for x in c.get("labels") or ()}]
        if matches:
            for wanted in (variant, ""):
                match = next((c for c in matches if c["variant"] == wanted), None)
                if match:
                    return match
            return matches[0]
    return None


# Which codes a session books ----------------------------------------------------------------


def defaults(snapshot, ticket_id, pj=""):
    """The codes a session on this ticket (or General work, with "") books when it has none of
    its own: {"pj", "task", "pj_from", "task_from"}, code ids and where each came from.

    pj, when given, is the PJCD the session books anyway; a work type then picks the 業務CD
    that matches its classification (開発 or なし) instead of the project's.
    """
    library = all_codes(snapshot)
    result = {"pj": "", "pj_from": "", "task": "", "task_from": ""}
    if not ticket_id:
        settings = snapshot.get("settings", {})
        if settings.get("generalPjCode") in library:
            result.update(pj=settings["generalPjCode"], pj_from="general")
        if settings.get("generalTaskCode") in library:
            result.update(task=settings["generalTaskCode"], task_from="general")
        return result
    ticket = next((t for t in snapshot["ticket"] if t["id"] == ticket_id), None)
    if not ticket:
        return result
    if ticket.get("pj_code") in library:
        result.update(pj=ticket["pj_code"], pj_from="ticket")
    else:
        result.update(ticket_pj(snapshot, ticket))
    if ticket.get("task_code") in library:
        result.update(task=ticket["task_code"], task_from="ticket")
    else:
        result.update(ticket_default(snapshot, ticket, pj or result["pj"]))
    return result


def ticket_pj(snapshot, ticket):
    """{"pj", "pj_from"}: the PJCD a ticket books when it has none of its own, from a label or
    else its project."""
    library = all_codes(snapshot)
    labelled = label_code(snapshot, ticket.get("labels"), PROJECT)
    if labelled:
        return {"pj": labelled["id"], "pj_from": "label"}
    project = next((p for p in snapshot["project"] if p["id"] == ticket.get("project_id")), {})
    if project.get("pj_code") in library:
        return {"pj": project["pj_code"], "pj_from": "project"}
    return {"pj": "", "pj_from": ""}


def ticket_default(snapshot, ticket, pj=""):
    """{"task", "task_from"}: the 業務CD a ticket books when it has none of its own, from one of
    its labels, its kind's work type (in the variant of the PJCD booked) or else its
    project's default."""
    library = all_codes(snapshot)
    project = next((p for p in snapshot["project"] if p["id"] == ticket.get("project_id")), {})
    if not pj:
        own = ticket.get("pj_code") if ticket.get("pj_code") in library else ""
        pj = own or ticket_pj(snapshot, ticket)["pj"]
    variant = library[pj]["variant"] if pj in library else ""
    labelled = label_code(snapshot, ticket.get("labels"), TASK, variant)
    if labelled:
        return {"task": labelled["id"], "task_from": "label"}
    if ticket.get("ticket_type") in KIND_WORK:
        match = for_work(snapshot, KIND_WORK[ticket["ticket_type"]], variant)
        if match:
            return {"task": match["id"], "task_from": "kind"}
    if project.get("task_code") in library:
        return {"task": project["task_code"], "task_from": "project"}
    return {"task": "", "task_from": ""}


def resolve(snapshot, entry):
    """(PJCD id, 業務CD id) the session books; "" where neither it nor its defaults say."""
    library = all_codes(snapshot)
    pj = entry.get("pj_code", "") if entry.get("pj_code", "") in library else ""
    task = entry.get("task_code", "") if entry.get("task_code", "") in library else ""
    if pj and task:
        return pj, task
    found = defaults(snapshot, entry["ticket_id"], pj)
    return pj or found["pj"], task or found["task"]


SOURCE_TEXT = {
    "ticket": "the ticket",
    "label": "a label",
    "kind": "the ticket's kind",
    "project": "the project",
    "general": "General work's defaults",
}


def ticket_codes(snapshot, ticket):
    """{"pj", "task", "pj_from", "task_from"} a session on ticket (a record or a draft with
    project_id, labels, ticket_type and its own codes) books when it has none of its own."""
    library = all_codes(snapshot)
    result = {"pj": "", "pj_from": "", "task": "", "task_from": ""}
    if ticket.get("pj_code") in library:
        result.update(pj=ticket["pj_code"], pj_from="ticket")
    else:
        result.update(ticket_pj(snapshot, ticket))
    if ticket.get("task_code") in library:
        result.update(task=ticket["task_code"], task_from="ticket")
    else:
        result.update(ticket_default(snapshot, ticket, result["pj"]))
    return result


def missing(snapshot, ticket):
    """The code types ("pj", "task") a session on ticket would book none of."""
    found = ticket_codes(snapshot, ticket)
    return [key for key in ("pj", "task") if not found[key]]


TITLE_NOISE = re.compile(r"[\d\W_]+")


def title_key(title):
    """A title without numbers and punctuation, so "第4回 All Hands" matches "第5回 All Hands"."""
    return " ".join(TITLE_NOISE.sub(" ", (title or "").casefold()).split())


def guess(snapshot, ticket):
    """A best guess at the codes for work on ticket when its own rules leave one unset.

    Earlier sessions vote with the codes they booked: sessions of the ticket itself and of
    tickets with the same title (a series of meetings) count most, then tickets that share a
    label, the same kind of ticket and the same project. A project named in the title votes for
    that project's codes. General work's defaults come last. Returns {"pj", "task", "pj_why",
    "task_why"}, with "" where nothing suggests a code."""
    library = all_codes(snapshot)
    live = {c["id"] for c in library.values() if not c["archived"]}
    found = ticket_codes(snapshot, ticket)
    result = {
        "pj": found["pj"],
        "task": found["task"],
        "pj_why": ("from " + SOURCE_TEXT[found["pj_from"]]) if found["pj"] else "",
        "task_why": ("from " + SOURCE_TEXT[found["task_from"]]) if found["task"] else "",
    }
    if found["pj"] and found["task"]:
        return result
    tickets = {t["id"]: t for t in snapshot.get("ticket", [])}
    key = title_key(ticket.get("title"))
    labels = {x.casefold() for x in ticket.get("labels") or ()}
    votes = {"pj": {}, "task": {}}
    reasons = {"pj": {}, "task": {}}

    def vote(kind, code, weight, why):
        if code in live and weight > 0:
            votes[kind][code] = votes[kind].get(code, 0) + weight
            best = reasons[kind].get(code)
            if not best or best[0] < weight:
                reasons[kind][code] = (weight, why)

    for entry in snapshot.get("entry", []):
        if entry.get("archived"):
            continue
        other = tickets.get(entry["ticket_id"])
        if not other:
            continue
        weight, why = 0, ""
        if ticket.get("id") and other["id"] == ticket["id"]:
            weight, why = 8, "booked before on this ticket"
        elif key and title_key(other["title"]) == key:
            weight, why = 6, "booked for “" + other["title"] + "”"
        shared = labels & {x.casefold() for x in other.get("labels") or ()}
        if shared and not why:
            why = "booked for other " + sorted(shared)[0] + " tickets"
        weight += 2 * bool(shared)
        if ticket.get("ticket_type") and other.get("ticket_type") == ticket.get("ticket_type"):
            weight += 1
            why = why or "booked for other tickets of this kind"
        if other["project_id"] == ticket.get("project_id"):
            weight += 1
            why = why or "booked for this project"
        if weight:
            pj, task = resolve(snapshot, entry)
            vote("pj", pj, weight, why)
            vote("task", task, weight, why)
    title = (ticket.get("title") or "").casefold()
    for project in snapshot.get("project", []):
        name = project["name"].casefold()
        if len(name) >= 3 and name in title and project["id"] != ticket.get("project_id"):
            vote("pj", project.get("pj_code", ""), 5, "the title names " + project["name"])
            vote("task", project.get("task_code", ""), 3, "the title names " + project["name"])
    settings = snapshot.get("settings", {})
    vote("pj", settings.get("generalPjCode", ""), 1, "General work's default")
    vote("task", settings.get("generalTaskCode", ""), 1, "General work's default")
    for kind in ("pj", "task"):
        if result[kind] or not votes[kind]:
            continue
        code = max(votes[kind], key=lambda c: (votes[kind][c], c))
        result[kind] = code
        result[kind + "_why"] = "best guess: " + reasons[kind][code][1]
    return result


def work_ticket(snapshot, kind, record):
    """The ticket an event's or a work block's time books to (D-112): its own, or for an event
    that is not a ticket yet the draft it becomes (in the Calendar project; a meeting carries
    the Meeting label). None for a work block whose ticket is gone."""
    ticket = next((t for t in snapshot.get("ticket", []) if t["id"] == record.get("ticket_id")), None)
    if ticket and not ticket.get("deleted_at"):
        return ticket
    if kind != "event":
        return None
    return {
        "id": "",
        "project_id": D.CALENDAR_PROJECT,
        "labels": [D.MEETING_LABEL] if record.get("event_type") == "meeting" else [],
        "ticket_type": D.EVENT_TICKET,
        "title": record.get("title", ""),
    }


def booking_codes(snapshot, ticket):
    """What booking work on ticket (a record, or a draft from work_ticket) needs: {"guess":
    guess(), "missing": the code types its rules leave unset that the library could fill}."""
    if not ticket.get("id"):
        snapshot = {**snapshot, "ticket": list(snapshot.get("ticket", [])) + [ticket]}
    filled = {"pj": bool(codes(snapshot, PROJECT)), "task": bool(codes(snapshot, TASK))}
    return {
        "guess": guess(snapshot, ticket),
        "missing": [key for key in missing(snapshot, ticket) if filled[key]],
    }


def default_text(snapshot, code_type, ticket_id, pj=""):
    """ "Default: T100  Translation (from the ticket's kind)", or "No default" """
    found = defaults(snapshot, ticket_id, pj)
    key = "pj" if code_type == PROJECT else "task"
    code = all_codes(snapshot).get(found[key])
    if not code:
        return "No default"
    return "Default: " + label(code) + " (from " + SOURCE_TEXT[found[key + "_from"]] + ")"


# The timesheet ----------------------------------------------------------------------------------


def round_half(ms):
    """Hours rounded to the nearest half hour; a quarter hour rounds up."""
    return int((ms + STEP_MS // 2) // STEP_MS) / 2


def hours_text(value):
    return ("%.1f" % value) if value else ""


def fill_codes(snapshot):
    """(PJCD id, 業務CD id) that fill worked days on the timesheet (D-117): General work's
    codes, when both are set and filling is on. None otherwise."""
    settings = snapshot.get("settings", {})
    library = all_codes(snapshot)
    pj, task = settings.get("generalPjCode", ""), settings.get("generalTaskCode", "")
    if settings.get("timesheetFill", True) and pj in library and task in library:
        return pj, task
    return None


def day_target(snapshot, day, now_ms, tracked_ms):
    """Hours a day books in all when General work fills it (D-117), or 0 when it is not filled.

    A day counts once it has begun and has clocked or tracked time. It books its scheduled
    hours (7.5 for 09:30-18:00 with an hour's break); a day marked as worked late (残業) books
    its clocked hours when they are longer, and a day without scheduled hours books its clocked
    hours. Leave, meetings and other work are rows of their own and take their time from it.
    """
    zone = snapshot["settings"]["timezone"]
    if WH.local_day(now_ms, zone) < day:
        return 0
    schedule = WH.schedule_of(snapshot)
    workday = WH.workday_of(snapshot, day)
    worked = WH.worked_ms(schedule, workday, zone, now_ms)
    if not worked and not tracked_ms:
        return 0
    scheduled = WH.scheduled_ms(WH.day_plan(schedule, day))
    if not scheduled or (workday and workday.get("late") and worked > scheduled):
        return round_half(worked)
    return round_half(scheduled)


def timesheet(snapshot, sunday, now_ms):
    """The week as a timesheet.

    {"week_start", "days": [{"date", "weekday"}], "rows": [{"pj", "task", "hours": [7 numbers],
    "total", "ms", "entries": [session ids], "fill"}], "day_totals", "total", "ms", "missing",
    "fill": [hours per day the fill row brought the day to, 0 where it did not]}. pj and task
    are code records or None; rows missing a code come last and are counted in missing. ms
    stays the time actually tracked.
    """
    zone = snapshot["settings"]["timezone"]
    library = all_codes(snapshot)
    days = [sunday + timedelta(days=n) for n in range(7)]
    bounds = [D.day_bounds(d.isoformat(), zone) for d in days]
    entries = weekly.entries_with_timer(snapshot, now_ms)
    fill = fill_codes(snapshot)
    rows = {}
    for entry in entries:
        if entry["end_at"] <= bounds[0][0] or entry["start_at"] >= bounds[-1][1]:
            continue
        pj, task = resolve(snapshot, entry)
        for index, (d0, d1) in enumerate(bounds):
            start, end = max(entry["start_at"], d0), min(entry["end_at"], d1)
            if end <= start:
                continue
            row = rows.setdefault(
                (pj, task),
                {
                    "pj": library.get(pj),
                    "task": library.get(task),
                    "ms_days": [0] * 7,
                    "entries": [],
                },
            )
            row["ms_days"][index] += end - start
            if entry["id"] not in row["entries"]:
                row["entries"].append(entry["id"])
    for row in rows.values():
        row["hours"] = [round_half(ms) for ms in row["ms_days"]]
        row["fill"] = False
    targets = [0] * 7
    if fill:
        # Time tracked on General work's own codes is part of the fill, not added to it.
        row = rows.setdefault(
            fill, {"pj": library[fill[0]], "task": library[fill[1]], "ms_days": [0] * 7, "entries": []}
        )
        row["fill"] = True
        row.setdefault("hours", [0] * 7)
        for index, day in enumerate(days):
            tracked = sum(r["ms_days"][index] for r in rows.values())
            targets[index] = day_target(snapshot, day, now_ms, tracked)
            if targets[index]:
                others = sum(r["hours"][index] for key, r in rows.items() if key != fill)
                row["hours"][index] = max(0, targets[index] - others)
        if not any(row["hours"]) and not row["entries"]:
            del rows[fill]
    result = []
    for row in rows.values():
        row["total"] = sum(row["hours"])
        row["ms"] = sum(row["ms_days"])
        result.append(row)
    result.sort(
        key=lambda r: (
            r["pj"] is None or r["task"] is None,
            (r["pj"] or {}).get("code", "~"),
            (r["task"] or {}).get("code", "~"),
        )
    )
    for number, row in enumerate(result, 1):
        row["number"] = number
    day_totals = [sum(r["hours"][i] for r in result) for i in range(7)]
    return {
        "week_start": sunday.isoformat(),
        "week_end": days[-1].isoformat(),
        "days": [{"date": d.isoformat(), "weekday": weekly.weekday(d, "ja")} for d in days],
        "rows": result,
        "day_totals": day_totals,
        "total": sum(day_totals),
        "ms": sum(r["ms"] for r in result),
        "missing": sum(1 for r in result if r["pj"] is None or r["task"] is None),
        "fill": targets,
    }


def row_cells(row):
    pj, task = row["pj"] or {}, row["task"] or {}
    return [
        pj.get("code", ""),
        pj.get("name", "コード未設定" if not pj else ""),
        task.get("code", ""),
        task.get("name", "コード未設定" if not task else ""),
    ]


def tsv(sheet):
    """The sheet as tab-separated text for pasting into a timesheet or Excel."""
    head = ["No", "PJCD", "PJ名", "業務CD", "業務内容"]
    head += [d["date"][5:].replace("-", "/") + "(" + d["weekday"] + ")" for d in sheet["days"]]
    lines = ["\t".join(head + ["合計時間"])]
    for row in sheet["rows"]:
        cells = [str(row["number"])] + row_cells(row)
        cells += [hours_text(h) for h in row["hours"]] + [hours_text(row["total"])]
        lines.append("\t".join(cells))
    lines.append(
        "\t".join(
            ["", "", "", "", "合計時間"]
            + [hours_text(h) for h in sheet["day_totals"]]
            + [hours_text(sheet["total"])]
        )
    )
    return "\n".join(lines)


def xlsx_sheet(sheet):
    """(name, rows, widths) for an Excel 工数 sheet; the header is its first row, so it can be
    frozen."""
    from .xlsx import Bold

    head = [Bold(x) for x in ("No", "PJCD", "PJ名", "業務CD", "業務内容")]
    head += [Bold(d["date"][5:].replace("-", "/") + "(" + d["weekday"] + ")") for d in sheet["days"]]
    rows = [head + [Bold("合計時間")]]
    for row in sheet["rows"]:
        rows.append([row["number"], *row_cells(row), *[h or "" for h in row["hours"]], row["total"]])
    rows.append(["", "", "", "", Bold("合計時間"), *[h or "" for h in sheet["day_totals"]], sheet["total"]])
    return ("工数 " + sheet["week_start"], rows, [5, 10, 36, 9, 24] + [9] * 7 + [10])


def explain(snapshot, entry):
    """Where a session's codes come from, for the Timesheet: "PJCD: the project · 業務CD: the
    session"."""
    library = all_codes(snapshot)
    found = defaults(
        snapshot, entry["ticket_id"], entry.get("pj_code", "") if entry.get("pj_code") in library else ""
    )
    parts = []
    for heading, key in (("PJCD", "pj"), ("業務CD", "task")):
        own = entry.get(key + "_code", "")
        if own in library:
            source = "the session"
        elif found[key]:
            source = SOURCE_TEXT[found[key + "_from"]]
        else:
            source = "not set"
        parts.append(heading + ": " + source)
    return " · ".join(parts)
