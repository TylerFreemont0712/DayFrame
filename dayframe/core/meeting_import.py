"""Meetings from another calendar (D-119): matching them to events, and the rules that give
their tickets codes. Pure Python; integrations/outlook.py reads Outlook and the Store applies
what plan() decides.

A meeting is {"key", "title", "date", "start", "end", "location", "type", "categories"}. An
event that came from one keeps, under LINK in its details, the key and the values last
imported, so a later import changes only what the owner has not changed since.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from . import domain as D
from . import planning as P
from . import workcodes as WC

LINK = "outlook"
# Event fields an import keeps up to date, and the meeting values they come from.
FIELDS = (
    ("title", "title"),
    ("date", "date"),
    ("start_time", "start"),
    ("end_time", "end"),
    ("location", "location"),
)


def link_of(event):
    found = (event.get("details") or {}).get(LINK)
    return found if isinstance(found, dict) and found.get("key") else None


def snapshot_of(meeting):
    """What an event's link remembers of the meeting it came from."""
    return {"key": meeting["key"], **{key: meeting[key] for _, key in FIELDS}}


def new_event(meeting):
    return {
        "title": meeting["title"],
        "date": meeting["date"],
        "start_time": meeting["start"],
        "end_time": meeting["end"],
        "event_type": meeting["type"],
        "location": meeting["location"],
        "details": {LINK: snapshot_of(meeting)},
    }


def plan(snapshot, meetings, first, last, now):
    """What importing meetings for the dates first..last (ISO, last exclusive) does: a list of
    {"op", "event", "meeting", "patch"} with op "create", "link", "update", "restore" or
    "remove". meetings is everything read, which may reach past those dates; now is a naive
    local time.

    A meeting already imported updates its event where the owner left a field as imported,
    unless its time is on the timesheet. An event the owner put in the Trash keeps its meeting
    out; one the import removed comes back if its meeting does. A new meeting links to an event
    the owner entered for it, or else becomes a new event. An imported event still to come
    whose meeting is gone (cancelled, declined or moved away) is removed; one that has begun,
    or whose time is booked, stays.
    """
    # snapshot() marks Trash records archived; they still keep their meetings out.
    events = [e for e in snapshot.get("event", []) if e.get("deleted_at") or not e.get("archived")]
    booked = {e["ticket_id"] for e in snapshot.get("entry", []) if not e.get("archived")}
    linked = {}
    for event in events:
        link = link_of(event)
        current = linked.get(link["key"]) if link else None
        if link and (not current or (current.get("deleted_at") and not event.get("deleted_at"))):
            linked[link["key"]] = event
    read = {m["key"] for m in meetings}
    ops, done, taken = [], set(), set()
    for meeting in meetings:
        if not first <= meeting["date"] < last or meeting["key"] in done:
            continue
        done.add(meeting["key"])
        event = linked.get(meeting["key"])
        if event and event.get("deleted_at"):
            if link_of(event).get("removed"):
                ops.append(
                    {
                        "op": "restore",
                        "event": event["id"],
                        "meeting": meeting,
                        "patch": changes(event, meeting),
                    }
                )
            continue
        if event:
            patch = {} if event.get("ticket_id") in booked else changes(event, meeting)
            if patch:
                ops.append({"op": "update", "event": event["id"], "meeting": meeting, "patch": patch})
            continue
        match = entered_for(events, meeting, taken)
        if match:
            taken.add(match["id"])
            ops.append({"op": "link", "event": match["id"], "meeting": meeting})
        else:
            ops.append({"op": "create", "meeting": meeting})
    for key, event in linked.items():
        if key in read or event.get("deleted_at") or event.get("ticket_id") in booked:
            continue
        start = _start(event)
        if first <= event["date"] < last and start and start > now:
            ops.append({"op": "remove", "event": event["id"]})
    return ops


def changes(event, meeting):
    """The patch for an imported event: the fields the meeting changed and the owner did not,
    and the link's record of the meeting whenever that changed."""
    link = link_of(event)
    patch = {}
    for field, key in FIELDS:
        if meeting[key] != link.get(key) and (event.get(field) or "") == (link.get(key) or ""):
            patch[field] = meeting[key]
    fresh = {**{k: v for k, v in link.items() if k != "removed"}, **snapshot_of(meeting)}
    if fresh != link:
        patch["details"] = {**event.get("details", {}), LINK: fresh}
    return patch


