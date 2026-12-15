"""Event and ticket kinds: the type-specific fields each kind keeps in `details`.

A kind lists its fields once; the details form in the UI is built from that list and
`clean_details` checks the values. Keys a kind does not know are kept untouched, so a
device that knows fewer fields never drops what a newer one saved. Phase 1 of
docs/status/FEATURE_PLAN.md fills in the event kinds' fields and summaries.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, time
from typing import Callable

from . import planning

FIELD_TYPES = (
    "text",
    "long_text",
    "year",
    "date",
    "time",
    "number",
    "money",
    "url",
    "choice",
    "checklist",
    "people",
)


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    type: str = "text"
    help: str = ""
    choices: tuple = ()  # ((value, label), ...) for "choice"
    maximum: int = 500

    def __post_init__(self):
        if self.type not in FIELD_TYPES:
            raise ValueError("Unknown field type: " + self.type)


@dataclass(frozen=True)
class Kind:
    key: str
    name: str
    color: str = ""
    fields: tuple = ()
    # describe(record, today) -> a short line such as "Turns 61", or "".
    describe: Callable | None = None

    def field(self, key):
        return next((f for f in self.fields if f.key == key), None)


EVENT_KINDS = {key: Kind(key, name, color) for key, name, color in planning.EVENT_TYPES}


def _translation_fields():
    from . import translation as TR

    return (
        Field("client", "Client", help="Who the job is for; DayFrame remembers their translation project."),
        Field("direction", "Direction", "choice", choices=TR.DIRECTIONS),
        Field(
            "document_type", "Document type", "choice", choices=tuple((k, n) for k, n, _ in TR.DOCUMENT_TYPES)
        ),
        Field("characters", "Source characters", "number"),
        # The keys keep their LocForge-era names: they are stored on synced tickets (D-130).
        Field("locforge_project", "Translation project"),
        Field(
            "locforge_document",
            "Document",
            "number",
            help="The document's number in the translation workbench.",
        ),
        Field("segments", "Lines", "number"),
        Field("translated", "Lines translated", "number"),
        Field("approved", "Lines approved", "number"),
        Field("qa_issues", "QA issues", "number"),
        Field("delivered", "Delivered", "date"),
    )


def _describe_translation(record, today):
    from . import translation as TR

    return TR.describe(record, today)


EMAIL_STATES = (
    ("draft", "To write"),
    ("sent", "Sent, waiting"),
    ("waiting", "Waiting for a reply"),
    ("received", "Received, to answer"),
    ("replied", "Replied"),
    ("done", "Done"),
)
ADMIN_STATES = (
    ("todo", "To do"),
    ("waiting", "Waiting on someone"),
    ("submitted", "Submitted"),
    ("approved", "Approved"),
    ("rejected", "Rejected"),
    ("done", "Done"),
)
# Details states that mean the ticket is waiting on someone else (the Current view's Waiting).
WAITING_STATES = ("sent", "waiting", "submitted")


def _describe_state(states, who_field):
    names = dict(states)

    def describe(record, today):
        details = record.get("details") or {}
        state = details.get("state", "")
        if not state:
            return ""
        text = names.get(state, state)
        people = details.get(who_field) or []
        if people and state in WAITING_STATES + ("received",):
            text += (" · " if state == "received" else " on ") + ", ".join(people)
        follow = details.get("follow_up", "")
        if follow and state in WAITING_STATES:
            text += " · follow up " + (follow[5:] if follow[:4] == str(today)[:4] else follow)
        return text

    return describe


TICKET_KINDS = {
    "task": Kind("task", "Task"),
    # A work event (D-110): its date, times and place stay on the calendar event it is.
    "event": Kind("event", "Event", "#6d9fea"),
    "translation": Kind(
        "translation", "Translation", "#7c9ef0", _translation_fields(), _describe_translation
    ),
    "email": Kind(
        "email",
        "Email",
        "#6cc4b0",
        (
            Field("state", "State", "choice", choices=EMAIL_STATES),
            Field("with", "With", "people", help="Who the email is from or to."),
            Field("subject", "Subject"),
            Field("sent", "Sent or received", "date"),
            Field("follow_up", "Follow up on", "date", help="When to chase a reply that has not come."),
            Field("reference", "Where it is", help="Mail folder, thread link or message id.", maximum=1000),
        ),
        _describe_state(EMAIL_STATES, "with"),
    ),
    "admin": Kind(
        "admin",
        "Administrative",
        "#c7a06b",
        (
            Field("state", "State", "choice", choices=ADMIN_STATES),
            Field("requester", "Asked by or approver", "people"),
            Field("reference", "Reference", help="A form, request or claim number."),
            Field("system", "Where it is filed", help="The system, folder or office it goes to."),
            Field("follow_up", "Follow up on", "date"),
        ),
        _describe_state(ADMIN_STATES, "requester"),
    ),
}


def event_kind(key):
    """The kind for an event type; unknown types behave as a plain event."""
    return EVENT_KINDS.get(key) or EVENT_KINDS["event"]


def ticket_kind(key):
    return TICKET_KINDS.get(key) or TICKET_KINDS["task"]


def is_empty(value):
    return value is None or value == "" or value == []


def clean_value(field, value):
    """The stored form of one value, or ValueError naming the field."""

    def fail(reason="is not valid"):
        raise ValueError(field.label + " " + reason + ".")

    kind = field.type
    if kind in ("text", "long_text", "url"):
        limit = 10_000 if kind == "long_text" else field.maximum
        if not isinstance(value, str) or len(value) > limit:
            fail("is too long")
        value = value.strip()
        if kind == "url" and value and not value.lower().startswith(("https://", "http://")):
            fail("must start with https://")
        return value
    if kind == "year":
        if type(value) is not int or not 1800 <= value <= 2200:
            fail("must be a year between 1800 and 2200")
        return value
    if kind == "date":
        try:
            if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                fail("must be a date (yyyy-mm-dd)")
        except ValueError:
            fail("must be a date (yyyy-mm-dd)")
        return value
    if kind == "time":
        try:
            if not isinstance(value, str) or len(value) != 5:
                fail("must be a time (HH:mm)")
            time.fromisoformat(value)
        except ValueError:
            fail("must be a time (HH:mm)")
        return value
    if kind in ("number", "money"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            fail("must be a number")
        if kind == "money" and value < 0:
            fail("cannot be negative")
        return value
    if kind == "choice":
        if value not in [v for v, _ in field.choices]:
            fail("must be one of the listed choices")
        return value
    if kind == "checklist":
        if not isinstance(value, list) or len(value) > 200:
            fail("has too many steps")
        for item in value:
            if (
                not isinstance(item, dict)
                or set(item) != {"text", "done"}
                or not isinstance(item["done"], bool)
                or not isinstance(item["text"], str)
                or not item["text"].strip()
                or len(item["text"]) > 1000
            ):
                fail("has an invalid step")
        return value
    if kind == "people":
        if not isinstance(value, list) or len(value) > 50:
            fail("lists too many people")
        names = [n.strip() for n in value if isinstance(n, str)]
        if len(names) != len(value) or any(not n or len(n) > 100 for n in names):
            fail("has an invalid name")
        return names
    fail()


def clean_details(kind, details):
    """Check the fields a kind knows, drop the empty ones, and keep keys it does not know."""
    if not isinstance(details, dict):
        raise ValueError("Invalid details.")
    result = {}
    for key, value in details.items():
        field = kind.field(key)
        if field is None:
            result[key] = value
        elif not is_empty(value):
            result[key] = clean_value(field, value)
    return result


def summary(kind, record, today):
    """A kind's one-line summary of a record, or "" when it has none."""
    if not kind.describe:
        return ""
    try:
        return kind.describe(record, today) or ""
    except (KeyError, TypeError, ValueError):
        # Details written by another device may not match this kind's expectations.
        return ""
