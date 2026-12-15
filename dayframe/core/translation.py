"""Translation jobs (D-096, D-130): the rules that route a new job and read its progress.

A job is a ticket of kind "translation" whose job fields live in the ticket's details (see
kinds.TICKET_KINDS). When a file comes in, DayFrame works out the direction from its text,
the document type (and so the workbench's starter kit and the ticket's checklist) from the
file, the translation project from the client's earlier jobs, and an estimate from the size
and the owner's past speed, with a free slot for the work before the deadline. The owner
confirms each of these. Pure Python: no Qt, no SQLite, no subprocesses.

The job's link to its document keeps the detail keys of the LocForge days (``locforge_project``,
``locforge_project_id``, ``locforge_document``): they are stored on synced tickets.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from pathlib import PurePath
from zoneinfo import ZoneInfo

from . import planning
from . import workhours as WH

KIND = "translation"
# Pictures and scans, which next-ocr reads (D-133); they have no text to sample beforehand.
SCANS = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
# File types the translation workbench reads (dayframe/translate/formats).
SUPPORTED = (
    ".xlsx", ".csv", ".tsv", ".json", ".txt", ".md", ".docx", ".pptx", ".pdf", ".html", ".htm",
    ".srt", ".vtt", ".po", ".xliff", ".xlf", ".odt", ".odp", ".ods", *SCANS,
)  # fmt: skip
# The old LocForge actor setting's rule, kept to check stored preferences.
LOCFORGE_ACTOR = re.compile(r"^(human|claude|system):[A-Za-z0-9_.@\-]{1,100}$")
FILTERS = (("open", "Open"), ("done", "Delivered"), ("all", "All"))
# Job fields the owner edits on the Translate page; the document link and counts are DayFrame's own.
EDITABLE = ("client", "direction", "document_type", "characters", "locforge_project")
DIRECTIONS = (("ja>en", "Japanese → English"), ("en>ja", "English → Japanese"))
DIRECTION_SHORT = {"ja>en": "JA→EN", "en>ja": "EN→JA"}
# (key, name, starter kit)
DOCUMENT_TYPES = (
    ("game_script", "Game script or dialogue", "game"),
    ("game_ui", "Game UI and system text", "game"),
    ("memo", "Memo, letter or e-mail", "business"),
    ("slides", "Presentation", "business"),
    ("manual", "Manual or guide", "business"),
    ("web", "Web page or FAQ", "business"),
    ("subtitles", "Subtitles", "business"),
    ("storyboard", "Storyboard, script page or comic", "game"),
    ("spreadsheet", "Spreadsheet or table", "business"),
    ("other", "Other document", "business"),
)
TYPE_NAMES = {key: name for key, name, _ in DOCUMENT_TYPES}
KITS = {key: kit for key, _, kit in DOCUMENT_TYPES}
EXTENSION_TYPES = {
    ".pptx": "slides",
    ".odp": "slides",
    ".srt": "subtitles",
    ".vtt": "subtitles",
    ".html": "web",
    ".htm": "web",
    ".docx": "manual",
    ".odt": "manual",
    ".pdf": "memo",
    ".txt": "memo",
    ".md": "memo",
    ".xlsx": "spreadsheet",
    ".ods": "spreadsheet",
    ".csv": "game_script",
    ".tsv": "game_script",
    ".json": "game_ui",
    ".po": "game_ui",
    ".xliff": "game_ui",
    ".xlf": "game_ui",
}
# Words in a file name that say more than its extension; checked in order.
NAME_HINTS = (
    (("字幕", "subtitle"), "subtitles"),
    (("コンテ", "storyboard", "story_board", "ストーリーボード", "漫画", "マンガ", "comic"), "storyboard"),
    (("faq", "web", "html", "ヘルプ"), "web"),
    (("slide", "deck", "presentation", "スライド", "プレゼン", "資料"), "slides"),
    (("manual", "guide", "handbook", "マニュアル", "手順", "ガイド"), "manual"),
    (("memo", "mail", "letter", "notice", "minutes", "メモ", "メール", "議事録", "通知", "お知らせ"), "memo"),
    (
        ("script", "scenario", "dialog", "dialogue", "scene", "シナリオ", "台本", "会話", "セリフ"),
        "game_script",
    ),
    (("_ui", "ui_", "menu", "system", "strings", "メニュー"), "game_ui"),
)
CHECKLISTS = {
    "game": (
        "Import and fill from memory, terms and rules",
        "Translate the remaining lines",
        "Check length limits, placeholders and tags",
        "Run QA and clear the errors",
        "Export and check the file",
        "Deliver",
    ),
    "business": (
        "Import and fill from memory, terms and rules",
        "Translate the remaining lines",
        "Check terms, names, numbers and dates",
        "Run QA and clear the errors",
        "Export and check the layout",
        "Deliver",
    ),
}
# Source characters per hour before the owner has finished jobs to learn from.
DEFAULT_SPEED = {"ja>en": 500, "en>ja": 1200}
SPEED_JOBS = 10
MIN_ESTIMATE = 15
MAX_BLOCK = 180
MIN_BLOCK = 30
SLOT_STEP = 15
DEFAULT_HOURS = {"start": "09:00", "end": "18:00", "breaks": [["12:00", "13:00"]]}

JAPANESE = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]")
LATIN = re.compile(r"[A-Za-z]")


def detect_direction(texts):
    """ja>en when the text is mostly Japanese, en>ja when mostly English, else ""."""
    japanese = latin = 0
    for text in texts:
        japanese += len(JAPANESE.findall(text or ""))
        latin += len(LATIN.findall(text or ""))
    if not japanese and not latin:
        return ""
    # A Japanese character carries about as much as a short English word.
    return "ja>en" if japanese * 3 >= latin else "en>ja"


def direction_from_language(language):
    return {"ja": "ja>en", "en": "en>ja"}.get((language or "").lower()[:2], "")


def source_characters(texts):
    return sum(len("".join((text or "").split())) for text in texts)


def guess_type(file_name):
    name = PurePath(file_name or "").name.casefold()
    for words, key in NAME_HINTS:
        if any(word in name for word in words):
            return key
    return EXTENSION_TYPES.get(PurePath(name).suffix, "other")


def kit(document_type):
    return KITS.get(document_type, "business")


def checklist(document_type):
    return [{"text": step, "done": False} for step in CHECKLISTS[kit(document_type)]]


def jobs(tickets):
    return [t for t in tickets if t.get("ticket_type") == KIND and not t.get("archived")]


def clients(tickets):
    names = {}
    for t in sorted(jobs(tickets), key=lambda t: t.get("created_at") or 0, reverse=True):
        client = (t.get("details") or {}).get("client", "").strip()
        if client and client.casefold() not in names:
            names[client.casefold()] = client
    return list(names.values())


def project_for_client(tickets, client):
    """The translation project of the client's latest job, or ""."""
    client = (client or "").strip().casefold()
    if not client:
        return ""
    for t in sorted(jobs(tickets), key=lambda t: t.get("created_at") or 0, reverse=True):
        details = t.get("details") or {}
        if details.get("client", "").strip().casefold() == client and details.get("locforge_project"):
            return details["locforge_project"]
    return ""