def entered_for(events, meeting, taken=()):
    """An event the owner entered for this meeting before it was imported: a work event on the
    same day, not linked yet, with the same start and end, or overlapping it with a title one
    contains the other of. Closer titles win."""
    key = WC.title_key(meeting["title"])
    words = set(key.split())
    found = []
    for e in events:
        if (
            e.get("deleted_at")
            or e["id"] in taken
            or link_of(e)
            or e.get("event_type") not in D.TICKET_EVENT_TYPES
            or e["date"] != meeting["date"]
            or not e.get("start_time")
            or not e.get("end_time")
        ):
            continue
        other = WC.title_key(e["title"])
        same_time = e["start_time"] == meeting["start"] and e["end_time"] == meeting["end"]
        overlaps = e["start_time"] < meeting["end"] and meeting["start"] < e["end_time"]
        if same_time or (overlaps and other and key and (other in key or key in other)):
            found.append((same_time, other == key, len(words & set(other.split())), e))
    if not found:
        return None
    return max(found, key=lambda f: f[:3])[3]


def _start(event):
    if not event.get("start_time"):
        return None
    return datetime.fromisoformat(event["date"] + "T" + event["start_time"])


def book_from(today):
    """The first day ended meetings are booked automatically: this week's Sunday, so a week
    already sent to the company timesheet never changes."""
    return P.sunday(today).isoformat() if isinstance(today, date) else today


def to_book(snapshot, now, first):
    """Imported meetings that ended on or after first (an ISO date), are not on the timesheet
    yet and whose codes the rules decide, oldest first: the ones booked without asking. A
    meeting whose automatic booking was undone is held and left to Book past events."""
    found = []
    for event in P.bookable_events(snapshot, now):
        link = link_of(event)
        if not link or link.get("hold") or event["date"] < first:
            continue
        ticket = WC.work_ticket(snapshot, "event", event)
        if ticket and not WC.missing(snapshot, ticket):
            found.append(event)
    return found


# Codes ------------------------------------------------------------------------------------


def title_labels(snapshot, title, categories=()):
    """Labels that book work codes (D-106) and appear in the title as a word of their own, such
    as ACME in "【ACME】Review", or as one of the meeting's Outlook categories."""
    names = {}
    for code in snapshot.get("workcode", []):
        if code.get("archived"):
            continue
        for name in code.get("labels") or ():
            if name.casefold() != D.MEETING_LABEL.casefold():
                names.setdefault(name.casefold(), name)
    text = (title or "").casefold()
    chosen = {c.strip().casefold() for c in categories or ()}
    found = []
    for key, name in sorted(names.items()):
        # Short Latin names such as "QA" would match too much; CJK names have no spaces.
        long_enough = len(key) >= (3 if key.isascii() else 2)
        if key in chosen or (
            long_enough and re.search(r"(?<![0-9a-z])" + re.escape(key) + r"(?![0-9a-z])", text)
        ):
            found.append(name)
    return found


def series_codes(snapshot, title, ticket_id=""):
    """{"pj_code", "task_code"}: the codes the latest other event ticket with the same title
    (numbers and punctuation aside, so the next 第5回 follows 第4回) was given as its own."""
    key = WC.title_key(title)
    if not key:
        return {}
    library = {c["id"] for c in snapshot.get("workcode", []) if not c.get("archived")}
    earlier = [
        t
        for t in snapshot.get("ticket", [])
        if t["id"] != ticket_id
        and t.get("ticket_type") == D.EVENT_TICKET
        and not t.get("deleted_at")
        and WC.title_key(t["title"]) == key
        and (t.get("pj_code") in library or t.get("task_code") in library)
    ]
    if not earlier:
        return {}
    latest = max(earlier, key=lambda t: (t.get("created_at") or 0, t["id"]))
    return {k: latest[k] for k in ("pj_code", "task_code") if latest.get(k) in library}


def ticket_patch(snapshot, ticket, meeting):
    """What a meeting's ticket (a record or a work_ticket draft) gains from the rules: labels
    its title or categories name, and for a code its rules still leave unset, the code its
    earlier meetings of the same title were given."""
    patch = {}
    labels = list(ticket.get("labels") or [])
    have = {x.casefold() for x in labels}
    added = [
        x
        for x in title_labels(snapshot, meeting["title"], meeting.get("categories"))
        if x.casefold() not in have
    ]
    if added:
        labels += added
        patch["labels"] = labels
    found = WC.ticket_codes(snapshot, {**ticket, "labels": labels})
    series = series_codes(snapshot, meeting["title"], ticket.get("id", ""))
    for key, field in (("pj", "pj_code"), ("task", "task_code")):
        if not found[key] and series.get(field):
            patch[field] = series[field]
    return patch
