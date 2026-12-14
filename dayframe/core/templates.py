"""Ticket templates: the built-in translation and administrative templates, templates the
owner saved (ticket_templates records), and turning a template into ticket payloads.

A template's texts may hold {placeholders} such as {document} or {client}; the template
dialog and the assistant fill them in. A template can create child tickets, so one step
sets up a whole job: the translation, its review, delivery and the wait for feedback.
No Qt and no SQLite here.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from . import kinds as K

GROUPS = ("Translation", "Admin", "General", "Saved")
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
# Friendly names for the placeholders the built-in templates use.
FIELD_NAMES = {
    "document": "Document",
    "client": "Client",
    "subject": "Subject",
    "person": "Who",
    "title": "Title",
    "language": "Languages",
}


def _steps(*texts):
    return [{"text": text, "done": False} for text in texts]


BUILTIN = (
    # Translation --------------------------------------------------------------------------
    {
        "key": "translation-piece",
        "group": "Translation",
        "name": "Translation piece",
        "help": "One document to translate, from reading the source to delivery.",
        "ticket_type": "translation",
        "title": "Translate: {document}",
        "description": "Translation of {document} for {client}.",
        "priority": "high",
        "labels": ["translation"],
        "estimate_min": 120,
        "due_in_days": 3,
        "details": {"client": "{client}"},
        "checklist": _steps(
            "Read the source and check the scope",
            "Set up the translation project and glossary",
            "Translate",
            "Self-review against the source",
            "Run QA",
            "Export and deliver",
        ),
    },
    {
        "key": "translation-review",
        "group": "Translation",
        "name": "Review a translation",
        "help": "Proofread someone else's translation and return comments.",
        "ticket_type": "translation",
        "title": "Review: {document}",
        "description": "Review of the translation of {document} for {client}.",
        "priority": "medium",
        "labels": ["translation", "review"],
        "estimate_min": 60,
        "due_in_days": 2,
        "details": {"client": "{client}"},
        "checklist": _steps(
            "Compare against the source",
            "Check terminology against the glossary",
            "Check numbers, names and dates",
            "Return comments",
        ),
    },
    {
        "key": "translation-terms",
        "group": "Translation",
        "name": "Terminology and glossary",
        "help": "Collect and confirm terms before a job starts.",
        "title": "Terminology: {client}",
        "description": "Terms to collect and confirm for {client}.",
        "priority": "medium",
        "labels": ["translation", "glossary"],
        "estimate_min": 45,
        "checklist": _steps(
            "Collect the terms from the source",
            "Confirm the preferred translations",
            "Add them to the glossary in Translate",
        ),
    },
    {
        "key": "translation-job",
        "group": "Translation",
        "name": "Translation job with follow-ups",
        "help": "A translation with its scope check, review, delivery and the wait for feedback "
        "as child tickets.",
        "ticket_type": "translation",
        "title": "Translation job: {document}",
        "description": "Translation job for {client}: {document}.",
        "priority": "high",
        "labels": ["translation"],
        "estimate_min": 0,
        "due_in_days": 5,
        "details": {"client": "{client}"},
        "children": [
            {
                "title": "Confirm scope and deadline with {client}",
                "ticket_type": "email",
                "details": {"state": "draft", "with": ["{client}"], "subject": "{document}"},
                "estimate_min": 10,
                "due_in_days": 0,
            },
            {
                "title": "Translate {document}",
                "ticket_type": "translation",
                "details": {"client": "{client}"},
                "estimate_min": 120,
                "due_in_days": 3,
            },
            {"title": "Review {document}", "estimate_min": 30, "due_in_days": 4, "labels": ["review"]},
            {
                "title": "Deliver {document} to {client}",
                "ticket_type": "email",
                "details": {"state": "draft", "with": ["{client}"], "subject": "{document}"},
                "estimate_min": 10,
                "due_in_days": 5,
            },
            {
                "title": "Wait for feedback on {document}",
                "ticket_type": "email",
                "details": {"state": "waiting", "with": ["{client}"], "subject": "{document}"},
                "due_in_days": 8,
            },
        ],
    },
    {
        "key": "translation-delivery",
        "group": "Translation",
        "name": "Deliver a translation",
        "help": "Send the finished file and confirm it arrived.",
        "ticket_type": "email",
        "title": "Deliver: {document}",
        "description": "Send the finished translation of {document} to {client}.",
        "priority": "high",
        "labels": ["translation", "delivery"],
        "estimate_min": 15,
        "due_in_days": 1,
        "details": {"state": "draft", "with": ["{client}"], "subject": "{document}"},
        "checklist": _steps("Export the final file", "Attach it and send", "Confirm it was received"),
    },
    # Administrative ---------------------------------------------------------------------
    {
        "key": "email-waiting",
        "group": "Admin",
        "name": "Waiting for an email reply",
        "help": "You sent something and are waiting; follow up if nothing arrives by the due date.",
        "ticket_type": "email",
        "title": "Waiting: {subject}",
        "description": "Waiting for a reply from {person} about {subject}.",
        "priority": "medium",
        "labels": ["email", "waiting"],
        "estimate_min": 5,
        "due_in_days": 3,
        "details": {"state": "waiting", "with": ["{person}"], "subject": "{subject}"},
        "checklist": _steps("Follow up if there is no reply by the due date", "Note the answer"),
    },
    {
        "key": "email-received",
        "group": "Admin",
        "name": "Email received, action needed",
        "help": "An email that asks you to do something.",
        "ticket_type": "email",
        "title": "Reply: {subject}",
        "description": "{person} asked about {subject}.",
        "priority": "medium",
        "labels": ["email"],
        "estimate_min": 20,
        "due_in_days": 1,
        "details": {"state": "received", "with": ["{person}"], "subject": "{subject}"},
        "checklist": _steps("Note what is asked", "Do the work", "Reply"),
    },
    {
        "key": "email-send",
        "group": "Admin",
        "name": "Send an email or document",
        "help": "Something to write and send.",
        "ticket_type": "email",
        "title": "Send: {subject}",
        "description": "Send {subject} to {person}.",
        "priority": "medium",
        "labels": ["email"],
        "estimate_min": 20,
        "due_in_days": 1,
        "details": {"state": "draft", "with": ["{person}"], "subject": "{subject}"},
        "checklist": _steps(
            "Draft it", "Attach the files", "Send", "Add a waiting ticket if a reply is needed"
        ),
    },
    {
        "key": "approval",
        "group": "Admin",
        "name": "Request an approval",
        "help": "Ask for an approval and track the decision.",
        "ticket_type": "admin",
        "title": "Approval: {subject}",
        "description": "Approval of {subject} from {person}.",
        "priority": "medium",
        "labels": ["admin", "approval"],
        "estimate_min": 20,
        "due_in_days": 5,
        "details": {"state": "todo", "requester": ["{person}"]},
        "checklist": _steps("Prepare the request", "Send it", "Wait for the decision", "Record the outcome"),
    },
    {
        "key": "meeting-follow-up",
        "group": "Admin",
        "name": "Meeting follow-up",
        "help": "Notes, the summary to send and tickets for the actions.",
        "ticket_type": "admin",
        "title": "Follow up: {subject}",
        "description": "Follow-up for the meeting about {subject}.",
        "priority": "medium",
        "labels": ["admin", "meeting"],
        "estimate_min": 30,
        "due_in_days": 1,
        "details": {"state": "todo"},
        "checklist": _steps("Write up the notes", "Send the summary", "Create tickets for the actions"),
    },
    {
        "key": "expense",
        "group": "Admin",
        "name": "Expense or receipt",
        "help": "Submit an expense and see it approved.",
        "ticket_type": "admin",
        "title": "Expense: {subject}",
        "description": "Expense claim for {subject}.",
        "priority": "low",
        "labels": ["admin", "expense"],
        "estimate_min": 15,
        "due_in_days": 7,
        "details": {"state": "todo"},
        "checklist": _steps("Collect the receipt", "Enter the claim", "Submit it", "Check it was approved"),
    },
    {
        "key": "paperwork",
        "group": "Admin",
        "name": "Paperwork or filing",
        "help": "A form to fill in, sign, file or hand in.",
        "ticket_type": "admin",
        "title": "Paperwork: {subject}",
        "description": "",
        "priority": "low",
        "labels": ["admin"],
        "estimate_min": 20,
        "details": {"state": "todo"},
        "checklist": _steps("Fill it in", "Sign or get it signed", "Hand it in or file it"),
    },
    # General ----------------------------------------------------------------------------
    {
        "key": "bug",
        "group": "General",
        "name": "Bug",
        "help": "Something that does not work as it should.",
        "title": "{title}",
        "description": "Steps to reproduce:\n\nExpected:\n\nActual:\n",
        "priority": "high",
        "labels": ["bug"],
        "estimate_min": 60,
        "checklist": _steps("Reproduce it", "Find the cause", "Fix it", "Check the fix"),
    },
    {
        "key": "research",
        "group": "General",
        "name": "Research and write up",
        "help": "Find something out and keep the answer in a note.",
        "title": "Research: {subject}",
        "description": "What to find out about {subject}.",
        "priority": "medium",
        "labels": ["research"],
        "estimate_min": 60,
        "checklist": _steps("Collect sources", "Write up what was found", "Save it as a note"),
    },
)


def saved(record):
    """A ticket_templates record in the shape of a built-in template."""
    return {
        "key": "saved:" + record["id"],
        "id": record["id"],
        "group": "Saved",
        "name": record["name"],
        "help": record["description"][:200],
        "ticket_type": record["ticket_type"] or "task",
        "title": record["title"] or record["name"],
        "description": record["description"],
        "priority": record["priority"],
        "labels": list(record["labels"]),
        "estimate_min": record["estimate_min"],
        "details": dict(record["details"]),
        "checklist": [dict(step) for step in record["checklist"]],
        "children": [dict(child) for child in record["children"]],
        "project_id": record["project_id"],
    }


def all_templates(snapshot, project_id=""):
    """Built-in templates, then saved ones (those for this project or for every project)."""
    stored = [
        saved(r)
        for r in snapshot.get("template", [])
        if not r["archived"] and (not r["project_id"] or not project_id or r["project_id"] == project_id)
    ]
    return [dict(t) for t in BUILTIN] + sorted(stored, key=lambda t: t["name"].casefold())


def find(snapshot, key):
    key = str(key or "").strip()
    folded = key.casefold()
    for template in all_templates(snapshot):
        if template["key"] == key or template["name"].casefold() == folded:
            return template
    return None


def _texts(template):
    yield template.get("title", "")
    yield template.get("description", "")
    for step in template.get("checklist", []):
        yield step["text"]
    for value in (template.get("details") or {}).values():
        if isinstance(value, str):
            yield value
        elif isinstance(value, list):
            yield from (v for v in value if isinstance(v, str))
    for child in template.get("children", []):
        yield from _texts(child)


def placeholders(template):
    """The {names} a template needs, in order of first use."""
    found = []
    for text in _texts(template):
        for name in PLACEHOLDER.findall(text):
            if name not in found:
                found.append(name)
    return found


def field_name(name):
    return FIELD_NAMES.get(name, name.replace("_", " ").capitalize())


def fill(value, values):
    """value with its {placeholders} replaced; unknown ones become "" and leftover spaces go."""
    if isinstance(value, str):
        text = PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), "")).strip(), value)
        return re.sub(r"[ \t]{2,}", " ", text).strip(" :–-") if PLACEHOLDER.search(value) else text
    if isinstance(value, list):
        filled = [fill(v, values) for v in value]
        return [v for v in filled if v != ""] if all(isinstance(v, str) for v in value) else filled
    if isinstance(value, dict):
        return {k: fill(v, values) for k, v in value.items()}
    return value


def _details(kind_key, details, values):
    kind = K.ticket_kind(kind_key)
    filled = {k: v for k, v in fill(details or {}, values).items() if not K.is_empty(v)}
    return K.clean_details(kind, filled)


def _due(today, days, given=""):
    if given:
        return given
    if days is None:
        return ""
    return (date.fromisoformat(today) + timedelta(days=int(days))).isoformat()


def instantiate(template, values, project_id, today, due_date="", parent_id="", new_id=None):
    """Ticket payloads for ticket.create_many: the template's ticket first, then its
    children with parent_id set. due_date overrides the template's relative due date for
    the main ticket; children keep their offsets, moved by the same amount."""
    new_id = new_id or (lambda: uuid.uuid4().hex)
    values = {k: str(v) for k, v in (values or {}).items()}
    title = fill(template.get("title", ""), values) or template["name"]
    main_due = _due(today, template.get("due_in_days"), due_date)
    shift = 0
    if due_date and template.get("due_in_days") is not None:
        shift = (date.fromisoformat(due_date) - date.fromisoformat(_due(today, template["due_in_days"]))).days
    kind = template.get("ticket_type") or "task"
    main = {
        "id": new_id(),
        "project_id": project_id,
        "title": title[:500],
        "description": fill(template.get("description", ""), values),
        "priority": template.get("priority", "medium"),
        "labels": list(template.get("labels", [])),
        "estimate_min": template.get("estimate_min", 0),
        "checklist": [
            {"text": fill(s["text"], values), "done": False} for s in template.get("checklist", [])
        ],
        "ticket_type": kind,
        "details": _details(kind, template.get("details"), values),
        "due_date": main_due,
    }
    if parent_id:
        main["parent_id"] = parent_id
    tickets = [main]
    for child in template.get("children", []):
        child_kind = child.get("ticket_type") or "task"
        days = child.get("due_in_days")
        child_due = ""
        if days is not None:
            child_due = (date.fromisoformat(today) + timedelta(days=int(days) + shift)).isoformat()
        tickets.append(
            {
                "id": new_id(),
                "project_id": project_id,
                "parent_id": main["id"],
                "title": (fill(child["title"], values) or "Step")[:500],
                "priority": child.get("priority", main["priority"]),
                "labels": list(child.get("labels", main["labels"])),
                "estimate_min": child.get("estimate_min", 0),
                "ticket_type": child_kind,
                "details": _details(child_kind, child.get("details"), values),
                "due_date": child_due,
            }
        )
    return tickets


def from_ticket(ticket, children, name=""):
    """A ticket_templates payload that recreates this ticket and its children's titles."""
    return {
        "name": (name or ticket["title"])[:200],
        "project_id": ticket["project_id"],
        "ticket_type": ticket.get("ticket_type") or "task",
        "title": ticket["title"],
        "description": ticket["description"],
        "priority": ticket["priority"],
        "labels": list(ticket["labels"]),
        "estimate_min": ticket["estimate_min"],
        "checklist": [{"text": s["text"], "done": False} for s in ticket["checklist"]],
        "details": {},
        "children": [{"title": c["title"], "estimate_min": c["estimate_min"]} for c in children[:50]],
    }