def speed(tickets, entries, direction):
    """Source characters per hour from the owner's latest finished jobs in this direction."""
    tracked = {}
    for e in entries:
        if e.get("ticket_id"):
            tracked[e["ticket_id"]] = tracked.get(e["ticket_id"], 0) + max(0, e["end_at"] - e["start_at"])
    done = [
        t
        for t in jobs(tickets)
        if t["status"] == "done"
        and (t.get("details") or {}).get("direction") == direction
        and (t.get("details") or {}).get("characters")
        and tracked.get(t["id"], 0) >= 10 * 60_000
    ]
    done.sort(key=lambda t: t.get("completed_at") or 0, reverse=True)
    done = done[:SPEED_JOBS]
    characters = sum(t["details"]["characters"] for t in done)
    hours = sum(tracked[t["id"]] for t in done) / 3_600_000
    if hours < 1:
        return DEFAULT_SPEED.get(direction, 600), False
    return max(50, round(characters / hours)), True


def estimate(characters, direction, tickets=(), entries=()):
    """Minutes for a job, rounded up to a quarter hour; returns (minutes, learned)."""
    per_hour, learned = speed(tickets, entries, direction)
    minutes = math.ceil(max(0, characters) / per_hour * 60 / SLOT_STEP) * SLOT_STEP
    return max(MIN_ESTIMATE, minutes), learned


