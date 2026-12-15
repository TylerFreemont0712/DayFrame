"""Shared validation, calendar math, and password compatibility."""

from __future__ import annotations
import copy
import hashlib
import hmac
import json
import math
import secrets
from datetime import date, datetime, time, timedelta, timezone
from importlib.resources import files
from zoneinfo import ZoneInfo

from . import workhours

DEFINITIONS = json.loads(
    files("dayframe.data").joinpath("schema_definitions.json").read_text(encoding="utf-8")
)
STATUSES = ("inbox", "ready", "doing", "review", "done")
# Keep stored IDs stable so existing tickets and sync history retain their stage.
STATUS_NAMES = dict(zip(STATUSES, ("Not Started", "In Progress", "Processed", "Review", "Complete")))
PRIORITIES = ("low", "medium", "high", "urgent")
# Work events are tickets of this kind (D-110); birthdays, trips, holidays, personal plans and
# routines stay plain calendar entries.
EVENT_TICKET = "event"
TICKET_EVENT_TYPES = ("meeting", "appointment", "work", "event")
# The project event tickets go to unless another is chosen. A fixed id lets two devices that
# both create it end up with one project.
CALENDAR_PROJECT = "calendar"
# A Meeting ticket carries this label, so a label code for meetings books its time (D-106).
MEETING_LABEL = "Meeting"
# Recorded in an event's details when its ticket completed itself at the event's end.
EVENT_ENDED = "ticket_completed_for"
PROVIDERS = ("git", "svn")
# A stored diff travels as a JSON string inside one sync operation, next to its previous
# version as the merge base. Keeping the encoded size at 200 KB keeps both under the hub's
# 500 KB operation limit.
MAX_DIFF_BYTES = 200_000
# Screenshots are stored base64-encoded; 300 KB of text keeps one under the same sync limit.
MAX_ATTACHMENT_CHARS = 300_000
MEDIA_TYPES = ("image/png", "image/jpeg")
BASE64 = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
# Files of any type are stored in parts. 222,000 bytes encode to 296,000 base64 characters,
# which keeps one part, like one screenshot, inside a single sync operation.
FILE_PART_BYTES = 222_000
MAX_FILE_BYTES = 400 * 1024 * 1024
FILE_OWNERS = ("ticket", "event", "receipt", "note")
# Receipts (D-091) stay on the device that holds them: the record and its files are device-only.
RECEIPT_STATES = ("to_submit", "submitted", "reimbursed")
RECEIPT_LINKS = ("", "ticket", "event", "project")
# Section colors are names; each theme decides the shade.
SECTION_COLORS = ("", "red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "grey")
# Work codes (D-098): a PJCD names the company project, a 業務CD the kind of work. A code is
# for development work (開発, B), other work (なし, 9) or either ("").
WORK_CODE_TYPES = ("project", "task")
WORK_CODE_VARIANTS = ("dev", "other", "")
MAX_WORK_CODE = 20
# blocked_by: the ticket's own dependencies; blocks: tickets that depend on it;
# related: symmetric ticket_relations records that never block.
LINK_KINDS = ("blocked_by", "blocks", "related")
FILE_ROLES = ("source", "reference", "glossary", "output", "delivered", "receipt", "other")
# Device-only parts use their own id space, so content shared with a synced file can never
# make a device-only file reach the hub, or the other way round.
LOCAL_PART_PREFIX = "local:"
HEX = set("0123456789abcdef")
MAX_DETAILS_CHARS = 20_000
MAX_REMINDERS = 5
MAX_REMINDER_MINUTES = 60 * 24 * 60
# Kinds the snapshot carries; file parts hold file content and are read on demand.
SNAPSHOT_KINDS = tuple(kind for kind, d in DEFINITIONS.items() if d.get("snapshot", True))
# Work hours add enabled, auto_stop (schedule), late and auto_out (a work day).
SWITCH_FIELDS = (
    "archived",
    "pinned",
    "major",
    "manual",
    "paused",
    "placed",
    "device_only",
    "enabled",
    "auto_stop",
    "late",
    "auto_out",
    "private",
    "inbox",
)


def diff_size(value):
    return len(json.dumps(value))


def part_id(sha256, index, device_only=False):
    return (LOCAL_PART_PREFIX if device_only else "") + sha256 + ":" + str(index)


def safe_file_name(value):
    """A file name without folders or characters that Windows or Linux refuse."""
    name = text(value, 255, True).replace("\\", "/").split("/")[-1]
    name = "".join("_" if c in '<>:"|?*' or ord(c) < 32 else c for c in name).strip(" .")
    if not name:
        raise ValueError("Choose a file with a name.")
    return name


NUMBER_FIELDS = (
    "estimate_min",
    "x",
    "y",
    "start_at",
    "end_at",
    "session_ms",
    "sort_order",
    "updated_at",
    "created_at",
    "completed_at",
    "edited_at",
    "size",
    "width",
    "height",
    "parts",
    "amount",
    "idx",
    "warn_minutes",
    "deleted_at",
    "at",
)


def github_name(value):
    """'owner/name' for a GitHub repository, or '' when unset."""
    if not value:
        return ""
    parts = value.split("/")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
    if len(parts) != 2 or not all(parts) or any(set(part) - allowed for part in parts):
        raise ValueError("Use owner/name for the GitHub repository.")
    return value


def parked_event(ticket):
    """An event ticket that is Not Started or Complete. It stays off Home's task lists and the
    Current view until someone works on it (D-110); the Projects tab shows it like any ticket
    (D-112)."""
    return ticket.get("ticket_type") == EVENT_TICKET and ticket.get("status") in ("inbox", "done")


def text(value, maximum=500, required=False):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError("Please enter valid text" + (" (required)." if required else "."))
    return value.strip()


def calendar_date(value):
    if not value:
        return ""
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Invalid calendar date.")
    return value


def day_key(zone="Asia/Tokyo", timestamp=None):
    dt = (
        datetime.now(timezone.utc)
        if timestamp is None
        else datetime.fromtimestamp(timestamp / 1000, timezone.utc)
    )
    return dt.astimezone(ZoneInfo(zone)).date().isoformat()


def day_bounds(day, zone):
    d = date.fromisoformat(day)
    tz = ZoneInfo(zone)
    return tuple(
        int(datetime.combine(x, time.min, tz).timestamp() * 1000) for x in (d, d + timedelta(days=1))
    )


def days_until(target, today):
    return (date.fromisoformat(target) - date.fromisoformat(today)).days


def duration(ms):
    seconds = max(0, int(ms // 1000))
    return f"{seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def short_time(ms):
    minutes = max(0, round(ms / 60000))
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


def hash_password(password, salt=None):
    if not isinstance(password, str) or len(password) > 128:
        raise ValueError("Use a password of 128 characters or fewer.")
    salt = salt or secrets.token_hex(16)
    # The earlier Node version used the hexadecimal salt string as UTF-8.
    digest = hashlib.scrypt(
        password.encode(), salt=salt.encode(), n=131072, r=8, p=1, dklen=32, maxmem=256 * 1024 * 1024
    )
    return salt, digest.hex()


def verify_password(password, row):
    try:
        return hmac.compare_digest(hash_password(password, row["salt"])[1], row["password_hash"])
    except (ValueError, TypeError):
        return False


def changes(base, next_record):
    return {k: v for k, v in next_record.items() if (base or {}).get(k) != v}


def merge_fields(base, patch, remote):
    result, conflicts = copy.deepcopy(remote), []
    for key, value in patch.items():
        if key == "details" and all(
            isinstance(x, dict) for x in (value, base.get(key, {}), remote.get(key, {}))
        ):
            merged, clash = _merge_details(base.get(key, {}), value, remote.get(key, {}))
            if clash:
                conflicts.append(key)
            else:
                result[key] = merged
        elif remote.get(key) != base.get(key) and remote.get(key) != value:
            conflicts.append(key)
        else:
            result[key] = value
    return result, conflicts


def _merge_details(base, local, remote):
    """Merge type-specific details key by key, so edits to different keys never conflict."""
    merged, clash = copy.deepcopy(remote), False
    for key in set(base) | set(local):
        if base.get(key) == local.get(key):
            continue
        if remote.get(key) != base.get(key) and remote.get(key) != local.get(key):
            clash = True
        elif key in local:
            merged[key] = copy.deepcopy(local[key])
        else:
            merged.pop(key, None)
    return merged, clash


def rule_matches(section, ticket):
    field, value = section.get("rule_field"), section.get("rule_value")
    if not field or not value:
        return False
    return value in ticket.get("labels", []) if field == "label" else ticket.get(field) == value


def assert_acyclic(tickets, ticket_id, dependencies):
    graph = {t["id"]: t.get("dependencies", []) for t in tickets}
    graph[ticket_id] = dependencies

    def visit(node, path):
        if node in path:
            raise ValueError("That dependency creates a cycle.")
        for child in graph.get(node, []):
            visit(child, path | {node})

    visit(ticket_id, set())


def _reach(graph, start):
    found, stack = set(), list(graph.get(start, ()))
    while stack:
        node = stack.pop()
        if node not in found:
            found.add(node)
            stack.extend(graph.get(node, ()))
    return found


def prerequisites(tickets, ticket_id):
    """Every ticket that ticket_id waits on, directly or through others."""
    return _reach({t["id"]: t.get("dependencies", []) for t in tickets}, ticket_id)


def dependents(tickets, ticket_id):
    """Every ticket that waits on ticket_id, directly or through others."""
    graph = {}
    for t in tickets:
        for dep in t.get("dependencies", []):
            graph.setdefault(dep, []).append(t["id"])
    return _reach(graph, ticket_id)


def ticket_links(tickets, relations, ticket_id, kind):
    """The ticket's blockers (blocked_by), the tickets it blocks, or its related tickets."""
    if kind == "blocked_by":
        ticket = next((t for t in tickets if t["id"] == ticket_id), None)
        return list(ticket["dependencies"]) if ticket else []
    if kind == "blocks":
        return [t["id"] for t in tickets if ticket_id in t.get("dependencies", [])]
    related = []
    for r in relations:
        if not r["archived"] and ticket_id in (r["ticket_id"], r["other_id"]):
            related.append(r["other_id"] if r["ticket_id"] == ticket_id else r["ticket_id"])
    return list(dict.fromkeys(related))


REFERENCE_KINDS = ("path", "note", "url")
MAX_REFERENCES = 50


def references(value):
    """A ticket's references (D-107): [{"kind", "target", "title"}] where kind is "path" (a file
    or folder on disk, opened in place, never copied), "note" (a note's path in the vault) or
    "url" (a web link)."""
    if not isinstance(value, list) or len(value) > MAX_REFERENCES:
        raise ValueError("A ticket keeps at most %d references." % MAX_REFERENCES)
    for item in value:
        if not isinstance(item, dict) or set(item) - {"kind", "target", "title"}:
            raise ValueError("Invalid reference.")
        if item.get("kind") not in REFERENCE_KINDS:
            raise ValueError("A reference is a file or folder, a note or a web link.")
        target = text(item.get("target"), 2000, True)
        text(item.get("title", ""), 200)
        if item["kind"] == "url" and not (
            target.lower().startswith(("http://", "https://")) and " " not in target
        ):
            raise ValueError("A web link starts with http:// or https://.")


def blocking_summary(blockers):
    """Card text for a ticket's blockers: empty when none is open, "Blocked" for a single
    blocker, "Blocked · 2 of 5 open" when there are several."""
    waiting = sum(1 for b in blockers if b["status"] != "done")
    if not waiting:
        return ""
    return "Blocked" if len(blockers) == 1 else "Blocked · %d of %d open" % (waiting, len(blockers))


# The Kanban Complete lane keeps a day of finished tickets in view and folds older ones away.
RECENT_DONE_MS = 24 * 3600 * 1000


def recently_done(ticket, now_ms):
    """True for a ticket finished within the last day (so also any finished today)."""
    return ticket.get("status") == "done" and ticket.get("completed_at", 0) > now_ms - RECENT_DONE_MS


def blockers_text(blockers, key):
    """Tooltip lines naming every blocker; finished ones are ticked."""
    if not blockers:
        return ""
    waiting = sum(1 for b in blockers if b["status"] != "done")
    lines = [("✓ " if b["status"] == "done" else "• ") + key(b) + "  " + b["title"] for b in blockers]
    return "Blockers: %d of %d open\n" % (waiting, len(blockers)) + "\n".join(lines)


def link_conflicts(tickets, ticket_id, kind):
    """Tickets that cannot be added as this kind of link because it would close a cycle."""
    if kind == "blocked_by":
        return dependents(tickets, ticket_id)
    if kind == "blocks":
        return prerequisites(tickets, ticket_id)
    return set()


def validate(kind, data):
    if kind not in DEFINITIONS or not isinstance(data, dict):
        raise ValueError("Unknown record type.")
    definition = DEFINITIONS[kind]
    for key, value in data.items():
        if key not in definition["fields"]:
            raise ValueError("Unknown field: " + key)
        if key in NUMBER_FIELDS:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0 <= value <= 1e15
            ):
                raise ValueError("Invalid numeric field: " + key)
        elif key in SWITCH_FIELDS:
            if value not in (0, 1):
                raise ValueError("Invalid switch field.")
        elif key in ("labels", "dependencies", "checklist", "predecessor_ids", "tags"):
            if not isinstance(value, list) or len(value) > 200:
                raise ValueError("Invalid item list.")
            for item in value:
                if key == "checklist":
                    if not isinstance(item, dict) or not isinstance(item.get("done"), bool):
                        raise ValueError("Invalid checklist.")
                    text(item.get("text"), 1000, True)
                else:
                    text(item, 100, True)
        elif key == "details":
            details(value)
        elif key == "reminders":
            reminders(value)
        elif key == "refs":
            references(value)
        elif key == "children":
            template_children(value)
        elif key == "days":
            workhours.check_days(value)
        elif key == "spans":
            workhours.check_spans(value)
        elif key == "data" and kind == "file_part":
            if not isinstance(value, str) or len(value) > MAX_ATTACHMENT_CHARS or set(value) - BASE64:
                raise ValueError("Invalid file part.")
        elif key == "data":
            if not isinstance(value, str) or len(value) > MAX_ATTACHMENT_CHARS or set(value) - BASE64:
                raise ValueError("This image is too large to store and sync (limit about 220 KB).")
        elif key == "diff":
            if not isinstance(value, str) or diff_size(value) > MAX_DIFF_BYTES:
                raise ValueError("This diff is too large to store and sync (limit about 200 KB).")
        else:
            text(
                value,
                100000 if key in ("body", "description", "summary") else 10000 if key == "notes" else 500,
            )
    if "status" in data and data["status"] not in STATUSES:
        raise ValueError("Invalid status.")
    if "priority" in data and data["priority"] not in PRIORITIES:
        raise ValueError("Invalid priority.")
    for key in ("date", "end_date", "due_date", "submitted_on", "week_start"):
        if key in data:
            calendar_date(data[key])
    if data.get("rule_field") and data["rule_field"] not in ("label", "component", "milestone"):
        raise ValueError("Invalid grouping field.")
    if kind == "entry" and data.get("end_at", 0) < data.get("start_at", 0):
        raise ValueError("End must follow start.")
    if kind == "event":
        if "date" in data and not data["date"]:
            raise ValueError("Choose an event date.")
        if data.get("end_date") and data.get("date") and data["end_date"] < data["date"]:
            raise ValueError("End date must be on or after the start date.")
        for key in ("start_time", "end_time"):
            if data.get(key):
                if len(data[key]) != 5:
                    raise ValueError("Use HH:mm for event times.")
                time.fromisoformat(data[key])
        if "start_time" in data and "end_time" in data and bool(data["start_time"]) != bool(data["end_time"]):
            raise ValueError("Set both event times, or make it all day.")
        if (
            data.get("start_time")
            and data.get("end_time")
            and data.get("end_date", "") <= data.get("date", "")
            and data["end_time"] <= data["start_time"]
        ):
            raise ValueError("Event must end after it starts.")
        if "recurrence" in data and data["recurrence"] not in ("", "yearly"):
            raise ValueError("Choose no repeat or a yearly repeat.")
        if data.get("color") and (
            len(data["color"]) != 7
            or data["color"][0] != "#"
            or any(c not in "0123456789abcdefABCDEF" for c in data["color"][1:])
        ):
            raise ValueError("Choose a valid event color.")
    if kind == "block":
        if "ticket_id" in data:
            text(data["ticket_id"], 120, True)
        if "date" in data and not calendar_date(data["date"]):
            raise ValueError("Choose a date for the work block.")
        for key in ("start_time", "end_time"):
            if key in data:
                if not isinstance(data[key], str) or len(data[key]) != 5:
                    raise ValueError("Use HH:mm for work block times.")
                time.fromisoformat(data[key])
        if "start_time" in data and "end_time" in data and data["end_time"] <= data["start_time"]:
            raise ValueError("Work block must end after it starts.")
    if kind == "attachment" and "media_type" in data and data["media_type"] not in MEDIA_TYPES:
        raise ValueError("Attach a PNG or JPEG image.")
    for key in ("event_type", "ticket_type"):
        # Types are open-ended so a newer device can add one without a hub update; views
        # treat an unknown type as a plain event or task.
        if key in data and not type_name(data[key]):
            raise ValueError("Invalid type.")
    if kind == "file":
        if "name" in data and safe_file_name(data["name"]) != data["name"]:
            raise ValueError("Invalid file name.")
        if "owner_kind" in data and data["owner_kind"] not in FILE_OWNERS:
            raise ValueError("Files belong to a ticket or an event.")
        if "role" in data and data["role"] not in FILE_ROLES:
            raise ValueError("Invalid file role.")
        if "media_type" in data and not media_type(data["media_type"]):
            raise ValueError("Invalid file type.")
        if "size" in data and data["size"] > MAX_FILE_BYTES:
            raise ValueError(f"This file is larger than the {MAX_FILE_BYTES // (1024 * 1024)} MB limit.")
        if "owner_id" in data:
            text(data["owner_id"], 120, True)
    if kind == "receipt":
        if "device_only" in data and data["device_only"] != 1:
            raise ValueError("Receipts are kept on this device only.")
        if "state" in data and data["state"] not in RECEIPT_STATES:
            raise ValueError("Invalid receipt status.")
        if "link_kind" in data and data["link_kind"] not in RECEIPT_LINKS:
            raise ValueError("Link a receipt to a ticket, an event or a project.")
        if data.get("invoice_number") and not invoice_number(data["invoice_number"]):
            raise ValueError("An invoice registration number is T followed by 13 digits.")
    if kind == "schedule":
        if "hard_stop" in data and not workhours.clock(data["hard_stop"]):
            raise ValueError("The hard stop must be a time such as 22:00.")
        workhours.check_schedule(data)
    if kind == "workday":
        if "date" in data and not data["date"]:
            raise ValueError("A work day needs its date.")
    if kind == "workcode":
        if "code_type" in data and data["code_type"] not in WORK_CODE_TYPES:
            raise ValueError("A work code is a PJCD or a 業務CD.")
        if "code" in data and (
            not isinstance(data["code"], str)
            or not data["code"].strip()
            or data["code"] != data["code"].strip()
            or len(data["code"]) > MAX_WORK_CODE
        ):
            raise ValueError("Enter the code, up to %d characters, without spaces around it." % MAX_WORK_CODE)
        if "name" in data:
            text(data["name"], 500, True)
        if "variant" in data and data["variant"] not in WORK_CODE_VARIANTS:
            raise ValueError("Choose 開発, なし or either.")
        if "labels" in data:
            # The labels whose tickets book this code (D-106).
            if not isinstance(data["labels"], list) or len(data["labels"]) > 20:
                raise ValueError("A work code names at most 20 labels.")
            for name in data["labels"]:
                text(name, 60, True)
    for key in ("pj_code", "task_code"):
        if key in data:
            text(data[key], 120)
    if kind == "workweek" and data.get("week_start"):
        if date.fromisoformat(data["week_start"]).weekday() != 6:
            raise ValueError("A week starts on a Sunday.")
    if kind == "section" and "color" in data and data["color"] not in SECTION_COLORS:
        raise ValueError("Choose one of the section colors.")
    if kind in ("file", "file_part") and "sha256" in data and not sha256_hex(data["sha256"]):
        raise ValueError("Invalid file hash.")
    if kind == "relation":
        for key in ("ticket_id", "other_id"):
            if key in data:
                text(data[key], 120, True)
        if data.get("ticket_id") and data.get("ticket_id") == data.get("other_id"):
            raise ValueError("A ticket cannot be related to itself.")
    if kind == "post" and "body" in data:
        text(data["body"], 100000, True)
    if kind == "note":
        note_fields(data)
    if kind == "activity" and "field" in data and data["field"] not in ACTIVITY_FIELDS:
        raise ValueError("Invalid change log field.")
    if "provider" in data and data["provider"] not in PROVIDERS:
        raise ValueError("Choose Git or Subversion.")
    if "github_repo" in data:
        github_name(data["github_repo"])
    if kind in ("project", "ticket", "event", "note", "section", "repo", "changeset", "template", "file"):
        title_key = "name" if kind in ("project", "section", "repo", "template", "file") else "title"
        if title_key in data:
            text(data[title_key], 500, True)
    return data


def invoice_number(value):
    """The shape of a qualified invoice registration number (T and 13 digits); no check digit."""
    return (
        isinstance(value, str)
        and len(value) == 14
        and value[0] == "T"
        and value[1:].isascii()
        and value[1:].isdigit()
    )


def type_name(value):
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789_-")
    return isinstance(value, str) and 0 < len(value) <= 40 and not set(value) - allowed


def media_type(value):
    if not isinstance(value, str) or len(value) > 120 or value.count("/") != 1:
        return False
    return all(part and part.isprintable() and " " not in part for part in value.split("/"))


def sha256_hex(value):
    return isinstance(value, str) and len(value) == 64 and not set(value) - HEX


def details(value):
    """Type-specific fields: a JSON object with short keys. Kinds check their own values."""
    if not isinstance(value, dict):
        raise ValueError("Invalid details.")
    try:
        size = len(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid details.") from exc
    if size > MAX_DETAILS_CHARS:
        raise ValueError("These details are too long to store.")
    for key in value:
        if not isinstance(key, str) or not 0 < len(key) <= 60:
            raise ValueError("Invalid details.")
    return value


def reminders(value):
    """Minutes before the event or deadline: at most five, up to 60 days ahead."""
    if not isinstance(value, list) or len(value) > MAX_REMINDERS:
        raise ValueError("Choose up to five reminders.")
    for minutes in value:
        if type(minutes) is not int or not 0 <= minutes <= MAX_REMINDER_MINUTES:
            raise ValueError("Invalid reminder.")
    if len(set(value)) != len(value):
        raise ValueError("Each reminder must be at a different time.")
    return value


def template_children(value):
    if not isinstance(value, list) or len(value) > 50:
        raise ValueError("A template can create up to 50 child tickets.")
    for child in value:
        if not isinstance(child, dict) or set(child) - {"title", "estimate_min"}:
            raise ValueError("Invalid child ticket.")
        text(child.get("title"), 500, True)
        estimate = child.get("estimate_min", 0)
        if isinstance(estimate, bool) or not isinstance(estimate, (int, float)) or not 0 <= estimate <= 1e6:
            raise ValueError("Invalid child estimate.")
    return value


def check_map_relations(records, record_id, data):
    by_id = {r["id"]: r for r in records}
    by_id[record_id] = {"id": record_id, **data}
    project = data["project_id"]
    for field in ("parent_id", "predecessor_ids"):
        targets = [data.get(field)] if field == "parent_id" else data.get(field, [])
        for target in filter(None, targets):
            if target not in by_id or by_id[target]["project_id"] != project:
                raise ValueError("Map relationships must stay within the project.")

        def visit(node, path):
            if node in path:
                raise ValueError("That map relationship creates a cycle.")
            record = by_id.get(node, {})
            links = [record.get(field)] if field == "parent_id" else record.get(field, [])
            for target in filter(None, links):
                visit(target, path | {node})

        visit(record_id, set())


def section_path(sections, section_id):
    by_id = {s["id"]: s for s in sections}
    result = []
    seen = set()
    while section_id and section_id in by_id and section_id not in seen:
        seen.add(section_id)
        section = by_id[section_id]
        result.insert(0, section)
        section_id = section.get("parent_id", "")
    return result


def section_classification(sections, section_id, ticket):
    result = {}
    labels = list(ticket["labels"])
    for section in section_path(sections, section_id):
        field, value = section.get("rule_field"), section.get("rule_value")
        if not field or not value:
            continue
        if field == "label":
            if value not in labels:
                labels.append(value)
        else:
            result[field] = value
    if labels != ticket["labels"]:
        result["labels"] = labels
    return changes(ticket, result)


def section_matches(sections, section, ticket):
    return not section_classification(sections, section["id"], ticket)


def check_code_relations(kind, data, find):
    """Scope rules for repositories, changesets, posts and attachments, shared by Store and hub.

    find(kind, id) returns the stored record or None.
    """
    if kind in ("post", "attachment") and not find("ticket", data["ticket_id"]):
        raise ValueError("Ticket not found.")
    if kind == "attachment" and data["post_id"]:
        post = find("post", data["post_id"])
        if not post or post["ticket_id"] != data["ticket_id"]:
            raise ValueError("Attach the image to a comment on the same ticket.")
    if kind == "repo" and not find("project", data["project_id"]):
        raise ValueError("Choose an existing project.")
    if kind == "changeset":
        repo = find("repo", data["repo_id"])
        if not repo:
            raise ValueError("Repository not found.")
        ticket = find("ticket", data["ticket_id"])
        if not ticket or ticket["project_id"] != repo["project_id"]:
            raise ValueError("Choose a ticket from the repository's project.")


# Knowledge (D-120): every note has a type. Notes about a record or a period are stored under a
# fixed id (prefix:subject) so two devices writing the same day or ticket share one record;
# reference and free notes have their own ids.
NOTE_TYPES = ("note", "reference", "ticket", "meeting", "daily", "weekly", "monthly", "project", "person")
KEYED_NOTES = {
    "ticket": "ticket",
    "meeting": "event",
    "daily": "day",
    "weekly": "week",
    "monthly": "month",
    "project": "project",
    "person": "person",
}
MAX_FOLDER = 200
# The ticket fields whose changes go into a ticket's timeline (D-121).
ACTIVITY_FIELDS = ("status", "priority", "due_date", "title", "project_id", "archived", "deleted_at")


def note_fields(data):
    """Field checks for a note that do not depend on its id."""
    if "note_type" in data and data["note_type"] not in NOTE_TYPES:
        raise ValueError("Invalid note type.")
    folder = data.get("folder", "")
    if folder and (
        len(folder) > MAX_FOLDER
        or folder != folder.strip(" /")
        or "\\" in folder
        or any(not part.strip() or part.strip() in (".", "..") for part in folder.split("/"))
    ):
        raise ValueError("Use a folder name such as Reference/Glossary.")


def note_id(note_type, subject):
    """The fixed id of a note about a record or period, such as day:2026-12-11."""
    return KEYED_NOTES[note_type] + ":" + subject


def check_note_id(record_id, data):
    """A note about a ticket, event, day, week, month, project or person lives under its fixed
    id; other notes may not take an id with one of those prefixes. Shared by Store and hub."""
    kind = data.get("note_type", "note")
    prefix, _, subject = record_id.partition(":")
    if kind in KEYED_NOTES:
        if prefix != KEYED_NOTES[kind] or subject != data.get("subject_id") or not subject:
            raise ValueError(
                "This note must be saved under " + note_id(kind, data.get("subject_id", "")) + "."
            )
        try:
            if kind in ("daily", "weekly"):
                calendar_date(subject)
            if kind == "monthly":
                calendar_date(subject + "-01")
        except ValueError as exc:
            raise ValueError("A note for a day, week or month needs a valid date.") from exc
    elif prefix in KEYED_NOTES.values() and subject:
        raise ValueError("Choose another id for this note.")


# Work-hour records live under a fixed id so two devices writing the same day share one record.
KEYED_KINDS = ("schedule", "workday", "workweek")


def check_record_id(kind, record_id, data):
    """Refuse a work-hour record stored under the wrong id; shared by Store and hub."""
    expected = {
        "schedule": workhours.SCHEDULE_ID,
        "workday": data.get("date"),
        "workweek": data.get("week_start"),
    }.get(kind, record_id)
    if record_id != expected:
        raise ValueError("This record must be saved under " + str(expected) + ".")


LINKED_KINDS = ("relation", "template", "file", "file_part", "receipt")


def check_links(kind, record_id, data, find):
    """Scope rules for related links, templates and files, shared by Store and hub."""
    if kind == "relation":
        # Related links may join tickets in different projects (D-107); they never block.
        if not find("ticket", data["ticket_id"]) or not find("ticket", data["other_id"]):
            raise ValueError("Relate two existing tickets.")
    if kind == "template" and data["project_id"] and not find("project", data["project_id"]):
        raise ValueError("Choose an existing project.")
    if kind == "file":
        if not find(data["owner_kind"], data["owner_id"]):
            raise ValueError("The ticket or event for this file was not found.")
        if data["owner_kind"] == "receipt" and not data["device_only"]:
            raise ValueError("Receipt files are kept on this device only.")
        if data["post_id"]:
            post = find("post", data["post_id"])
            if data["owner_kind"] != "ticket" or not post or post["ticket_id"] != data["owner_id"]:
                raise ValueError("Attach the file to a comment on the same ticket.")
    if kind == "receipt" and bool(data["link_kind"]) != bool(data["link_id"]):
        raise ValueError("Choose what the receipt is linked to.")
    if kind == "receipt" and data["link_id"] and not find(data["link_kind"], data["link_id"]):
        raise ValueError("The linked ticket, event or project was not found.")
    if kind == "file_part" and record_id != part_id(data["sha256"], int(data["idx"]), data["device_only"]):
        raise ValueError("Invalid file part.")
