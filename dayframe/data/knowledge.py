"""Knowledge's search index, its bounded reads and the Markdown folder import (D-120).

The index is an SQLite FTS5 table with the trigram tokenizer, so English and Japanese both
match on parts of words, in a cache file in the profile (knowledge-index.db) outside backups
and sync. It holds every note as the Brain shows it (generated part and the owner's text) and
is brought up to date by comparing each note's text with what was indexed. Results stay small
on purpose: a search returns short snippets, a read one section or a bounded piece with where
to continue, so a small local model or an MCP client keeps its context for the question.
No Qt here: the window, the local AI and the MCP server share this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath

from ..core import domain as D
from ..core import knowledge as KN

INDEX_FILE = "knowledge-index.db"
INDEX_VERSION = "1"
READ_CHARS = 3000
MAX_READ_CHARS = 12000
MAX_IMPORT_BYTES = 2_000_000
# A note's text is stored and synced in one record (D.validate allows 100,000 characters).
MAX_NOTE_CHARS = 100_000


KnowledgeError = KN.KnowledgeError


def private_tags(settings):
    return [t for t in settings.get("knowledgePrivateTags", ["private"]) if t]


def brain(store, public=False, now_ms=None, snapshot=None):
    """The Brain for the signed-in account as it is now (or as snapshot, a Store.snapshot()
    the caller already has, shows it)."""
    snapshot = snapshot if snapshot is not None else store.snapshot()
    return KN.Brain(
        snapshot,
        store.note_texts(),
        store.activity(),
        now_ms,
        private_tags(snapshot["settings"]),
        public,
    )


class Index:
    """The search index in one cache file. Safe to use from the window and a worker thread."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA busy_timeout=5000")
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            row = self.db.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            if not row or row[0] != INDEX_VERSION:
                self.db.execute("DROP TABLE IF EXISTS docs")
                self.db.execute("DROP TABLE IF EXISTS chunks")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS docs(account TEXT, id TEXT, hash TEXT, PRIMARY KEY(account, id))"
            )
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING "
                "fts5(account UNINDEXED, id UNINDEXED, heading, body, start UNINDEXED, tokenize='trigram')"
            )
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('version', ?)", (INDEX_VERSION,))

    def close(self):
        with self.lock:
            self.db.close()

    def refresh(self, brain, account):
        """Index every note of the Brain whose text changed, and forget notes that are gone.
        Returns how many notes changed."""
        texts = {}
        for note_id in brain.headers:
            text = brain.text(note_id)
            if text is not None:
                texts[note_id] = text
        hashes = {k: hashlib.sha1(v.encode("utf-8")).hexdigest() for k, v in texts.items()}
        with self.lock:
            known = dict(self.db.execute("SELECT id, hash FROM docs WHERE account=?", (account,)).fetchall())
            changed = 0
            self.db.execute("BEGIN")
            try:
                for note_id in set(known) - set(hashes):
                    self._forget(account, note_id)
                    changed += 1
                for note_id, digest in hashes.items():
                    if known.get(note_id) == digest:
                        continue
                    self._forget(account, note_id)
                    title = brain.headers[note_id]["title"]
                    for heading, start, piece in KN.chunks(texts[note_id]) or [("", 0, title)]:
                        self.db.execute(
                            "INSERT INTO chunks(account, id, heading, body, start) VALUES(?,?,?,?,?)",
                            (account, note_id, _heading(title, heading), piece, start),
                        )
                    self.db.execute(
                        "INSERT INTO docs(account, id, hash) VALUES(?,?,?)", (account, note_id, digest)
                    )
                    changed += 1
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return changed

    def ensure(self, brain, account):
        """Bring the index up to date for brain once (a Brain does not change)."""
        with self.lock:
            if getattr(self, "_fresh", None) is not brain:
                self.refresh(brain, account)
                self._fresh = brain

    def _forget(self, account, note_id):
        self.db.execute("DELETE FROM docs WHERE account=? AND id=?", (account, note_id))
        self.db.execute("DELETE FROM chunks WHERE account=? AND id=?", (account, note_id))

    def search(self, brain, account, query, limit=8, kinds=None):
        """The best matching pieces, at most two per note, among the Brain's notes (so a
        public Brain never returns a private note): [{"id", "title", "type", "date",
        "heading", "snippet", "at"}]. at is where the piece starts, for read(offset=at)."""
        words = KN.terms(query)
        if not words:
            return []
        limit = max(1, min(int(limit or 8), 20))
        long = [w for w in words if len(w) >= 3]
        short = [w for w in words if len(w) < 3]
        with self.lock:
            if long:
                expression = " OR ".join('"%s"' % w.replace('"', '""') for w in long)
                rows = self.db.execute(
                    "SELECT id, heading, body, start, bm25(chunks, 0, 0, 3.0, 1.0, 0) AS rank FROM chunks "
                    "WHERE chunks MATCH ? AND account=? ORDER BY rank LIMIT 400",
                    (expression, account),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT id, heading, body, start, 0 FROM chunks WHERE account=? AND ("
                    + " OR ".join("instr(lower(body || ' ' || heading), ?) > 0" for _ in short)
                    + ") LIMIT 600",
                    (account, *short),
                ).fetchall()
        scored = []
        for note_id, heading, body, start, rank in rows:
            header = brain.headers.get(note_id)
            if header is None or (kinds and header["type"] not in kinds):
                continue
            haystack = (heading + " " + body).casefold()
            found = sum(1 for w in words if w in haystack)
            if not found:
                continue
            # More of the words first, then the owner's own notes, then FTS5's ranking.
            scored.append((-found, header["type"] not in KN.FREE_TYPES, rank, note_id, heading, body, start))
        scored.sort(key=lambda s: s[:3])
        out, per_note = [], {}
        for _, _, _, note_id, heading, body, start in scored:
            if per_note.get(note_id, 0) >= 2:
                continue
            per_note[note_id] = per_note.get(note_id, 0) + 1
            header = brain.headers[note_id]
            out.append(
                {
                    "id": note_id,
                    "title": header["title"],
                    "type": header["type"],
                    "date": header["date"],
                    "heading": heading,
                    "snippet": KN.snippet(KN.scrub(body) if brain.public else body, words),
                    "at": start,
                }
            )
            if len(out) >= limit:
                break
        return out


# Claude's proposals wait as files here until DayFrame moves them into its Review queue: the MCP
# server never writes the database (D-125).
REVIEW_INBOX = "review-inbox"
MAX_WAITING = 200
MAX_REVIEW_FILE = 300_000


def send_for_review(root, account_id, item):
    """Leave a review item ({"source", "summary", "proposals"}) for DayFrame; returns its id."""
    folder = Path(root) / REVIEW_INBOX
    folder.mkdir(parents=True, exist_ok=True)
    if sum(1 for _ in folder.glob("*.json")) >= MAX_WAITING:
        raise KnowledgeError("Too many proposals are waiting; the owner needs to open DayFrame first.")
    review_id = str(uuid.uuid4())
    record = {
        **item,
        "id": review_id,
        "account": account_id,
        "created_at": int(datetime.now().timestamp() * 1000),
    }
    text = json.dumps(record, ensure_ascii=False)
    if len(text) > MAX_REVIEW_FILE:
        raise KnowledgeError("That proposal is too large; split it.")
    partial = folder / (review_id + ".part")
    partial.write_text(text, encoding="utf-8")
    partial.replace(folder / (review_id + ".json"))
    return review_id


def waiting_reviews(root, account_id):
    """[(path, item)] left for this account, oldest first. Unreadable files are skipped."""
    folder = Path(root) / REVIEW_INBOX
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            if path.stat().st_size > MAX_REVIEW_FILE:
                continue
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(item, dict) and item.get("account") == account_id:
            found.append((path, item))
    return found


class Reader:
    """What a model may read of Knowledge: one Brain, searched through the index. The local AI
    gets the whole Brain, Claude a public one (D-125)."""

    def __init__(self, brain, index, account):
        self.brain = brain
        self.index = index
        self.account = account

    def search(self, query, limit=8, kinds=None):
        self.index.ensure(self.brain, self.account)
        return self.index.search(self.brain, self.account, query, limit, kinds)

    def read(self, reference, section="", offset=0, max_chars=READ_CHARS):
        return read(self.brain, reference, section, offset, max_chars)

    def listing(self, kind="", tag="", project="", since="", until="", limit=40):
        return listing(self.brain, kind, tag, project, since, until, limit)

    def resolve(self, reference):
        return self.brain.resolve(reference)

    def summary(self):
        """How many notes of each type, the folders and the most used tags."""
        counts = {}
        for h in self.brain.headers.values():
            counts[h["type"]] = counts.get(h["type"], 0) + 1
        folders = sorted({h["folder"] for h in self.brain.headers.values() if h["folder"]})
        return {
            "notes": counts,
            "folders": folders[:40],
            "tags": [{"tag": t, "notes": n} for t, n in self.brain.tags()[:30]],
            "today": self.brain.today,
        }


def _heading(title, heading):
    """Title > heading for a piece, without repeating a top heading that is the title."""
    if not heading:
        return title
    return heading if heading == title or heading.startswith(title + " > ") else title + " > " + heading


def read(brain, reference, section="", offset=0, max_chars=READ_CHARS):
    """A bounded piece of a note: the section whose heading contains section, or the text from
    offset. {"id", "title", "type", "headings", "text", "offset", "next_offset", "length"};
    next_offset is None at the end."""
    note_id = brain.resolve(reference)
    if note_id is None:
        raise KnowledgeError("There is no note called %s." % reference)
    text = brain.text(note_id)
    header = brain.headers[note_id]
    parts = KN.sections(text)
    max_chars = max(200, min(int(max_chars or READ_CHARS), MAX_READ_CHARS))
    end = len(text)
    offset = max(0, min(int(offset or 0), len(text)))
    if section:
        wanted = str(section).casefold()
        match = next((p for p in parts if p[0] and wanted in p[0].casefold()), None)
        if match is None:
            raise KnowledgeError("%s has no section called %s." % (header["title"], section))
        heading, start, _piece = match
        offset = start
        depth = heading.count(" > ")
        later = [p for p in parts if p[1] > start and p[0].count(" > ") <= depth]
        end = later[0][1] if later else len(text)
    stop = min(end, offset + max_chars)
    if stop < end:
        cut = text.rfind("\n", offset + max_chars // 2, stop)
        stop = cut + 1 if cut > 0 else stop
    return {
        "id": note_id,
        "title": header["title"],
        "type": header["type"],
        "headings": [p[0] for p in parts if p[0]][:40],
        "text": text[offset:stop],
        "offset": offset,
        "next_offset": stop if stop < end else None,
        "length": len(text),
    }


def listing(brain, kind="", tag="", project="", since="", until="", limit=40):
    """Notes by type, tag, project (name, key or id), and date range, newest first:
    [{"id", "title", "type", "date", "tags"}]."""
    project_id = None
    if project:
        found = brain.resolve(project)
        if not found or not found.startswith("project:"):
            raise KnowledgeError("There is no project called %s." % project)
        project_id = found.partition(":")[2]
    if kind and kind not in KN.TYPE_NAMES:
        raise KnowledgeError("Note types are " + ", ".join(KN.TYPE_NAMES) + ".")
    notes = brain.notes(kind or None, tag, project_id, since, until)
    return [
        {k: h[k] for k in ("id", "title", "type", "date", "tags")}
        | ({"private": True} if h["private"] else {})
        for h in notes[: max(1, min(int(limit or 40), 200))]
    ]


# Import ------------------------------------------------------------------------------------------


def _folder(parts):
    """A folder path DayFrame accepts (D.note_fields) from a file's folder names."""
    cleaned = []
    for part in parts:
        name = " ".join(re.sub(r'[\\:*?"<>|\x00-\x1f]', " ", part).split()).strip(" .")
        if name and name not in (".", ".."):
            cleaned.append(name[:60])
    return "/".join(cleaned)[: D.MAX_FOLDER].strip("/ ")


def _created(fields, full):
    for key in ("created", "date", "created_at"):
        value = fields.get(key)
        if isinstance(value, str) and value:
            try:
                moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00").replace(" ", "T"))
                return int(moment.timestamp() * 1000), moment.date().isoformat()
            except ValueError:
                continue
    stamp = full.stat().st_mtime
    return int(stamp * 1000), datetime.fromtimestamp(stamp).date().isoformat()


def import_plan(root, snapshot):
    """What Import a Markdown folder… would do with a folder: (notes, skipped). notes are
    payloads for Store.import_notes: free notes in the same folder path with their title, tags,
    creation time and text, and DayFrame's old ticket notes added to their tickets' notes.
    skipped lists [path, reason] for notes left out. Dot folders and names that suggest
    secrets are never read."""
    root = Path(root).expanduser()
    if not root.is_dir():
        raise KnowledgeError("Choose a folder of Markdown notes.")
    root = root.resolve()
    keys = {}
    for t in snapshot["ticket"]:
        project = next((p for p in snapshot["project"] if p["id"] == t["project_id"]), {})
        keys[project.get("project_key", "T") + "-" + t["id"][:6].upper()] = t
    notes, skipped = [], []
    for folder, dirs, files in os.walk(root):
        base = Path(folder).relative_to(root)
        dirs[:] = sorted(d for d in dirs if not KN.private_name(d))
        for name in sorted(files):
            if not name.lower().endswith(".md"):
                continue
            relative = (base / name).as_posix()
            if KN.private_name(name):
                skipped.append([relative, "private name"])
                continue
            full = Path(folder) / name
            try:
                if full.stat().st_size > MAX_IMPORT_BYTES:
                    skipped.append([relative, "larger than 2 MB"])
                    continue
                with open(full, encoding="utf-8", errors="replace", newline="") as handle:
                    text = handle.read().replace("\r\n", "\n")
            except OSError as exc:
                skipped.append([relative, str(exc)])
                continue
            fields, body = KN.split_frontmatter(text)
            title = " ".join(KN.note_title(relative, fields, body).split())[:500] or PurePosixPath(name).stem
            lines = body.lstrip("\n").splitlines()
            if lines and KN.HEADING.match(lines[0]) and KN.HEADING.match(lines[0]).group(2).strip() == title:
                body = "\n".join(lines[1:]).lstrip("\n")
            body = unicodedata.normalize("NFC", body).strip() + "\n"
            if len(body) > MAX_NOTE_CHARS:
                skipped.append([relative, "longer than 100,000 characters"])
                continue
            tags = fields.get("tags") or []
            tags = [tags] if isinstance(tags, str) else list(tags)
            tags = [t for t in KN.clean_tags(tags) if t.casefold() not in ("dayframe",)][:30]
            created, day = _created(fields, full)
            key = next(iter(KN.ticket_keys(PurePosixPath(name).stem[:20])), None)
            if key and key in keys and PurePosixPath(name).stem.startswith(key):
                notes.append(
                    {
                        "id": D.note_id("ticket", keys[key]["id"]),
                        "append": True,
                        "title": key + " " + keys[key]["title"],
                        "heading": "From " + relative,
                        "text": body if body.strip() else "(empty)",
                    }
                )
                continue
            notes.append(
                {
                    "title": title,
                    "body": body,
                    "note_type": "note",
                    "folder": _folder(base.parts),
                    "tags": [t for t in tags if t.casefold() not in ("ticket",)],
                    "created_at": created,
                    "date": day,
                    "details": {"source_path": relative},
                }
            )
    return notes, skipped