def _minutes(clock):
    return int(clock[:2]) * 60 + int(clock[3:])


def _clock(minutes):
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def _gaps(snapshot, schedule, day, now, today, taken=()):
    """Free (start, end) minutes in a day's work hours, in order."""
    if schedule and schedule.get("enabled"):
        plan = WH.day_plan(schedule, day)
    else:
        plan = DEFAULT_HOURS if day.weekday() < 5 else None
    if not plan:
        return []
    busy = [(_minutes(a), _minutes(b)) for a, b in plan.get("breaks", [])]
    for item in planning.items_between(snapshot, day, day):
        if item["all_day"] or item["kind"] == "deadline" or not item["start_time"]:
            continue
        start = _minutes(item["start_time"]) if item["date"] == day.isoformat() else 0
        end = _minutes(item["end_time"]) if item["end_date"] == day.isoformat() else 24 * 60
        busy.append((start, end))
    busy += [(start, end) for when, start, end in taken if when == day.isoformat()]
    cursor = _minutes(plan["start"])
    if day == today:
        cursor = max(cursor, math.ceil((now.hour * 60 + now.minute) / SLOT_STEP) * SLOT_STEP)
    end_of_day = _minutes(plan["end"])
    gaps = []
    for start, end in sorted(busy) + [(end_of_day, end_of_day)]:
        if min(start, end_of_day) > cursor:
            gaps.append((cursor, min(start, end_of_day)))
        cursor = max(cursor, end)
        if cursor >= end_of_day:
            break
    return gaps


def free_slot(snapshot, due_date, minutes, zone, now_ms, today=None, taken=()):
    """A free stretch for the work on or before the deadline, as (date, start, end), or None.

    It keeps to work hours (09:00–18:00 on weekdays without them), avoids breaks, timed events,
    work blocks and the (date, start minute, end minute) stretches in taken, and is at most
    three hours. The first gap that fits the whole block wins; failing that, the first one of
    at least half an hour.
    """
    now = datetime.fromtimestamp(now_ms / 1000, ZoneInfo(zone))
    today = today or now.date()
    last = date.fromisoformat(due_date) if due_date else today + timedelta(days=14)
    want = max(MIN_BLOCK, min(MAX_BLOCK, minutes))
    schedule = WH.schedule_of(snapshot)
    days = []
    day = today
    while day <= last:
        days.append((day, _gaps(snapshot, schedule, day, now, today, taken)))
        day += timedelta(days=1)
    for needed in (want, MIN_BLOCK):
        for day, gaps in days:
            for start, end in gaps:
                if end - start >= needed:
                    length = min(want, end - start)
                    length -= length % SLOT_STEP
                    return day.isoformat(), _clock(start), _clock(start + length)
    return None


def progress(details):
    """Approved share of the job's lines, 0–100, or None before it was imported."""
    total = (details or {}).get("segments")
    if not total:
        return None
    return round(100 * min(total, (details or {}).get("approved", 0)) / total)


def state(job):
    """A short word for where a job stands."""
    details = job.get("details") or {}
    if job["status"] == "done":
        return "Delivered"
    if details.get("reimport"):
        return "Import again"
    if not details.get("locforge_document"):
        return "Not imported"
    total = details.get("segments") or 0
    if total and details.get("approved", 0) >= total:
        return "Ready to export"
    if total and details.get("translated", 0) >= total:
        return "Reviewing"
    return "Translating"


