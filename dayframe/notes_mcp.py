"""Notes server for other tools: ``python -m dayframe.notes_mcp --vault FOLDER``.

A Model Context Protocol server over standard input and output (one JSON-RPC 2.0 message
per line), so an MCP client such as Claude Code or Claude Desktop can search and read the
same Obsidian vault the Notes page and the local AI use, with the same private-folder rules
and the same small, bounded results. It writes only with --allow-write, and then only new
notes and additions in DayFrame's folder. No Qt and no DayFrame database: it reads the vault
and keeps its own search index.

Example client entry:
    {"command": "<checkout>/.venv/Scripts/python.exe",
     "args": ["-m", "dayframe.notes_mcp", "--vault", "<vault folder>"]}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .integrations import notes as N

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_RESULT_CHARS = 16000

TOOLS = [
    {
        "name": "search_notes",
        "description": "Search the owner's notes (an Obsidian vault) for words or a phrase, in any "
        "language. Returns short snippets with each note's path and heading; read_note reads more.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "folder": {"type": "string", "description": "Only notes in this vault folder"},
                "limit": {
                    "type": "integer",
                    "description": "At most this many results (default 8, up to 20)",
                },
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "read_note",
        "description": "Read part of a note: one section by heading, or the text from an offset. "
        "Long notes come in pieces; next_offset continues where a piece ended.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note": {"type": "string", "description": "The note's path or name"},
                "section": {"type": "string", "description": "A heading in the note"},
                "offset": {"type": "integer"},
                "max_chars": {"type": "integer", "description": "Up to 12000 (default 3000)"},
            },
            "required": ["note"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "list_notes",
        "description": "List notes and folders in the vault, by path or the most recently changed first.",
        "inputSchema": {
            "type": "object",
            "properties": {"folder": {"type": "string"}, "recent": {"type": "boolean"}},
        },
        "annotations": {"readOnlyHint": True},
    },
]
WRITE_TOOL = {
    "name": "write_note",
    "description": "Create a note in DayFrame's folder of the vault, or add to an existing note with "
    "append_to. Never put passwords or other secrets in notes.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "text": {"type": "string", "description": "Markdown"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "append_to": {"type": "string", "description": "Path or name of a note to add to"},
            "heading": {"type": "string"},
        },
        "required": ["text"],
    },
}


def default_index():
    """The index file in the DayFrame profile folder (the stable TimeManager path), kept apart
    from the desktop app's own index so the two never wait on each other."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "TimeManager" / "notes-index-mcp.db"


def call_tool(vault, name, args, allow_write=False):
    """A tool's result as a dict; raises N.NotesError for problems the caller can fix."""
    if name == "search_notes":
        limit = max(1, min(int(args.get("limit") or 8), 20))
        found = vault.search(args.get("query", ""), limit, args.get("folder", ""))
        return {"count": len(found), "results": found}
    if name == "read_note":
        return vault.read(
            args.get("note"),
            args.get("section") or "",
            args.get("offset") or 0,
            args.get("max_chars") or N.READ_CHARS,
        )
    if name == "list_notes":
        folder = args.get("folder") or ""
        found = vault.notes(folder, 100, bool(args.get("recent")))
        out = {
            "count": len(found),
            "notes": [{k: n[k] for k in ("path", "title", "modified")} for n in found],
        }
        if not folder:
            out["folders"] = vault.folders()[:100]
        return out
    if name == "write_note" and allow_write:
        text = str(args.get("text") or "").strip()
        if not text:
            raise N.NotesError("Say what the note should contain.")
        if args.get("append_to"):
            path, _ = vault.append(args["append_to"], text, str(args.get("heading") or ""))
            return {"appended": path}
        title = " ".join(str(args.get("title") or "").split())
        if not title:
            raise N.NotesError("Give the note a title.")
        path = vault.new_path(title)
        vault.write(
            path,
            vault.compose(
                title, text, ["dayframe"] + list(args.get("tags") or []), source="DayFrame notes server"
            ),
        )
        return {"created": path}
    raise N.NotesError("There is no tool called %s." % name)


def bounded(result):
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n…(cut: ask for less, or read a section)"
    return text


def handle(vault, message, allow_write=False):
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
                "serverInfo": {"name": "dayframe-notes", "version": __version__},
                "instructions": "Search first, then read only the sections you need. Results are "
                "short on purpose; next_offset continues a long note.",
            }
        )
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": TOOLS + ([WRITE_TOOL] if allow_write else [])})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return fail(-32602, "arguments must be an object")
        try:
            result = call_tool(vault, name, args, allow_write)
        except (N.NotesError, OSError, ValueError, TypeError) as exc:
            return reply({"content": [{"type": "text", "text": str(exc)}], "isError": True})
        return reply({"content": [{"type": "text", "text": bounded(result)}], "isError": False})
    return fail(-32601, "Unknown method: %s" % method)


def serve(vault, reader, writer, allow_write=False):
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
            answers = [a for a in (handle(vault, m, allow_write) for m in batch if isinstance(m, dict)) if a]
            if not answers:
                continue
            response = answers if isinstance(message, list) else answers[0]
        writer.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        writer.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description="DayFrame notes server (MCP over stdio)")
    parser.add_argument("--vault", required=True, type=Path, help="The Obsidian vault folder")
    parser.add_argument("--index", type=Path, default=None, help="Search index file (kept outside the vault)")
    parser.add_argument("--exclude", action="append", default=[], help="Folder name or path to leave out")
    parser.add_argument("--folder", default="DayFrame", help="Folder for notes written with --allow-write")
    parser.add_argument("--allow-write", action="store_true", help="Offer write_note")
    args = parser.parse_args(argv)
    try:
        vault = N.Vault(args.vault, args.index or default_index(), args.exclude, args.folder)
    except N.NotesError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from exc
    try:
        serve(vault, sys.stdin.buffer, sys.stdout.buffer, args.allow_write)
    finally:
        vault.close()


if __name__ == "__main__":
    main()
