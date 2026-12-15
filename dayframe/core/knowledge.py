"""Knowledge (D-120 to D-127): DayFrame's own notes, and the "Brain" made of them.

Notes about a ticket, a meeting, a day, a week, a month, a project or a person exist on their
own because the records behind them exist. Brain draws them from a snapshot each time: a
generated part (facts, timeline, plan, work done, lists) that is always current, and the
parts that are stored under the note's fixed id (the owner's text, an AI summary, tags, the
private switch). Reference and free notes are stored records only. Nothing generated is ever
written to the database, so two devices never make two copies of the same note.

Also the Markdown helpers shared by the Knowledge page, the search index, the local AI, the
MCP server and the folder import: sections and pieces, links, tags, snippets, private names
and hiding secrets from Claude. No Qt and no SQLite.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

from . import domain as D
from . import kinds as K
from . import planning as P
from . import weekly as W
from . import workcodes as WC
from . import workhours as WH

# Markdown -------------------------------------------------------------------------------------

CHUNK_CHARS = 1200
SNIPPET_CHARS = 320
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")
TICKET_KEY = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-[0-9A-F]{6}\b")
DATE_TEXT = re.compile(r"(?<![\w/-])(20\d\d-[01]\d-[0-3]\d)(?![\w/-])")
NOTE_LINK = re.compile(r"\]\(note:([^)\s]+)\)")
TAG = re.compile(r"(?<![\w#&/])#([\w][\w/\-]*)")
CJK = re.compile(r"[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]")
WORD = re.compile(r"[\w぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]+(?:[-'.][\w]+)*")
MARKS = re.compile(r"(?m)^\s{0,3}(?:#{1,6}\s+|[-*+]\s+\[[ xX]\]\s+|[-*+>]\s+)|\*\*|__|`+|~~")
STOP_WORDS = {
    "a",
    "about",
    "an",
    "and",
    "any",
    "are",
    "can",
    "did",
    "do",
    "does",
    "for",
    "from",
    "have",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "my",
    "note",
    "notes",
    "of",
    "on",
    "or",
    "say",
    "says",
    "the",
    "there",
    "this",
    "to",
    "what",
    "when",
    "where",
    "which",
    "who",
    "with",
}
# Folders that hold another program's own files or deleted notes; skipped by the import.
SKIP_FOLDERS = {".obsidian", ".trash", ".git", ".stfolder", "node_modules"}
# Names that suggest secrets: such folders and files are never imported.
PRIVATE_WORDS = (
    "password",
    "passwd",
    "パスワード",
    "secret",
    "credential",
    "秘密",
    "暗証",
    "認証情報",
    "private key",
)
# Text that looks like a secret is never sent to Claude (D-125).
SECRETS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(
        r"(?im)((?:(?<!\w)(?:password|passwd|pwd|passcode|pin|secret|token|api[ _-]?key)|パスワード|暗証番号)"
        r"\s*[:=：]\s*)\S.*$"
    ),
    re.compile(r"\b(?:ghp|gho|ghs|github_pat|glpat|xox[abp]|sk|pk|rk)[-_][A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
)
HIDDEN = "[hidden]"


class KnowledgeError(ValueError):
    """A problem the owner or a model can act on, worded for them."""


def private_name(name, extra=()):
    """Whether a folder or file name is kept out of an import: dot folders, other programs'
    own folders, names that suggest secrets, and names the owner leaves out."""
    folded = unicodedata.normalize("NFKC", name).casefold()
    if folded.startswith(".") or folded in SKIP_FOLDERS:
        return True
    if any(word in folded for word in PRIVATE_WORDS):
        return True
    return folded in extra


def split_frontmatter(text):
    """(fields, body) for a note that starts with a --- block; simple keys and lists only."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    block = text[3:end].strip("\n")
    rest = text[end + 4 :]
    rest = rest[1:] if rest.startswith("\n") else rest
    fields, key = {}, None
    for line in block.splitlines():
        item = re.match(r"^\s*-\s+(.*)$", line)
        if item and key:
            if not isinstance(fields.get(key), list):
                fields[key] = []
            fields[key].append(item.group(1).strip().strip("'\""))
            continue
        pair = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not pair:
            continue
        key, value = pair.group(1).casefold(), pair.group(2).strip()
        if value.startswith("[") and value.endswith("]"):
            fields[key] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        else:
            fields[key] = value.strip("'\"")
    return fields, rest


def clean_tags(values):
    """Tags without # or duplicates (tags ignore case); one string may hold several, split by
    commas or spaces. Tags that are only digits (#1, #42) are issue numbers, not tags."""
    found = {}
    for value in values:
        for tag in re.split(r"[,\s]+", str(value)):
            tag = tag.strip().lstrip("#").strip("/")
            if tag and not tag.isdigit() and tag.casefold() not in found:
                found[tag.casefold()] = tag[:100]
    return list(found.values())


def inline_tags(text):
    """#tags written in a note's text, outside code."""
    plain = re.sub(r"```.*?```|`[^`\n]*`", " ", text or "", flags=re.S)
    plain = re.sub(r"\]\([^)]*\)", "]", plain)
    return clean_tags(TAG.findall(plain))[:30]


def note_title(path, fields, body):
    """A Markdown file's title: its title field, its first top heading, or its file name."""
    title = fields.get("title")
    if isinstance(title, str) and title:
        return title
    for line in body.splitlines()[:40]:
        found = HEADING.match(line)
        if found and len(found.group(1)) == 1:
            return found.group(2).strip()
    return PurePosixPath(path).stem


def sections(body):
    """[(heading path, start, text)] for a note body: one per heading, in order. Headings
    inside code fences do not count. The heading path joins the parent headings with " > "."""
    found, stack, start, heading = [], [], 0, ""
    fenced = False
    offset = 0
    for line in body.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        match = None if fenced else HEADING.match(line.rstrip("\n"))
        if match:
            if offset > start or heading:
                found.append((heading, start, body[start:offset]))
            level = len(match.group(1))
            stack = [h for h in stack if h[0] < level] + [(level, match.group(2).strip())]
            heading = " > ".join(h[1] for h in stack)
            start = offset
        offset += len(line)
    if offset > start or heading:
        found.append((heading, start, body[start:offset]))
    return found