def describe(record, today):
    details = record.get("details") or {}
    parts = [DIRECTION_SHORT.get(details.get("direction"), "")]
    if details.get("client"):
        parts.append(details["client"])
    done = progress(details)
    if done is not None:
        parts.append("%d%% approved" % done)
    elif not details.get("locforge_document"):
        parts.append("not imported yet")
    return " · ".join(p for p in parts if p)


def safe_project_name(client, title=""):
    """A translation project name for a new client."""
    name = " ".join((client or title or "Translation").split())
    return name[:80]


def plan_slots(snapshot, due_date, estimates, zone, now_ms, today=None):
    """One free slot per job (or None), each avoiding the ones before it."""
    taken, slots = [], []
    for minutes in estimates:
        slot = free_slot(snapshot, due_date, minutes, zone, now_ms, today, taken)
        slots.append(slot)
        if slot:
            taken.append((slot[0], _minutes(slot[1]), _minutes(slot[2])))
    return slots


def unique_name(name, taken, day):
    """name, or name with the date (and a number) added when another document has it."""
    used = {t.casefold() for t in taken}
    if name.casefold() not in used:
        return name
    path = PurePath(name)
    for number in range(1, 100):
        candidate = "%s (%s%s)%s" % (path.stem, day, "" if number == 1 else " " + str(number), path.suffix)
        if candidate.casefold() not in used:
            return candidate
    raise ValueError("The project already has too many documents called " + name + ".")


def visible(tickets, which, today=""):
    """Jobs for the page's filter: open ones by deadline (none last), delivered ones newest first."""
    result = jobs(tickets)
    if which == "open":
        result = [t for t in result if t["status"] != "done"]
        return sorted(result, key=lambda t: (not t["due_date"], t["due_date"], t.get("created_at") or 0))
    if which == "done":
        result = [t for t in result if t["status"] == "done"]
    return sorted(result, key=lambda t: t.get("completed_at") or t.get("created_at") or 0, reverse=True)


def source_file(files, ticket_id):
    """The job's newest source file, else its newest file with text the workbench reads, else its
    newest picture (reference pictures are often attached beside the file to translate), or None."""
    own = [
        f for f in files if f["owner_kind"] == "ticket" and f["owner_id"] == ticket_id and not f["archived"]
    ]
    own.sort(key=lambda f: f.get("created_at") or 0, reverse=True)
    for wanted in (
        lambda f: f["role"] == "source",
        lambda f: PurePath(f["name"]).suffix.lower() in SUPPORTED
        and PurePath(f["name"]).suffix.lower() not in SCANS,
        lambda f: PurePath(f["name"]).suffix.lower() in SCANS,
    ):
        found = next((f for f in own if wanted(f)), None)
        if found:
            return found
    return None


def linked_documents(tickets, except_id=""):
    """Workbench document ids that jobs other than except_id use."""
    return {
        (t.get("details") or {}).get("locforge_document")
        for t in jobs(tickets)
        if t["id"] != except_id and (t.get("details") or {}).get("locforge_document")
    }


def deliver_steps(checklist_items):
    """The checklist with every step done, for Mark delivered."""
    return [{"text": item["text"], "done": True} for item in checklist_items or []]


def tick_step(checklist_items, prefix):
    """The checklist with the first step that starts with prefix done, or None if none does."""
    items = [dict(item) for item in checklist_items or []]
    for item in items:
        if item["text"].startswith(prefix) and not item["done"]:
            item["done"] = True
            return items
    return None


def duration(minutes):
    minutes = int(minutes or 0)
    if minutes < 60:
        return "%dm" % minutes
    return "%dh%s" % (minutes // 60, " %02dm" % (minutes % 60) if minutes % 60 else "")
