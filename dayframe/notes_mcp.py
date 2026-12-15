"""Knowledge for Claude and other MCP clients: ``python -m dayframe.notes_mcp`` (D-125).

A Model Context Protocol server over standard input and output (one JSON-RPC 2.0 message per
line). It opens DayFrame's database read-only, never migrating or writing it, and serves the
Brain without private notes (marked private, or tagged with a private tag) and with anything
that looks like a password or key hidden, plus today's state, tickets, the calendar and time
reports read-only. Results stay short on purpose: snippets, one section or a bounded piece.
Proposals (write_note, create_ticket, update_ticket) are left as files in the profile's
review-inbox folder, which DayFrame moves into its Review queue for the owner to apply or
skip. No Qt; it works whether the DayFrame window is open or not.

Example client entry (Settings > Integrations > Knowledge copies one):
    {"command": "<checkout>/.venv/Scripts/python.exe",
     "args": ["-m", "dayframe.notes_mcp", "--data-dir", "<profile folder>"],
     "env": {"PYTHONPATH": "<checkout>"}}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .core import knowledge as KN
from .data import knowledge as KD
from .data.store import Store
from .integrations import assistant as A

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_RESULT_CHARS = 16000
INDEX_FILE = "knowledge-index-mcp.db"
NOTE_TYPES = ", ".join(KN.TYPE_NAMES)
# Read-only tools of the local assistant that Claude may use as they are.
LIVE_TOOLS = ("overview", "find_tickets", "get_ticket", "calendar", "time_report")
READ_ONLY = {"readOnlyHint": True}

NOTE_TOOLS = [
    {
        "name": "search_notes",
        "description": "Search Knowledge, the owner's notes in DayFrame, for words or a phrase in any "
        "language. Every ticket, meeting, working day, week, month, project and person has a note, "
        "so this also finds what happened when. Returns short snippets; read_note reads more.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "type": {"type": "string", "description": "Only notes of this type: " + NOTE_TYPES},
                "limit": {
                    "type": "integer",
                    "description": "At most this many results (default 8, up to 20)",
                },
            },
            "required": ["query"],
        },
        "annotations": READ_ONLY,
    },
    {
        "name": "read_note",
        "description": "Read part of a note: one section by heading, or the text from an offset. A "
        "note is named by its id, its title, a ticket key, a date (2026-12-11 is that day's note), a "
        "month (2026-12), or a person's or project's name. Long notes come in pieces; next_offset "
        "continues where a piece ended.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note": {"type": "string"},
                "section": {"type": "string", "description": "A heading in the note"},
                "offset": {"type": "integer"},
                "max_chars": {"type": "integer", "description": "Up to 12000 (default 3000)"},
            },
            "required": ["note"],
        },
        "annotations": READ_ONLY,
    },
    {
        "name": "list_notes",
        "description": "List notes by type, tag, project and date range, newest first. Without any of "
        "them it says how many notes there are of each type and lists the folders and the most used tags.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "description": NOTE_TYPES},
                "tag": {"type": "string", "description": "A tag, without #"},
                "project": {"type": "string", "description": "A project's name or key"},
                "since": {"type": "string", "description": "YYYY-MM-DD"},
                "until": {"type": "string", "description": "YYYY-MM-DD"},
                "limit": {"type": "integer", "description": "Up to 200 (default 40)"},
            },
        },
        "annotations": READ_ONLY,
    },
]


# The assistant's write tools; here each proposal goes to the owner's Review queue (D-125).
PROPOSE_TOOLS = ("write_note", "create_ticket", "update_ticket")
REVIEW_NOTE = (
    " Nothing changes until the owner applies it in DayFrame's Review queue. Never put passwords or "
    "other secrets in notes."
)


def live_tools():
    """The assistant's read-only tools, described the way MCP lists tools."""
    return [
        {
            "name": name,
            "description": A.TOOLS[name]["description"] + " Read-only.",
            "inputSchema": A.TOOLS[name]["parameters"],
            "annotations": READ_ONLY,
        }
        for name in LIVE_TOOLS
    ]


def propose_tools():
    """The proposal tools, described the way MCP lists tools. Pictures are left out: they come
    from screenshots and images the local AI saw in the same answer, which Claude has not."""
    tools = []
    for name in PROPOSE_TOOLS:
        schema = dict(A.TOOLS[name]["parameters"])
        schema["properties"] = {k: v for k, v in schema["properties"].items() if k != "pictures"}
        tools.append(
            {"name": name, "description": A.TOOLS[name]["description"] + REVIEW_NOTE, "inputSchema": schema}
        )
    return tools


class Knowledge:
    """The workspace as Claude may see it, read again whenever the database changed."""

    def __init__(self, root, account=""):
        self.store = Store.reader(root)
        self.store.use_account(account)
        self.index = KD.Index(Path(root) / INDEX_FILE)
        self._version = None
        self._snapshot = None
        self._reader = None

    def close(self):
        self.index.close()
        self.store.db.close()

    def fresh(self):
        """(snapshot, Reader over the public Brain), built again after any change."""
        # data_version changes whenever another connection (the DayFrame window) commits.
        version = self.store.db.execute("PRAGMA data_version").fetchone()[0]
        if version != self._version or self._reader is None:
            self._snapshot = self.store.snapshot()
            brain = KD.brain(self.store, public=True, snapshot=self._snapshot)
            self._reader = KD.Reader(brain, self.index, self.store.account["id"])
            self._version = version
        return self._snapshot, self._reader


