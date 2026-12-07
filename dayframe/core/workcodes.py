"""Work codes for the company timesheet (D-098): PJCD project codes and 業務CD task codes.

The library holds both kinds as `workcode` records. Every session is booked to one PJCD and
one 業務CD: its own codes when it has them, else its ticket's 業務CD, else the work type of
the ticket's kind (a Translation ticket books Translation), else its project's default
業務CD; the PJCD comes from the session, else its project. A work type has a development
code (B, 開発) and an other code (9, なし); the variant follows the PJCD's classification.

`timesheet()` lays a Sunday-first week out like the company sheet: one row per PJCD + 業務CD
pair, each day's time rounded to the nearest half hour, and the totals. Pure Python.
"""

from __future__ import annotations

from datetime import timedelta

from . import domain as D
from . import weekly

PROJECT, TASK = D.WORK_CODE_TYPES
VARIANTS = (("dev", "開発 · development (B)"), ("other", "なし · other (9)"), ("", "Either"))
VARIANT_SHORT = {"dev": "開発", "other": "なし", "": ""}
# Ticket kinds whose work type is known (kinds.TICKET_KINDS).
KIND_WORK = {"translation": "Translation"}
STEP_MS = 30 * 60_000
HEADINGS = {
    PROJECT: ("PJCD", "PJ名"),
    TASK: ("業務CD", "業務内容"),
}

# The codes the owner gave when the library was set up (D-098). Japanese names come from the
# company's sheet where they were known; the others carry the English work type until the
# owner corrects them. Seed records have fixed ids, so two devices that both seed agree.
SEED_TASKS = (
    # work type, development code, other code, name, note, pinned
    (
        "Translation",
        "669B",
        "6699",
        "Translation",
        "Translating Japanese/English documents, scripts, presentations",
        1,
    ),
    ("Meetings", "653B", "6539", "Meetings", "Internal and external meetings", 1),
    (
        "Document preparation",
        "659B",
        "6599",
        "Document preparation",
        "Creating presentations, reports, schedules",
        1,
    ),
    (
        "Project coordination",
        "663B",
        "6639",
        "Project coordination",
        "Tracking progress, coordinating tasks, project management",
        1,
    ),
    ("Business trips", "693B", "6939", "移動・出張", "Business travel and related activities", 1),
    ("Supervision/review", "675B", "6759", "Supervision/review", "Formal supervision of licensed content", 0),
    ("Marketing", "677B", "6779", "Marketing", "Promotional materials and marketing activities", 0),
    ("Evaluation and analysis", "671B", "6719", "評価・分析", "Evaluation and analysis", 0),
    ("Market research", "673B", "6739", "市場調査", "Market research", 0),
)
SEED_SINGLE = (
    # code, variant, work type, name, note, pinned
    ("6999", "", "Miscellaneous", "Miscellaneous", "Administrative tasks not covered elsewhere", 1),
    ("6649", "other", "Management", "管理業務", "Management across multiple projects", 0),
    ("6959", "other", "Training", "社外研修・社内研修", "Internal and external training", 0),
    ("6119", "", "Leave", "有給", "Paid leave", 0),
    ("6139", "", "Leave", "特休", "Special leave", 0),
    ("6159", "", "Leave", "振休", "Compensatory leave", 0),
    ("6189", "", "Leave", "時間休／半休", "Hourly or half-day leave", 0),
)
SEED_PROJECTS = (
    # code, variant, name, note
    (
        "1908",
        "other",
        "開発以外（営業、広報、契約、面接、教育、レイアウト変更、…）",
        "Not development. The full name is cut off in the screenshot; correct it from the company sheet.",
    ),
    ("3860202", "dev", "第一：CITRUS［マルチPF］", "CITRUS, treated as development work"),
)


def seed_id(code_type, code):
    return "seed-" + code_type + "-" + code


def seed_records():
    records = []
    for code, variant, name, note in SEED_PROJECTS:
        records.append(
            {
                "id": seed_id(PROJECT, code),
                "code_type": PROJECT,
                "code": code,
                "name": name,
                "note": note,
                "variant": variant,
                "pinned": 1,
            }
        )
    for work, dev, other, name, note, pinned in SEED_TASKS:
        for code, variant in ((dev, "dev"), (other, "other")):
            records.append(
                {
                    "id": seed_id(TASK, code),
                    "code_type": TASK,
                    "code": code,
                    "name": name,
                    "note": note,
                    "variant": variant,
                    "work_type": work,
                    "pinned": pinned,
                }
            )
    for code, variant, work, name, note, pinned in SEED_SINGLE:
        records.append(
            {
                "id": seed_id(TASK, code),
                "code_type": TASK,
                "code": code,
                "name": name,
                "note": note,
                "variant": variant,
                "work_type": work,
                "pinned": pinned,
            }
        )
    return records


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
    project = next((p for p in snapshot["project"] if p["id"] == ticket["project_id"]), {})
    if project.get("pj_code") in library:
        result.update(pj=project["pj_code"], pj_from="project")
    if ticket.get("task_code") in library:
        result.update(task=ticket["task_code"], task_from="ticket")
    else:
        result.update(ticket_default(snapshot, ticket, pj or result["pj"]))
    return result


def ticket_default(snapshot, ticket, pj=""):
    """{"task", "task_from"}: the 業務CD a ticket books when it has none of its own, from its
    kind's work type (in the variant of the PJCD booked) or else its project's default."""
    library = all_codes(snapshot)
    project = next((p for p in snapshot["project"] if p["id"] == ticket.get("project_id")), {})
    pj = pj or (project.get("pj_code") if project.get("pj_code") in library else "")
    if ticket.get("ticket_type") in KIND_WORK:
        match = for_work(snapshot, KIND_WORK[ticket["ticket_type"]], library[pj]["variant"] if pj else "")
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
    "kind": "the ticket's kind",
    "project": "the project",
    "general": "General work's defaults",
}


def default_text(snapshot, code_type, ticket_id, pj=""):
    """ "Default: 669B  Translation (from the ticket's kind)", or "No default" """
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


def timesheet(snapshot, sunday, now_ms):
    """The week as the company sheet wants it.

    {"week_start", "days": [{"date", "weekday"}], "rows": [{"pj", "task", "hours": [7 numbers],
    "total", "ms", "entries": [session ids]}], "day_totals", "total", "ms", "missing"}. pj and
    task are code records or None; rows missing a code come last and are counted in missing.
    """
    zone = snapshot["settings"]["timezone"]
    library = all_codes(snapshot)
    days = [sunday + timedelta(days=n) for n in range(7)]
    bounds = [D.day_bounds(d.isoformat(), zone) for d in days]
    entries = weekly.entries_with_timer(snapshot, now_ms)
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
    result = []
    for row in rows.values():
        row["hours"] = [round_half(ms) for ms in row["ms_days"]]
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
    """The sheet as tab-separated text for pasting into the company sheet or Excel."""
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