def chunks(body):
    """[(heading path, start, text)] pieces of at most about CHUNK_CHARS, split at blank lines."""
    pieces = []
    for heading, start, text in sections(body):
        if len(text) <= CHUNK_CHARS:
            if text.strip():
                pieces.append((heading, start, text))
            continue
        at = 0
        while at < len(text):
            end = min(len(text), at + CHUNK_CHARS)
            if end < len(text):
                cut = text.rfind("\n\n", at + CHUNK_CHARS // 3, end)
                if cut < 0:
                    cut = text.rfind("\n", at + CHUNK_CHARS // 3, end)
                end = cut + 1 if cut > 0 else end
            piece = text[at:end]
            if piece.strip():
                pieces.append((heading, start + at, piece))
            at = end
    return pieces


def terms(query):
    """Search terms: words (stop words dropped unless nothing else is left) and, for Japanese
    and Chinese runs, overlapping three-character parts so a phrase matches without spaces."""
    words = [w.casefold() for w in WORD.findall(unicodedata.normalize("NFKC", query or ""))]
    kept = [w for w in words if w not in STOP_WORDS] or words
    out = []
    for word in kept:
        if CJK.search(word) and len(word) > 3:
            out += [word[i : i + 3] for i in range(len(word) - 2)][:16]
        else:
            out.append(word)
    return list(dict.fromkeys(out))


def plain(text):
    """Text without Markdown marks or link targets, on one line."""
    text = WIKILINK.sub(lambda m: m.group(2) or m.group(1), text or "")
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return " ".join(MARKS.sub("", text).split())


def snippet(text, words, size=SNIPPET_CHARS):
    """About size characters of text around the first word found, on one line, without
    Markdown marks."""
    flat = plain(text)
    folded = flat.casefold()
    hits = [folded.find(w) for w in words if folded.find(w) >= 0]
    at = min(hits) if hits else 0
    start = max(0, at - size // 3)
    piece = flat[start : start + size]
    return ("…" if start else "") + piece + ("…" if start + size < len(flat) else "")


def wikilinks(text):
    """The note names that [[links]] in text point to, in order."""
    return list(dict.fromkeys(m.group(1).strip() for m in WIKILINK.finditer(text or "")))


def ticket_keys(text):
    return list(dict.fromkeys(TICKET_KEY.findall(text or "")))


def scrub(text):
    """Text with anything that looks like a password, token or private key replaced."""
    for pattern in SECRETS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + HIDDEN, text)
        else:
            text = pattern.sub(HIDDEN, text)
    return text


def first_line(text, size=120):
    line = next((x for x in (plain(x) for x in (text or "").splitlines()) if x), "")
    return line if len(line) <= size else line[: size - 1] + "…"


def section_text(body, name):
    """The text under the first heading called name (any level), without the heading."""
    wanted = name.casefold()
    for heading, _start, text in sections(body or ""):
        if heading and heading.split(" > ")[-1].strip().casefold() == wanted:
            return "\n".join(text.splitlines()[1:]).strip()
    return ""


# People ---------------------------------------------------------------------------------------


def person_key(name):
    """The key a person or client is stored under: the name in one form, ignoring case."""
    return " ".join(unicodedata.normalize("NFKC", name or "").casefold().split())[:100]


ATTENDEES = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(?:attendees|participants|出席者|参加者)(?:\*\*)?\s*[:：]\s*(.+)$"
)


def attendees(body):
    """The names on a meeting note's Attendees line."""
    found = []
    for match in ATTENDEES.finditer(body or ""):
        for name in re.split(r"[,、;；/]| and ", match.group(1)):
            name = " ".join(plain(name).strip(" .").split())
            if 1 < len(name) <= 80 and not name.startswith("["):
                found.append(name)
    return list(dict.fromkeys(found))


# Notes ----------------------------------------------------------------------------------------

TYPE_NAMES = {
    "ticket": "Ticket",
    "meeting": "Meeting",
    "daily": "Day",
    "weekly": "Week",
    "monthly": "Month",
    "project": "Project",
    "person": "Person or client",
    "reference": "Reference",
    "note": "Note",
}
# Types the owner writes from scratch; the others exist on their own.
FREE_TYPES = ("note", "reference")
MEETING_TEMPLATE = (
    "Attendees: \n\n## Agenda\n\n- \n\n## Notes\n\n\n\n## Decisions\n\n- \n\n## Action items\n\n- [ ] \n"
)
PERSON_TEMPLATE = "- Organization: \n- Role: \n- Email: \n\n## Notes\n\n"
# Days ahead that get a daily note when something is planned on them.
DAYS_AHEAD = 14
ACTIVITY_TEXT = {
    "status": "Stage",
    "priority": "Priority",
    "due_date": "Due date",
}


def month_name(month):
    """2026-12 as "December 2026"."""
    return date.fromisoformat(month + "-01").strftime("%B %Y")


def day_title(day):
    """2026-12-11 as "Friday, 11 December 2026"."""
    d = date.fromisoformat(day)
    return d.strftime("%A, ") + str(d.day) + d.strftime(" %B %Y")


def week_title(sunday):
    first = date.fromisoformat(sunday)
    last = first + timedelta(days=6)
    return "Week of %s %d – %s %d, %d" % (
        first.strftime("%b"),
        first.day,
        last.strftime("%b"),
        last.day,
        last.year,
    )


def note_link(note_id, title):
    """A Markdown link to a note, which the Knowledge page and the AI follow. The id is
    percent-encoded: a person's id has spaces, which would end a Markdown link."""
    shown = title.replace("[", "(").replace("]", ")")
    return "[%s](note:%s)" % (shown, quote(note_id, safe=":-_.~"))


def linked_ids(text):
    """The note ids of the note: links in text."""
    return [unquote(n) for n in NOTE_LINK.findall(text or "")]


# The most notes the graph shows at once (KNW-10).
GRAPH_LIMIT = 150
# The owner's templates are notes and references in this folder (D-124).
TEMPLATE_FOLDER = "Templates"
PLACEHOLDER = re.compile(r"\{\{\s*(date|time|weekday|title|month|week)\s*\}\}", re.I)


def fill_template(text, title="", moment=None):
    """A template's text with {{date}}, {{time}}, {{weekday}}, {{month}}, {{week}} and
    {{title}} filled in."""
    moment = moment or datetime.now()
    sunday = P.sunday(moment.date().isoformat())
    values = {
        "date": moment.strftime("%Y-%m-%d"),
        "time": moment.strftime("%H:%M"),
        "weekday": moment.strftime("%A"),
        "month": moment.strftime("%B %Y"),
        "week": week_title(sunday.isoformat()),
        "title": title,
    }
    return PLACEHOLDER.sub(lambda m: values[m.group(1).lower()], text or "")


class Brain:
    """Every note of a workspace at one moment.

    snapshot is Store.snapshot() (its notes without their text), bodies maps a stored note's
    id to its text, activity is Store.activity(). public=True leaves private notes out and
    hides what looks like a secret, for Claude (D-125)."""

    def __init__(
        self, snapshot, bodies=None, activity=(), now_ms=None, private_tags=("private",), public=False
    ):
        self.s = snapshot
        self.bodies = bodies or {}
        self.public = public
        self.private_tags = {t.casefold().lstrip("#") for t in private_tags if t}
        self.zone = snapshot["settings"]["timezone"]
        self.tz = ZoneInfo(self.zone)
        self.now_ms = now_ms if now_ms is not None else int(datetime.now().timestamp() * 1000)
        self.today = D.day_key(self.zone, self.now_ms)
        self.projects = {p["id"]: p for p in snapshot["project"]}
        self.tickets = {t["id"]: t for t in snapshot["ticket"]}
        self.events = {e["id"]: e for e in snapshot["event"]}
        self.event_of = {
            e["ticket_id"]: e for e in snapshot["event"] if e.get("ticket_id") and not e["deleted_at"]
        }
        self.codes = WC.all_codes(snapshot)
        self.by_ticket = {"entry": {}, "post": {}, "block": {}, "file": {}, "activity": {}}
        for kind in ("entry", "post", "block"):
            for record in snapshot.get(kind, []):
                if not record.get("archived"):
                    self.by_ticket[kind].setdefault(record["ticket_id"], []).append(record)
        for f in snapshot.get("file", []):
            if f["owner_kind"] == "ticket" and not f["archived"] and not f["post_id"]:
                self.by_ticket["file"].setdefault(f["owner_id"], []).append(f)
        self.activity = list(activity)
        for row in self.activity:
            self.by_ticket["activity"].setdefault(row["ticket_id"], []).append(row)
        self.stored = {}
        for n in snapshot.get("note", []):
            if n.get("archived") or n.get("deleted_at"):
                continue
            self.stored[n["id"]] = {**n, "body": self.bodies.get(n["id"], n.get("body", ""))}
        self._weeks = {}
        self.headers = {}
        self._build()

    # Time -------------------------------------------------------------------------------------

    def day_of(self, ms):
        return D.day_key(self.zone, ms) if ms else ""

    def when(self, ms, with_day=True):
        moment = datetime.fromtimestamp(ms / 1000, self.tz)
        return moment.strftime("%Y-%m-%d %H:%M" if with_day else "%H:%M")

    # Headers ----------------------------------------------------------------------------------

    def key(self, ticket):
        return W.ticket_key(self.s, ticket)

    def is_meeting(self, ticket):
        event = self.event_of.get(ticket["id"])
        return bool(event and event["event_type"] == "meeting")

    def _header(self, note_id, kind, title, **fields):
        stored = self.stored.get(note_id)
        tags = list(stored["tags"]) if stored else []
        body = stored["body"] if stored else ""
        tags = clean_tags(tags + inline_tags(body))
        header = {
            "id": note_id,
            "type": kind,
            "title": title,
            "date": "",
            "project_id": "",
            "subject_id": note_id.partition(":")[2] if ":" in note_id else "",
            "folder": "",
            "tags": tags,
            "stored": bool(stored),
            "has_text": bool(stored and (body.strip() or stored["summary"].strip())),
            "pinned": bool(stored and stored["pinned"]),
            "inbox": bool(stored and stored["inbox"]),
            "state": "",
            "updated": stored["updated_at"] if stored else 0,
        }
        header.update(fields)
        header["private"] = bool(stored and stored["private"]) or any(
            t.casefold() in self.private_tags for t in tags
        )
        self.headers[note_id] = header
        return header

    def _build(self):
        for t in self.tickets.values():
            note_id = D.note_id("ticket", t["id"])
            if t["deleted_at"] and note_id not in self.stored:
                continue
            state = "deleted" if t["deleted_at"] else "archived" if t["archived"] else t["status"]
            self._header(
                note_id,
                "meeting" if self.is_meeting(t) else "ticket",
                self.key(t) + " " + t["title"],
                date=self.event_of[t["id"]]["date"]
                if self.is_meeting(t)
                else self.day_of(t.get("created_at")),
                project_id=t["project_id"],
                state=state,
                updated=max(t.get("completed_at") or 0, t.get("created_at") or 0, self._updated(note_id)),
            )
        for e in self.events.values():
            if (
                e["event_type"] != "meeting"
                or e.get("ticket_id") in self.tickets
                or e["deleted_at"]
                or e["archived"]
            ):
                continue
            self._header(D.note_id("meeting", e["id"]), "meeting", e["title"], date=e["date"], state="")
        for p in self.projects.values():
            note_id = D.note_id("project", p["id"])
            if p["deleted_at"] and note_id not in self.stored:
                continue
            self._header(
                note_id,
                "project",
                p["name"],
                project_id=p["id"],
                state="deleted" if p["deleted_at"] else "archived" if p["archived"] else "",
            )
        days = self._days()
        for day in days:
            self._header(D.note_id("daily", day), "daily", day_title(day), date=day)
        for sunday in sorted({P.sunday(d).isoformat() for d in days}):
            self._header(D.note_id("weekly", sunday), "weekly", week_title(sunday), date=sunday)
        for month in sorted({d[:7] for d in days}):
            self._header(D.note_id("monthly", month), "monthly", month_name(month), date=month + "-01")
        self._people()
        for note_id, n in self.stored.items():
            if note_id in self.headers:
                continue
            kind = n["note_type"]
            subject_missing = kind in ("ticket", "meeting", "project")
            self._header(
                note_id,
                kind,
                n["title"],
                date=n["date"] or self.day_of(n["created_at"]),
                project_id=n["project_id"],
                folder=n["folder"],
                state="removed" if subject_missing else "",
            )
        if self.public:
            self.headers = {k: v for k, v in self.headers.items() if not v["private"]}

    def _updated(self, note_id):
        stored = self.stored.get(note_id)
        return stored["updated_at"] if stored else 0

    def _working(self, day, holidays, schedule):
        if day.isoformat() in holidays:
            return False
        if schedule and schedule.get("enabled"):
            return bool(WH.day_plan(schedule, day))
        return day.weekday() < 5

    def _days(self):
        """Every day that has a daily note: days with activity up to two weeks ahead, and every
        working day from the first activity to today (D-122)."""
        today = date.fromisoformat(self.today)
        ahead = (today + timedelta(days=DAYS_AHEAD)).isoformat()
        found = set()
        for e in self.s.get("entry", []):
            found.add(self.day_of(e["start_at"]))
        for t in self.tickets.values():
            if not t["deleted_at"]:
                found.update((self.day_of(t.get("created_at")), self.day_of(t.get("completed_at"))))
        for p in self.s.get("post", []):
            found.add(self.day_of(p.get("created_at")))
        for row in self.activity:
            found.add(self.day_of(row["at"]))
        for b in self.s.get("block", []):
            found.add(b["date"])
        for e in self.events.values():
            if (
                e["event_type"] in D.TICKET_EVENT_TYPES
                and not e["recurrence"]
                and not e["archived"]
                and not e["deleted_at"]
            ):
                found.add(e["date"])
        for w in self.s.get("workday", []):
            found.add(w["date"])
        for n in self.stored.values():
            if n["note_type"] in FREE_TYPES:
                found.add(n["date"] or self.day_of(n["created_at"]))
        found.discard("")
        found = {d for d in found if d <= ahead}
        past = [d for d in found if d <= self.today]
        holidays = set()
        for e in self.events.values():
            if e["event_type"] == "holiday" and not e["archived"] and not e["deleted_at"] and e["date"]:
                start = date.fromisoformat(min(past or [self.today]))
                for first, last in P.event_occurrences(e, start, today):
                    for i in range((last - first).days + 1):
                        holidays.add((first + timedelta(days=i)).isoformat())
        schedule = WH.schedule_of(self.s)
        day = date.fromisoformat(min(past or [self.today]))
        while day <= today:
            if self._working(day, holidays, schedule):
                found.add(day.isoformat())
            day += timedelta(days=1)
        found.add(self.today)
        return sorted(found)

    def _people(self):
        """Person and client pages: stored ones, translation clients, people named in ticket
        details and the attendees of meeting notes (D-123). Aliases join names to a page."""
        alias = {}
        for note_id, n in self.stored.items():
            if n["note_type"] == "person":
                alias[n["subject_id"]] = note_id
                for other in (n["details"] or {}).get("aliases", []):
                    alias[person_key(other)] = note_id
        names = {}

        def add(name, source):
            key = person_key(name)
            if not key:
                return
            note_id = alias.get(key) or D.note_id("person", key)
            names.setdefault(note_id, {"name": name.strip(), "sources": set()})["sources"].add(source)

        for t in self.tickets.values():
            if t["deleted_at"] or not t.get("details"):
                continue
            kind = K.ticket_kind(t.get("ticket_type"))
            for field in kind.fields:
                value = t["details"].get(field.key)
                if field.key == "client" and isinstance(value, str) and value.strip():
                    add(value, "client")
                elif field.type == "people" and isinstance(value, list):
                    for name in value:
                        if isinstance(name, str):
                            add(name, "people")
        for note_id, n in self.stored.items():
            if n["note_type"] in ("ticket", "meeting") and n["body"]:
                for name in attendees(n["body"]):
                    add(name, "meeting")
        self.alias = alias
        for note_id, found in names.items():
            stored = self.stored.get(note_id)
            self._header(
                note_id,
                "person",
                stored["title"] if stored else found["name"],
                date=stored["date"] if stored else "",
                state="client" if "client" in found["sources"] else "",
            )
        for note_id, n in self.stored.items():
            if n["note_type"] == "person" and note_id not in self.headers:
                self._header(note_id, "person", n["title"], date=n["date"], state="")

    # Looking notes up ----------------------------------------------------------------------------

    def ticket_note(self, ticket_id):
        return D.note_id("ticket", ticket_id)

    def resolve(self, reference):
        """A note id from an id, a ticket key, a date (2026-12-11), a month (2026-12), or a
        note's title, a person's name or alias, or a project's name or key."""
        ref = " ".join(str(reference or "").split())
        if not ref:
            return None
        if ref in self.headers:
            return ref
        if ref.startswith("note:") and ref[5:] in self.headers:
            return ref[5:]
        shown_key = re.fullmatch(r"([A-Z][A-Z0-9]{1,9})\s*·\s*([0-9A-F]{6})", ref)
        if shown_key:
            # The key as the ticket views show it, WRK · 1A2B3C.
            ref = shown_key.group(1) + "-" + shown_key.group(2)
        if TICKET_KEY.fullmatch(ref):
            prefix, _, short = ref.rpartition("-")
            for t in self.tickets.values():
                if (
                    t["id"][:6].upper() == short
                    and self.projects.get(t["project_id"], {}).get("project_key") == prefix
                ):
                    note_id = self.ticket_note(t["id"])
                    return note_id if note_id in self.headers else None
        if re.fullmatch(r"20\d\d-[01]\d-[0-3]\d", ref):
            return D.note_id("daily", ref) if D.note_id("daily", ref) in self.headers else None
        if re.fullmatch(r"20\d\d-[01]\d", ref):
            return D.note_id("monthly", ref) if D.note_id("monthly", ref) in self.headers else None
        folded = ref.casefold()
        person = self.alias.get(person_key(ref)) or D.note_id("person", person_key(ref))
        if person in self.headers:
            return person
        for p in self.projects.values():
            if folded in (p["name"].casefold(), p["project_key"].casefold()):
                note_id = D.note_id("project", p["id"])
                if note_id in self.headers:
                    return note_id
        exact = [h for h in self.headers.values() if h["title"].casefold() == folded]
        if exact:
            # Owner notes first, then the most recently changed.
            exact.sort(key=lambda h: (h["type"] not in FREE_TYPES, -h["updated"]))
            return exact[0]["id"]
        return None

    def links_in(self, text):
        """Note ids that text links to: [[titles]], note: links, ticket keys and dates."""
        found = []
        for name in wikilinks(text):
            note_id = self.resolve(name)
            if note_id:
                found.append(note_id)
        found += [n for n in linked_ids(text) if n in self.headers]
        for key in ticket_keys(text):
            note_id = self.resolve(key)
            if note_id:
                found.append(note_id)
        for day in DATE_TEXT.findall(text or ""):
            note_id = D.note_id("daily", day)
            if note_id in self.headers:
                found.append(note_id)
        return list(dict.fromkeys(found))

    def backlinks(self, note_id):
        """Notes whose own text links to this one."""
        if not hasattr(self, "_backlinks"):
            self._backlinks = {}
            for source, n in self.stored.items():
                if source not in self.headers:
                    continue
                for target in self.links_in(n["body"]):
                    if target != source:
                        self._backlinks.setdefault(target, []).append(source)
        return [s for s in self._backlinks.get(note_id, []) if s in self.headers]

    def tags(self):
        """[(tag, count)] over every note, most used first, then by name."""
        counts, names = {}, {}
        for h in self.headers.values():
            for tag in h["tags"]:
                key = tag.casefold()
                counts[key] = counts.get(key, 0) + 1
                names.setdefault(key, tag)
        return sorted(((names[k], n) for k, n in counts.items()), key=lambda x: (-x[1], x[0].casefold()))

    def notes(self, kind=None, tag="", project_id=None, since="", until="", folder=None):
        """Headers filtered by type, tag (a nested tag counts for its parent), project, date
        range and folder, newest first."""
        wanted = tag.strip().lstrip("#").casefold()
        found = []
        for h in self.headers.values():
            if kind and h["type"] not in ((kind,) if isinstance(kind, str) else kind):
                continue
            if wanted and not any(
                t.casefold() == wanted or t.casefold().startswith(wanted + "/") for t in h["tags"]
            ):
                continue
            if project_id is not None and h["project_id"] != project_id:
                continue
            if since and (not h["date"] or h["date"] < since):
                continue
            if until and (not h["date"] or h["date"] > until):
                continue
            if folder is not None and h["folder"] != folder and not h["folder"].startswith(folder + "/"):
                continue
            found.append(h)
        found.sort(key=lambda h: (h["date"] or "", h["updated"]), reverse=True)
        return found

    def neighbours(self, note_id):
        """Notes this one links to (in DayFrame's part and the owner's), the notes linking to it,
        and the project it is filed under."""
        found = set(self.links_in(self.text(note_id))) | set(self.backlinks(note_id))
        project = self.headers[note_id]["project_id"]
        if project and D.note_id("project", project) in self.headers:
            found.add(D.note_id("project", project))
        found.discard(note_id)
        return {n for n in found if n in self.headers}

    def graph(self, center=None, depth=1, limit=GRAPH_LIMIT):
        """{"nodes": [{"id", "title", "type", "detail"}], "edges": [(a, b)], "center", "cut"}.

        Around center: the notes up to depth links away. Without one: every note the owner
        linked or that links to another in its own text, with the projects they are filed
        under. At most limit notes, the most linked kept; cut says whether some were left out.
        """
        edges = set()
        if center and center in self.headers:
            picked = {center: 0}
            ring = [center]
            for step in range(1, max(1, depth) + 1):
                following = []
                for note_id in ring:
                    for other in sorted(self.neighbours(note_id)):
                        edges.add(tuple(sorted((note_id, other))))
                        if other not in picked:
                            picked[other] = step
                            following.append(other)
                ring = following
        else:
            picked = {}
            for source, n in self.stored.items():
                if source not in self.headers:
                    continue
                for target in self.links_in(n["body"]):
                    if target != source and target in self.headers:
                        edges.add(tuple(sorted((source, target))))
                        picked.setdefault(source, 1)
                        picked.setdefault(target, 1)
            for note_id in list(picked):
                project = self.headers[note_id]["project_id"]
                if project and D.note_id("project", project) in self.headers:
                    edges.add(tuple(sorted((note_id, D.note_id("project", project)))))
                    picked.setdefault(D.note_id("project", project), 1)
        degree = {}
        for a, b in edges:
            degree[a] = degree.get(a, 0) + 1
            degree[b] = degree.get(b, 0) + 1
        cut = len(picked) > limit
        if cut:
            keep = sorted(picked, key=lambda n: (n != center, picked[n], -degree.get(n, 0), n))[:limit]
            picked = {n: picked[n] for n in keep}
        nodes = []
        for note_id in picked:
            h = self.headers[note_id]
            detail = TYPE_NAMES.get(h["type"], "Note") + (" · " + h["date"] if h.get("date") else "")
            nodes.append({"id": note_id, "title": h["title"], "type": h["type"], "detail": detail})
        kept = [(a, b) for a, b in sorted(edges) if a in picked and b in picked]
        return {"nodes": nodes, "edges": kept, "center": center if center in picked else None, "cut": cut}

    def templates(self):
        """The owner's templates: notes and references in the Templates folder."""
        return sorted(
            (
                h
                for h in self.headers.values()
                if h["type"] in FREE_TYPES
                and (h["folder"] == TEMPLATE_FOLDER or h["folder"].startswith(TEMPLATE_FOLDER + "/"))
            ),
            key=lambda h: h["title"].casefold(),
        )

    def template_for(self, kind):
        """The owner's template named like a note type ("Meeting", "Person"), if there is one."""
        names = {"meeting": ("meeting",), "person": ("person", "person or client", "client", "contact")}
        wanted = names.get(kind, (kind,))
        return next((h for h in self.templates() if h["title"].casefold() in wanted), None)

    def filing_suggestions(self, note_id, limit=6):
        """Where an Inbox note could go: [{"field", "value", "label", "why"}], field being
        project_id, folder or tags. Rules only: the projects and tickets it names, the folders
        that hold notes with its tags or named in it, and tags used elsewhere whose word it uses."""
        header = self.headers.get(note_id)
        stored = self.stored.get(note_id)
        if header is None or stored is None:
            return []
        text = header["title"] + "\n" + stored["body"]
        folded = text.casefold()
        words = set(WORD.findall(folded))
        found = []

        def add(field, value, label, why):
            if value and not any(f["field"] == field and f["value"] == value for f in found):
                found.append({"field": field, "value": value, "label": label, "why": why})

        if not header["project_id"]:
            for key in ticket_keys(text):
                target = self.resolve(key)
                if target and target.startswith("ticket:"):
                    t = self.tickets[target.partition(":")[2]]
                    project = self.projects.get(t["project_id"])
                    if project and not project["deleted_at"]:
                        add("project_id", project["id"], "File under " + project["name"], "it names " + key)
            for project in self.projects.values():
                if project["archived"] or project["deleted_at"]:
                    continue
                name = project["name"].casefold()
                if (len(name) > 2 and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", folded)) or project[
                    "project_key"
                ].casefold() in words:
                    add("project_id", project["id"], "File under " + project["name"], "it names the project")
        if not header["folder"]:
            by_tag = {}
            for other in self.headers.values():
                if (
                    other["id"] == note_id
                    or not other["folder"]
                    or other["folder"].startswith(TEMPLATE_FOLDER)
                ):
                    continue
                for tag in other["tags"]:
                    if tag.casefold() in {t.casefold() for t in header["tags"]}:
                        by_tag[other["folder"]] = by_tag.get(other["folder"], 0) + 1
            for folder, _count in sorted(by_tag.items(), key=lambda x: -x[1])[:2]:
                add("folder", folder, "Move to " + folder, "notes with the same tags are there")
            folders = {h["folder"] for h in self.headers.values() if h["folder"]}
            for folder in sorted(folders):
                last = folder.rsplit("/", 1)[-1].casefold()
                if len(last) > 2 and last in words and not folder.startswith(TEMPLATE_FOLDER):
                    add("folder", folder, "Move to " + folder, "it mentions " + last)
        own = {t.casefold() for t in header["tags"]}
        for tag, count in self.tags():
            key = tag.casefold()
            if key not in own and key in words and count >= 1 and key not in self.private_tags:
                add("tags", tag, "Tag #" + tag, "%d other notes have it" % count)
        return found[:limit]

    # Rendering ----------------------------------------------------------------------------------

    def render(self, note_id):
        """{"id", "type", "title", "generated", "body", "summary", "template", "header"} or None.
        generated is Markdown DayFrame writes; body is the owner's own text."""
        header = self.headers.get(note_id)
        if header is None:
            return None
        stored = self.stored.get(note_id) or {}
        kind = header["type"]
        prefix, _, subject = note_id.partition(":")
        generated, template = "", ""
        if prefix == "ticket" and subject in self.tickets:
            generated = self._ticket(self.tickets[subject], stored.get("summary", ""))
            template = MEETING_TEMPLATE if kind == "meeting" else ""
        elif prefix == "event" and subject in self.events:
            generated = self._event(self.events[subject])
            template = MEETING_TEMPLATE
        elif prefix == "day":
            generated = self._day(subject)
        elif prefix == "week":
            generated = self._week(subject)
        elif prefix == "month":
            generated = self._month(subject)
        elif prefix == "project" and subject in self.projects:
            generated = self._project(self.projects[subject])
        elif kind == "person":
            generated = self._person(note_id, header)
            template = PERSON_TEMPLATE
        elif header["state"] == "removed":
            generated = (
                "_The %s this note was about has been removed._" % TYPE_NAMES.get(kind, "record").lower()
            )
        body = stored.get("body", "")
        summary = stored.get("summary", "")
        if self.public:
            generated, body, summary = scrub(generated), scrub(body), scrub(summary)
        return {
            "id": note_id,
            "type": kind,
            "title": header["title"],
            "generated": generated.strip(),
            "body": body,
            "summary": summary,
            "template": template,
            "header": header,
        }

    def text(self, note_id):
        """The whole note as Markdown: title, generated part and the owner's text."""
        note = self.render(note_id)
        if note is None:
            return None
        parts = ["# " + note["title"]]
        if note["header"]["tags"]:
            parts.append("Tags: " + " ".join("#" + t for t in note["header"]["tags"]))
        if note["generated"]:
            parts.append(note["generated"])
        if note["body"].strip():
            parts.append("## Your notes\n\n" + note["body"].strip())
        return "\n\n".join(parts) + "\n"

    def _link(self, note_id, fallback=""):
        header = self.headers.get(note_id)
        if header is None:
            return fallback
        return note_link(note_id, header["title"])

    def _ticket_line(self, t, extra=""):
        state = D.STATUS_NAMES.get(t["status"], t["status"])
        text = "%s %s · %s" % (self.key(t), t["title"], state)
        if t.get("due_date") and t["status"] != "done":
            text += " · due " + t["due_date"]
        return text + extra

    def tracked(self, ticket_id):
        return sum(e["end_at"] - e["start_at"] for e in self.by_ticket["entry"].get(ticket_id, []))

    def _ticket(self, t, summary=""):
        kind = K.ticket_kind(t.get("ticket_type"))
        project = self.projects.get(t["project_id"], {})
        stage = D.STATUS_NAMES.get(t["status"], t["status"])
        lines = ["- **Ticket:** " + self.key(t)]
        lines.append(
            "- **Project:** "
            + (self._link(D.note_id("project", project["id"]), project["name"]) if project else "—")
        )
        summary_line = K.summary(kind, t, self.today) if t.get("details") else ""
        lines.append("- **Kind:** " + kind.name + (" — " + summary_line if summary_line else ""))
        stage_text = stage + (" · " + t["priority"] + " priority" if t.get("priority") else "")
        if t["deleted_at"]:
            stage_text += " · in the Trash"
        elif t["archived"]:
            stage_text += " · archived"
        lines.append("- **Stage:** " + stage_text)
        if t.get("due_date"):
            lines.append("- **Due:** " + t["due_date"])
        tracked = self.tracked(t["id"])
        if tracked or t.get("estimate_min"):
            time_text = D.short_time(tracked) + " tracked"
            if t.get("estimate_min"):
                time_text += " of " + D.short_time(t["estimate_min"] * 60000) + " estimated"
            lines.append("- **Time:** " + time_text)
        if t.get("labels"):
            lines.append("- **Labels:** " + ", ".join(t["labels"]))
        codes = WC.ticket_codes(self.s, t)
        shown = [WC.label(self.codes.get(codes[k])).strip() for k in ("pj", "task") if codes.get(k)]
        if shown:
            lines.append("- **Codes:** " + " · ".join(" ".join(x.split()) for x in shown))
        for field in kind.fields:
            value = (t.get("details") or {}).get(field.key)
            if field.type == "people" and isinstance(value, list) and value:
                people = [
                    self._link(self.alias.get(person_key(n)) or D.note_id("person", person_key(n)), n)
                    for n in value
                ]
                lines.append("- **%s:** %s" % (field.label, ", ".join(people)))
            elif field.key == "client" and isinstance(value, str) and value.strip():
                note_id = self.alias.get(person_key(value)) or D.note_id("person", person_key(value))
                lines.append("- **Client:** " + self._link(note_id, value))
        event = self.event_of.get(t["id"])
        if event:
            lines.append(
                "- **" + P.TYPE_NAMES.get(event["event_type"], "Event") + ":** " + self._when_event(event)
            )
            if event.get("location"):
                lines.append("- **Where:** " + event["location"])
        parent = self.tickets.get(t.get("parent_id"))
        if parent and not parent["deleted_at"]:
            lines.append("- **Parent:** " + self._ticket_line(parent))
        children = [c for c in self.tickets.values() if c.get("parent_id") == t["id"] and not c["deleted_at"]]
        if children:
            lines.append("- **Child tickets:** " + "; ".join(self._ticket_line(c) for c in children[:20]))
        blockers = [self.tickets[d] for d in t.get("dependencies", []) if d in self.tickets]
        if blockers:
            lines.append("- **Blocked by:** " + "; ".join(self._ticket_line(b) for b in blockers))
        blocks = [
            x for x in self.tickets.values() if t["id"] in x.get("dependencies", []) and not x["deleted_at"]
        ]
        if blocks:
            lines.append("- **Blocks:** " + "; ".join(self._ticket_line(b) for b in blocks))
        related = []
        for r in self.s.get("relation", []):
            if r.get("archived"):
                continue
            other = (
                r["other_id"]
                if r["ticket_id"] == t["id"]
                else r["ticket_id"]
                if r["other_id"] == t["id"]
                else None
            )
            if other in self.tickets and not self.tickets[other]["deleted_at"]:
                related.append(self._ticket_line(self.tickets[other]))
        if related:
            lines.append("- **Related:** " + "; ".join(related))
        for ref in t.get("refs") or []:
            title = ref.get("title") or ref["target"]
            if ref["kind"] == "url":
                lines.append("- **Link:** [%s](%s)" % (title, ref["target"]))
            else:
                lines.append("- **%s:** %s" % ("Note" if ref["kind"] == "note" else "File", title))
        out = "\n".join(lines)
        if t.get("description", "").strip():
            out += "\n\n### Description\n\n" + t["description"].strip()
        if t.get("checklist"):
            out += "\n\n### Checklist\n\n" + "\n".join(
                ("- [x] " if c["done"] else "- [ ] ") + c["text"] for c in t["checklist"]
            )
        if summary.strip():
            out += "\n\n## Summary\n\n" + summary.strip()
        timeline = self.timeline(t)
        if timeline:
            out += "\n\n## Timeline\n\n" + "\n".join("- %s · %s" % (when, text) for _, when, text in timeline)
        if event and event["event_type"] == "meeting":
            series = self._series(t["title"], t["id"])
            if series:
                out += "\n\n## Earlier meetings\n\n" + "\n".join(series)
        return out

    def _when_event(self, event):
        text = event["date"]
        if event.get("end_date") and event["end_date"] != event["date"]:
            text += " to " + event["end_date"]
        if event.get("start_time"):
            text += " " + event["start_time"] + "–" + event["end_time"]
        return text

    def _series(self, title, ticket_id):
        """Links to the notes of earlier meetings with the same title."""
        key = WC.title_key(title)
        found = []
        for t in self.tickets.values():
            if (
                t["id"] == ticket_id
                or t["deleted_at"]
                or not self.is_meeting(t)
                or WC.title_key(t["title"]) != key
            ):
                continue
            event = self.event_of[t["id"]]
            found.append(
                (
                    event["date"],
                    "- " + event["date"] + " " + self._link(self.ticket_note(t["id"]), t["title"]),
                )
            )
        return [line for _, line in sorted(found, reverse=True)[:8]]

    def timeline(self, t):
        """[(ms, when, text)] for a ticket, oldest first (D-121)."""
        items = []
        if t.get("created_at"):
            items.append((t["created_at"], "Created"))
        for row in self.by_ticket["activity"].get(t["id"], []):
            items.append((row["at"], self._activity_text(row)))
        for post in self.by_ticket["post"].get(t["id"], []):
            items.append((post["created_at"], "Comment: " + first_line(post["body"])))
        for e in self.by_ticket["entry"].get(t["id"], []):
            text = "Worked %s–%s (%s)" % (
                self.when(e["start_at"], False),
                self.when(e["end_at"], False),
                D.short_time(e["end_at"] - e["start_at"]),
            )
            if e.get("note", "").strip():
                text += " — " + first_line(e["note"], 200)
            items.append((e["start_at"], text))
        for b in self.by_ticket["block"].get(t["id"], []):
            try:
                at = int(
                    datetime.combine(date.fromisoformat(b["date"]), datetime.min.time(), self.tz).timestamp()
                    * 1000
                )
                at += P.minutes(b["start_time"] or "00:00") * 60000
            except ValueError:
                continue
            items.append((at, "Work block %s–%s" % (b["start_time"], b["end_time"])))
        for f in self.by_ticket["file"].get(t["id"], []):
            if f.get("created_at"):
                items.append((f["created_at"], "File added: " + f["name"]))
        if t.get("completed_at") and t["status"] == "done":
            items.append((t["completed_at"], "Completed"))
        items.sort(key=lambda x: x[0])
        return [(ms, self.when(ms), text) for ms, text in items if ms]

    def _activity_text(self, row):
        field, old, new = row["field"], row["old_value"], row["new_value"]
        if field == "status":
            return "Stage: %s → %s" % (D.STATUS_NAMES.get(old, old), D.STATUS_NAMES.get(new, new))
        if field == "priority":
            return "Priority: %s → %s" % (old or "none", new or "none")
        if field == "due_date":
            return "Due date: %s → %s" % (old or "none", new or "none")
        if field == "title":
            return "Renamed from “%s”" % old
        if field == "project_id":
            names = [self.projects.get(x, {}).get("name", "another project") for x in (old, new)]
            return "Moved from %s to %s" % tuple(names)
        if field == "archived":
            return "Archived" if new not in ("0", "") else "Taken out of the archive"
        if field == "deleted_at":
            return "Moved to the Trash" if new not in ("0", "0.0", "") else "Restored from the Trash"
        return field

    def _event(self, event):
        lines = ["- **When:** " + self._when_event(event)]
        if event.get("location"):
            lines.append("- **Where:** " + event["location"])
        link = (event.get("details") or {}).get("outlook")
        if isinstance(link, dict) and link.get("categories"):
            lines.append("- **Outlook categories:** " + ", ".join(link["categories"]))
        out = "\n".join(lines)
        if event.get("description", "").strip():
            out += "\n\n### Description\n\n" + event["description"].strip()
        return out

    def week_sheet(self, sunday):
        """The weekly What I did sheet for a week (cached), from weekly.build."""
        if sunday not in self._weeks:
            first, _ = D.day_bounds(sunday, self.zone)
            _, last = D.day_bounds((date.fromisoformat(sunday) + timedelta(days=6)).isoformat(), self.zone)
            entries = [e for e in self.s.get("entry", []) if e["end_at"] > first and e["start_at"] < last]
            self._weeks[sunday] = W.build(
                {**self.s, "entry": entries}, date.fromisoformat(sunday), self.now_ms
            )
        return self._weeks[sunday]

    def _notes_on(self, day):
        """Links to the owner's notes written or changed on a day, and meetings held on it."""
        meetings, written = [], []
        for h in self.headers.values():
            if h["type"] == "meeting" and h["date"] == day:
                meetings.append(h)
            elif h["stored"] and h["type"] not in ("daily", "weekly", "monthly"):
                stored = self.stored[h["id"]]
                days = {self.day_of(stored["created_at"]), self.day_of(stored["updated_at"])}
                if day in days and h["has_text"]:
                    written.append(h)
        return meetings, written

    def _day(self, day):
        d = date.fromisoformat(day)
        out = []
        plan = []
        for item in P.items_between(self.s, d, d):
            if item["kind"] == "deadline":
                continue
            if item["kind"] == "event" and item["event_type"] in (
                "birthday",
                "holiday",
                "trip",
                "personal",
                "routine",
            ):
                plan.append("- " + P.TYPE_NAMES.get(item["event_type"], "Event") + ": " + item["title"])
                continue
            when = "All day" if item["all_day"] else item["start_time"] + "–" + item["end_time"]
            if item["kind"] == "block":
                ticket = self.tickets.get(item["ticket_id"])
                plan.append(
                    "- %s Work block: %s"
                    % (when, self.key(ticket) + " " + ticket["title"] if ticket else item["title"])
                )
            else:
                record = item["record"]
                ticket = self.tickets.get(record.get("ticket_id"))
                name = P.TYPE_NAMES.get(item["event_type"], "Event")
                target = (
                    self._link(self.ticket_note(ticket["id"]), item["title"])
                    if ticket
                    else (self._link(D.note_id("meeting", record["id"]), item["title"]))
                )
                plan.append("- %s %s: %s" % (when, name, target))
        due = [
            t
            for t in self.tickets.values()
            if not t["archived"] and t["status"] != "done" and t.get("due_date") == day
        ]
        if due:
            plan.append("- Due: " + "; ".join(self.key(t) + " " + t["title"] for t in due))
        if day == self.today:
            overdue = [
                t
                for t in self.tickets.values()
                if not t["archived"] and t["status"] != "done" and t.get("due_date") and t["due_date"] < day
            ]
            if overdue:
                plan.append(
                    "- Overdue: "
                    + "; ".join(
                        self.key(t) + " " + t["title"] + " (due " + t["due_date"] + ")" for t in overdue[:15]
                    )
                )
        if plan:
            out.append("## Plan\n\n" + "\n".join(plan))
        sheet = self.week_sheet(P.sunday(d).isoformat())
        row = next((x for x in sheet["days"] if x["date"] == day), None)
        work = []
        if row and (row["clock_in"] or row["tracked"]):
            if row["clock_in"]:
                clock = "- Clocked in %s" % row["clock_in"]
                if row["clock_out"]:
                    clock += ", out %s" % row["clock_out"]
                clock += " · worked %s" % D.short_time(row["worked"])
                if row["scheduled"]:
                    clock += " of %s scheduled" % D.short_time(row["scheduled"])
                if row["late"]:
                    clock += " · working late"
                work.append(clock)
            grouped = {}
            for s in row["sessions"]:
                item = grouped.setdefault(
                    s["ticket_id"], {"title": (s["key"] + " " + s["title"]).strip(), "ms": 0, "notes": []}
                )
                item["ms"] += s["ms"]
                if s["note"].strip() and s["note"].strip() not in item["notes"]:
                    item["notes"].append(first_line(s["note"], 200))
            for ticket_id, item in sorted(grouped.items(), key=lambda x: -x[1]["ms"]):
                line = "- %s — %s" % (item["title"], D.short_time(item["ms"]))
                if item["notes"]:
                    line += ": " + "; ".join(item["notes"])
                work.append(line)
        if work:
            out.append("## Work\n\n" + "\n".join(work))
        created = [
            t
            for t in self.tickets.values()
            if not t["deleted_at"] and self.day_of(t.get("created_at")) == day
        ]
        finished = [
            t
            for t in self.tickets.values()
            if not t["deleted_at"] and t["status"] == "done" and self.day_of(t.get("completed_at")) == day
        ]
        moved = [
            row
            for row in self.activity
            if row["field"] == "status" and self.day_of(row["at"]) == day and row["ticket_id"] in self.tickets
        ]
        commented = {}
        for post in self.s.get("post", []):
            if (
                not post.get("archived")
                and self.day_of(post.get("created_at")) == day
                and post["ticket_id"] in self.tickets
            ):
                commented[post["ticket_id"]] = commented.get(post["ticket_id"], 0) + 1
        tickets = []
        if created:
            tickets.append("- Created: " + "; ".join(self.key(t) + " " + t["title"] for t in created))
        if finished:
            tickets.append("- Finished: " + "; ".join(self.key(t) + " " + t["title"] for t in finished))
        for row in moved:
            t = self.tickets[row["ticket_id"]]
            if row["new_value"] == "done":
                continue
            tickets.append(
                "- %s %s: %s → %s"
                % (
                    self.key(t),
                    t["title"],
                    D.STATUS_NAMES.get(row["old_value"], row["old_value"]),
                    D.STATUS_NAMES.get(row["new_value"], row["new_value"]),
                )
            )
        if commented:
            tickets.append(
                "- Comments on: "
                + "; ".join(
                    "%s %s (%d)" % (self.key(self.tickets[i]), self.tickets[i]["title"], n)
                    for i, n in commented.items()
                )
            )
        if tickets:
            out.append("## Tickets\n\n" + "\n".join(tickets))
        meetings, written = self._notes_on(day)
        if meetings:
            out.append("## Meetings\n\n" + "\n".join("- " + self._link(h["id"]) for h in meetings))
        if written:
            out.append("## Notes\n\n" + "\n".join("- " + self._link(h["id"]) for h in written[:30]))
        sunday = P.sunday(d).isoformat()
        out.append(
            "In %s and %s."
            % (self._link(D.note_id("weekly", sunday)), self._link(D.note_id("monthly", day[:7])))
        )
        if len(out) == 1:
            out.insert(0, "_Nothing recorded for this day yet._")
        return "\n\n".join(out)

    def _week(self, sunday):
        sheet = self.week_sheet(sunday)
        out = []
        days = []
        for row in sheet["days"]:
            note_id = D.note_id("daily", row["date"])
            if note_id not in self.headers:
                continue
            line = "- " + self._link(note_id)
            if row["worked"] or row["tracked"]:
                line += " — worked %s, tracked %s" % (
                    D.short_time(row["worked"]),
                    D.short_time(row["tracked"]),
                )
            days.append(line)
        if days:
            out.append("## Days\n\n" + "\n".join(days))
        totals = sheet["totals"]
        if totals["worked"] or totals["tracked"]:
            out.append(
                "## Hours\n\n- Worked %s of %s scheduled\n- On tickets %s, General work %s"
                % (
                    D.short_time(totals["worked"]),
                    D.short_time(totals["scheduled"]),
                    D.short_time(totals["on_tickets"]),
                    D.short_time(totals["general"]),
                )
            )
        if sheet["projects"]:
            out.append(
                "## By project\n\n"
                + "\n".join("- %s — %s" % (name, D.short_time(ms)) for name, ms in sheet["projects"])
            )
        if sheet["tickets"]:
            lines = []
            for item in sheet["tickets"][:20]:
                line = "- %s — %s" % ((item["key"] + " " + item["title"]).strip(), D.short_time(item["ms"]))
                if item["notes"]:
                    line += ": " + "; ".join(first_line(n, 120) for n in item["notes"][:3])
                lines.append(line)
            out.append("## Time per ticket\n\n" + "\n".join(lines))
        if sheet["completed"]:
            out.append(
                "## Finished\n\n"
                + "\n".join("- %s %s (%s)" % (c["key"], c["title"], c["date"]) for c in sheet["completed"])
            )
        if sheet["summary"].strip():
            out.append("## What I did\n\n" + sheet["summary"].strip())
        months = [
            self._link(D.note_id("monthly", m))
            for m in sorted({row["date"][:7] for row in sheet["days"]})
            if D.note_id("monthly", m) in self.headers
        ]
        if months:
            out.append("In " + " and ".join(months) + ".")
        return "\n\n".join(out)

    def _month(self, month):
        days = sorted(
            h["date"] for h in self.headers.values() if h["type"] == "daily" and h["date"].startswith(month)
        )
        out = []
        weeks = sorted({P.sunday(d).isoformat() for d in days})
        worked = tracked = 0
        for sunday in weeks:
            for row in self.week_sheet(sunday)["days"]:
                if row["date"].startswith(month):
                    worked += row["worked"]
                    tracked += row["tracked"]
        if weeks:
            out.append("## Weeks\n\n" + "\n".join("- " + self._link(D.note_id("weekly", w)) for w in weeks))
        if worked or tracked:
            out.append("## Hours\n\n- Worked %s, tracked %s" % (D.short_time(worked), D.short_time(tracked)))
        finished = sorted(
            (
                t
                for t in self.tickets.values()
                if not t["deleted_at"]
                and t["status"] == "done"
                and self.day_of(t.get("completed_at")).startswith(month)
            ),
            key=lambda t: t["completed_at"],
        )
        if finished:
            by_project = {}
            for t in finished:
                by_project.setdefault(
                    self.projects.get(t["project_id"], {}).get("name", "No project"), []
                ).append(t)
            lines = []
            for name, items in sorted(by_project.items()):
                lines.append(
                    "- **%s** (%d): %s"
                    % (name, len(items), "; ".join(self.key(t) + " " + t["title"] for t in items[:15]))
                )
            out.append("## Finished (%d)\n\n%s" % (len(finished), "\n".join(lines)))
        decisions = []
        for h in self.headers.values():
            if h["type"] == "meeting" and h["date"].startswith(month) and h["stored"]:
                text = section_text(self.stored[h["id"]]["body"], "Decisions")
                lines = [x for x in text.splitlines() if plain(x).strip(" -")]
                if lines:
                    decisions.append(
                        "- " + self._link(h["id"]) + "\n" + "\n".join("  " + x.strip() for x in lines[:8])
                    )
        if decisions:
            out.append("## Decisions\n\n" + "\n".join(decisions))
        return "\n\n".join(out) or "_Nothing recorded for this month yet._"

    def _project(self, p):
        tickets = [t for t in self.tickets.values() if t["project_id"] == p["id"] and not t["deleted_at"]]
        open_ = [t for t in tickets if t["status"] != "done" and not t["archived"]]
        done = sorted(
            (t for t in tickets if t["status"] == "done"), key=lambda t: -(t.get("completed_at") or 0)
        )
        lines = ["- **Key:** " + p["project_key"]]
        if p["archived"]:
            lines.append("- **Archived**")
        lines.append("- **Tickets:** %d open, %d finished" % (len(open_), len(done)))
        tracked = sum(self.tracked(t["id"]) for t in tickets)
        if tracked:
            lines.append("- **Time tracked:** " + D.short_time(tracked))
        out = "\n".join(lines)
        if p.get("description", "").strip():
            out += "\n\n### Description\n\n" + p["description"].strip()
        if open_:
            groups = []
            for status in D.STATUSES:
                items = [t for t in open_ if t["status"] == status]
                if items:
                    items.sort(key=lambda t: (t.get("due_date") or "9999", t["title"].casefold()))
                    groups.append(
                        "### %s (%d)\n\n" % (D.STATUS_NAMES[status], len(items))
                        + "\n".join("- " + self._ticket_line(t) for t in items[:40])
                    )
            out += "\n\n## Open tickets\n\n" + "\n\n".join(groups)
        upcoming = sorted(
            (t for t in open_ if t.get("due_date") and t["due_date"] >= self.today),
            key=lambda t: t["due_date"],
        )
        if upcoming:
            out += "\n\n## Upcoming deadlines\n\n" + "\n".join(
                "- %s %s %s" % (t["due_date"], self.key(t), t["title"]) for t in upcoming[:10]
            )
        if done:
            out += "\n\n## Recently finished\n\n" + "\n".join(
                "- %s %s %s" % (self.day_of(t.get("completed_at")) or "", self.key(t), t["title"])
                for t in done[:10]
            )
        meetings = sorted(
            (t for t in tickets if self.is_meeting(t)),
            key=lambda t: self.event_of[t["id"]]["date"],
            reverse=True,
        )
        if meetings:
            out += "\n\n## Meetings\n\n" + "\n".join(
                "- %s %s"
                % (self.event_of[t["id"]]["date"], self._link(self.ticket_note(t["id"]), t["title"]))
                for t in meetings[:10]
            )
        notes = [h for h in self.headers.values() if h["project_id"] == p["id"] and h["type"] in FREE_TYPES]
        if notes:
            out += "\n\n## Notes\n\n" + "\n".join("- " + self._link(h["id"]) for h in notes[:30])
        clients = sorted(
            {
                (t.get("details") or {}).get("client", "").strip()
                for t in tickets
                if isinstance((t.get("details") or {}).get("client"), str)
            }
            - {""}
        )
        if clients:
            out += "\n\n## Clients\n\n" + "\n".join(
                "- " + self._link(self.alias.get(person_key(c)) or D.note_id("person", person_key(c)), c)
                for c in clients
            )
        return out

    def _person(self, note_id, header):
        stored = self.stored.get(note_id) or {}
        names = {header["title"]} | set((stored.get("details") or {}).get("aliases", []))
        keys = {person_key(n) for n in names if person_key(n)}
        lines = []
        aliases = sorted(n for n in names if n != header["title"])
        if aliases:
            lines.append("- **Also called:** " + ", ".join(aliases))
        jobs, tickets = [], []
        for t in self.tickets.values():
            if t["deleted_at"]:
                continue
            details = t.get("details") or {}
            client = details.get("client")
            people = [
                v
                for f in K.ticket_kind(t.get("ticket_type")).fields
                if f.type == "people"
                for v in (details.get(f.key) or [])
            ]
            if isinstance(client, str) and person_key(client) in keys:
                jobs.append(t)
            elif any(isinstance(n, str) and person_key(n) in keys for n in people):
                tickets.append(t)
            elif any(
                person_key(n) and person_key(n) in person_key(t["title"])
                for n in names
                if len(person_key(n)) > 2
            ):
                tickets.append(t)
        out = "\n".join(lines)
        if jobs:
            jobs.sort(key=lambda t: -(t.get("created_at") or 0))
            out += "\n\n## Jobs as client (%d)\n\n" % len(jobs) + "\n".join(
                "- " + self._ticket_line(t) for t in jobs[:30]
            )
        meetings, mentioned = [], []
        for source, n in self.stored.items():
            if source == note_id or source not in self.headers:
                continue
            body_names = {person_key(a) for a in attendees(n["body"])}
            if self.headers[source]["type"] == "meeting" and body_names & keys:
                meetings.append(self.headers[source])
            elif any(len(k) > 2 and k in person_key(n["body"]) for k in keys):
                mentioned.append(self.headers[source])
        if meetings:
            meetings.sort(key=lambda h: h["date"], reverse=True)
            out += "\n\n## Meetings\n\n" + "\n".join(
                "- %s %s" % (h["date"], self._link(h["id"])) for h in meetings[:20]
            )
        if tickets:
            out += "\n\n## Tickets\n\n" + "\n".join("- " + self._ticket_line(t) for t in tickets[:30])
        if mentioned:
            out += "\n\n## Mentioned in\n\n" + "\n".join("- " + self._link(h["id"]) for h in mentioned[:30])
        return out.strip() or "_No tickets, jobs or meetings name them yet._"