def call_tool(knowledge, name, args):
    """A tool's result as a dict; raises KD.KnowledgeError for problems the caller can fix."""
    snapshot, reader = knowledge.fresh()
    if name == "search_notes":
        limit = max(1, min(int(args.get("limit") or 8), 20))
        kind = str(args.get("type") or "").strip().lower()
        found = reader.search(str(args.get("query") or ""), limit, [kind] if kind else None)
        return {"count": len(found), "results": [{"note": r.pop("id"), **r} for r in found]}
    if name == "read_note":
        found = reader.read(
            args.get("note"),
            args.get("section") or "",
            args.get("offset") or 0,
            args.get("max_chars") or KD.READ_CHARS,
        )
        found["note"] = found.pop("id")
        return found
    if name == "list_notes":
        filters = {k: str(args.get(k) or "").strip() for k in ("type", "tag", "project", "since", "until")}
        if not any(filters.values()):
            return reader.summary()
        found = reader.listing(
            filters["type"].lower(),
            filters["tag"].lstrip("#"),
            filters["project"],
            filters["since"],
            filters["until"],
            args.get("limit") or 40,
        )
        return {"count": len(found), "notes": [{"note": n.pop("id"), **n} for n in found]}
    if name in PROPOSE_TOOLS:
        return propose(knowledge, reader, snapshot, name, args)
    if name in LIVE_TOOLS:
        result = A.run_tool(A.Context(snapshot), name, args)
        if "error" in result:
            raise KD.KnowledgeError(result["error"])
        return result
    raise KD.KnowledgeError("There is no tool called %s." % name)


def scrubbed(value):
    """value with every text in it passed through KN.scrub (ticket descriptions and comments
    from the live tools can hold secrets too)."""
    if isinstance(value, str):
        return KN.scrub(value)
    if isinstance(value, dict):
        return {k: scrubbed(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrubbed(v) for v in value]
    return value


def propose(knowledge, reader, snapshot, name, args):
    """Run one of the assistant's write tools and leave what it proposes for the Review queue."""
    ctx = A.Context(snapshot, knowledge=reader)
    result = A.run_tool(ctx, name, args)
    if "error" in result:
        raise KD.KnowledgeError(result["error"])
    if not ctx.proposals:
        return result
    proposals = []
    for p in ctx.proposals:
        payload = dict(p["payload"])
        if "source" in payload:
            payload["source"] = "Claude"
        if p["method"] == "note.save" and "body" in payload and p["record_id"] not in reader.brain.stored:
            # A note Claude wrote waits in the Inbox until the owner files it.
            payload["inbox"] = 1
        proposals.append(
            {
                "method": p["method"],
                "payload": payload,
                "summary": p["summary"],
                "kind": p["kind"],
                "record_id": p["record_id"],
            }
        )
    KD.send_for_review(
        knowledge.store.root,
        knowledge.store.account["id"],
        {"source": "Claude", "summary": proposals[0]["summary"], "proposals": proposals},
    )
    result = {k: v for k, v in result.items() if k != "status"}
    result["status"] = "waiting in DayFrame's Review queue for the owner"
    return result


def bounded(result):
    """The result as text for the client: secrets hidden and cut at MAX_RESULT_CHARS."""
    text = json.dumps(scrubbed(result), ensure_ascii=False, indent=1, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n…(cut: ask for less, or read a section)"
    return text


def handle(knowledge, message):
    """The response to one JSON-RPC message, or None for a notification."""
    method = message.get("method")
    ident = message.get("id")
    params = message.get("params") or {}
    if ident is None:
        return None

    def reply(result):
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def fail(code, text):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": text}}

    if method == "initialize":
        asked = params.get("protocolVersion")
        return reply(
            {
                "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "dayframe-knowledge", "version": __version__},
                "instructions": "DayFrame's Knowledge: the owner's notes and a note for every ticket, "
                "meeting, working day, week, month, project and person, plus tickets, the calendar and "
                "time. Search first, then read only the sections you need; results are short on "
                "purpose and next_offset continues a long note. Private notes are never shown.",
            }
        )
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": NOTE_TOOLS + live_tools() + propose_tools()})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return fail(-32602, "arguments must be an object")
        try:
            result = call_tool(knowledge, name, args)
        except (KD.KnowledgeError, OSError, ValueError, TypeError, KeyError) as exc:
            return reply({"content": [{"type": "text", "text": str(exc)}], "isError": True})
        return reply({"content": [{"type": "text", "text": bounded(result)}], "isError": False})
    return fail(-32601, "Unknown method: %s" % method)


def serve(knowledge, reader, writer):
    """Answer messages from reader (bytes lines) on writer (bytes) until the input ends."""
    for raw in reader:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            batch = message if isinstance(message, list) else [message]
            answers = [a for a in (handle(knowledge, m) for m in batch if isinstance(m, dict)) if a]
            if not answers:
                continue
            response = answers if isinstance(message, list) else answers[0]
        writer.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        writer.flush()


def default_profile():
    """The DayFrame profile folder (the stable TimeManager path, docs/operations/BRANDING.md)."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "TimeManager"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "TimeManager"


def main(argv=None):
    parser = argparse.ArgumentParser(description="DayFrame Knowledge server (MCP over stdio, read-only)")
    parser.add_argument("--data-dir", type=Path, default=None, help="The DayFrame profile folder")
    parser.add_argument("--account", default="", help="Account name, when the profile has several")
    args = parser.parse_args(argv)
    try:
        knowledge = Knowledge(args.data_dir or default_profile(), args.account)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from exc
    try:
        serve(knowledge, sys.stdin.buffer, sys.stdout.buffer)
    finally:
        knowledge.close()


if __name__ == "__main__":
    main()
