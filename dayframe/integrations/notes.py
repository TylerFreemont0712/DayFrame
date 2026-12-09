"""The owner's notes: an Obsidian vault (a folder of Markdown files) that DayFrame indexes,
searches, reads and adds to.

The vault stays the source of truth: DayFrame never moves or renames notes and writes only
new notes, appended sections and edits the owner makes on the Notes page. A search index (an
SQLite FTS5 table with the trigram tokenizer, so Japanese and English both match on parts of
words) lives in a cache file in the profile, outside the vault and outside backups and sync.

Results are kept small on purpose: a search returns short snippets with their note and
heading, and reading returns one section or a bounded piece with where to continue, so a
small local model (or any MCP client) can find what it needs without filling its context.

Folders and files whose names suggest secrets (passwords, credentials and the like), dot
folders such as .obsidian and .trash, and the folders the owner excludes are never indexed,
read or written. No Qt here: the window, the assistant and the MCP server share this module.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path, PurePosixPath

SUFFIX = ".md"
# Folders that hold Obsidian's own files, deleted notes or other tools' data.
SKIP_FOLDERS = {".obsidian", ".trash", ".git", ".stfolder", "node_modules"}
# Names that suggest secrets: such folders and files are never indexed or sent to a model.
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
MAX_FILE_BYTES = 2_000_000
CHUNK_CHARS = 1200
SNIPPET_CHARS = 320
READ_CHARS = 3000
MAX_READ_CHARS = 12000
REFRESH_EVERY = 20.0
# 2: tags are cleaned (no #, front matter strings split, no duplicates) for the tag list.
INDEX_VERSION = "2"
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
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")
TICKET_KEY = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-[0-9A-F]{6}\b")
CJK = re.compile(r"[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]")
WORD = re.compile(r"[\w぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]+(?:[-'.][\w]+)*")
MARKS = re.compile(r"(?m)^\s{0,3}(?:#{1,6}\s+|[-*+]\s+\[[ xX]\]\s+|[-*+>]\s+)|\*\*|__|`+|~~")
UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f#^\[\]]')


class NotesError(ValueError):
    """A notes problem the owner or the model can act on, worded for them."""


def private(name, extra=()):
    """Whether a folder or file name is kept out: dot folders, Obsidian's own folders, names
    that suggest secrets, and the owner's excluded names."""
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
    """Tags without # or duplicates (Obsidian's tags ignore case); a front matter string may
    hold several, split by commas or spaces."""
    found = {}
    for value in values:
        for tag in re.split(r"[,\s]+", str(value)):
            tag = tag.strip().lstrip("#").strip("/")
            if tag and tag.casefold() not in found:
                found[tag.casefold()] = tag
    return list(found.values())


def note_title(path, fields, body):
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


def snippet(text, words, size=SNIPPET_CHARS):
    """About size characters of text around the first word found, on one line, with the
    Markdown marks (headings, emphasis, list bullets, link brackets) taken out."""
    plain = MARKS.sub("", WIKILINK.sub(lambda m: m.group(2) or m.group(1), text))
    flat = " ".join(plain.split())
    folded = flat.casefold()
    hits = [folded.find(w) for w in words if folded.find(w) >= 0]
    at = min(hits) if hits else 0
    start = max(0, at - size // 3)
    piece = flat[start : start + size]
    return ("…" if start else "") + piece + ("…" if start + size < len(flat) else "")


def safe_name(title):
    """A file name for a note title that Windows, Linux and Obsidian all accept."""
    name = UNSAFE.sub(" ", unicodedata.normalize("NFC", title or ""))
    name = " ".join(name.split()).strip(" .")[:90]
    return name or "Untitled"


def wikilinks(text):
    """The note names that [[links]] in text point to, in order."""
    return list(dict.fromkeys(m.group(1).strip() for m in WIKILINK.finditer(text)))


def ticket_keys(text):
    return list(dict.fromkeys(TICKET_KEY.findall(text or "")))


def load(full):
    """A note's text exactly as stored, line endings included."""
    with open(full, encoding="utf-8", errors="replace", newline="") as handle:
        return handle.read()


def heading_path(title, heading):
    """Title > heading for a piece, without repeating a top heading that is the title."""
    if not heading:
        return title
    return heading if heading == title or heading.startswith(title + " > ") else title + " > " + heading


class Vault:
    """One vault and its index. Safe to use from the window and from a worker thread."""

    def __init__(self, root, index_path, exclude=(), write_folder="DayFrame"):
        self.root = Path(root).expanduser()
        if not str(root).strip() or not self.root.is_dir():
            raise NotesError(
                "The notes folder %s does not exist. Choose it in Settings > Integrations." % root
            )
        self.root = self.root.resolve()
        self.extra = {
            unicodedata.normalize("NFKC", e).strip().strip("/\\").casefold() for e in exclude if e.strip()
        }
        self.write_folder = "/".join(
            safe_name(p) for p in re.split(r"[\\/]+", write_folder or "") if p.strip()
        )
        self.index_path = Path(index_path)
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.index_path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA busy_timeout=5000")
        self.refreshed_at = 0.0
        self.skipped = 0
        self._prepare()

    def close(self):
        with self.lock:
            self.db.close()

    # Index ---------------------------------------------------------------------------------

    def _prepare(self):
        signature = "|".join([INDEX_VERSION, str(self.root), ",".join(sorted(self.extra))])
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            row = self.db.execute("SELECT value FROM meta WHERE key='signature'").fetchone()
            if not row or row[0] != signature:
                self.db.execute("DROP TABLE IF EXISTS files")
                self.db.execute("DROP TABLE IF EXISTS chunks")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER, "
                "title TEXT, tags TEXT, links TEXT)"
            )
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING "
                "fts5(path UNINDEXED, heading, body, start UNINDEXED, tokenize='trigram')"
            )
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('signature', ?)", (signature,))

    def excluded(self, relative):
        """Whether a vault-relative path is kept out (any of its parts)."""
        parts = PurePosixPath(relative).parts
        if any(private(p, self.extra) for p in parts):
            return True
        folded = "/".join(parts).casefold()
        return any(folded == e or folded.startswith(e + "/") for e in self.extra if "/" in e)

    def walk(self):
        """(relative path, full path) for every note that may be indexed."""
        skipped = 0
        for folder, dirs, files in os.walk(self.root):
            base = Path(folder).relative_to(self.root).as_posix()
            base = "" if base == "." else base
            keep = []
            for d in dirs:
                if self.excluded((base + "/" + d).lstrip("/")):
                    skipped += 1
                else:
                    keep.append(d)
            dirs[:] = sorted(keep)
            for name in sorted(files):
                if not name.lower().endswith(SUFFIX):
                    continue
                relative = (base + "/" + name).lstrip("/")
                if self.excluded(relative):
                    skipped += 1
                    continue
                yield relative, Path(folder) / name
        self.skipped = skipped

    def refresh(self, force=False):
        """Bring the index up to date with the vault: new, changed and removed notes. Cheap when
        nothing changed; skipped when it ran in the last REFRESH_EVERY seconds."""
        with self.lock:
            if not force and time.monotonic() - self.refreshed_at < REFRESH_EVERY:
                return 0
            seen = {}
            for relative, full in self.walk():
                try:
                    stat = full.stat()
                except OSError:
                    continue
                seen[relative] = (full, stat.st_mtime, stat.st_size)
            known = {r[0]: (r[1], r[2]) for r in self.db.execute("SELECT path, mtime, size FROM files")}
            changed = 0
            self.db.execute("BEGIN")
            try:
                for path in set(known) - set(seen):
                    self._forget(path)
                    changed += 1
                for path, (full, mtime, size) in seen.items():
                    if known.get(path) == (mtime, size):
                        continue
                    self._forget(path)
                    self._index(path, full, mtime, size)
                    changed += 1
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.refreshed_at = time.monotonic()
            return changed

    def _forget(self, path):
        self.db.execute("DELETE FROM files WHERE path=?", (path,))
        self.db.execute("DELETE FROM chunks WHERE path=?", (path,))

    def _index(self, path, full, mtime, size):
        text = ""
        if size <= MAX_FILE_BYTES:
            try:
                text = load(full)
            except OSError:
                return
        fields, body = split_frontmatter(text)
        title = note_title(path, fields, body)
        tags = fields.get("tags") or []
        tags = [tags] if isinstance(tags, str) else list(tags)
        tags = clean_tags(tags + re.findall(r"(?<![\w#])#[\w/\-]+", body)[:20])[:30]
        self.db.execute(
            "INSERT INTO files(path, mtime, size, title, tags, links) VALUES(?,?,?,?,?,?)",
            (path, mtime, size, title, ",".join(tags), "\n".join(wikilinks(body)[:50])),
        )
        offset = len(text) - len(body)
        # The title goes with every piece so a search for it finds the note.
        for heading, start, piece in chunks(body) or [("", 0, "")]:
            self.db.execute(
                "INSERT INTO chunks(path, heading, body, start) VALUES(?,?,?,?)",
                (path, heading_path(title, heading), piece, offset + start),
            )

    def stats(self):
        self.refresh()
        with self.lock:
            notes = self.db.execute("SELECT count(*), coalesce(sum(size),0) FROM files").fetchone()
        return {"notes": notes[0], "bytes": notes[1], "skipped": self.skipped}

    # Reading -------------------------------------------------------------------------------

    def search(self, query, limit=8, folder=""):
        """The best matching pieces, at most two per note: [{"path", "title", "heading",
        "snippet", "at"}]. at is where the piece starts, for read(path, offset=at)."""
        self.refresh()
        words = terms(query)
        if not words:
            return []
        limit = max(1, min(int(limit or 8), 20))
        folder = self._folder(folder)
        long = [w for w in words if len(w) >= 3]
        short = [w for w in words if len(w) < 3]
        with self.lock:
            if long:
                expression = " OR ".join('"%s"' % w.replace('"', '""') for w in long)
                rows = self.db.execute(
                    "SELECT c.path, c.heading, c.body, c.start, bm25(chunks, 0, 3.0, 1.0, 0) AS rank, f.title "
                    "FROM chunks c JOIN files f ON f.path = c.path WHERE chunks MATCH ? ORDER BY rank LIMIT 200",
                    (expression,),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT c.path, c.heading, c.body, c.start, 0, f.title FROM chunks c "
                    "JOIN files f ON f.path = c.path WHERE "
                    + " OR ".join("instr(lower(c.body || ' ' || c.heading), ?) > 0" for _ in short)
                    + " LIMIT 400",
                    short,
                ).fetchall()
        scored = []
        for path, heading, body, start, rank, title in rows:
            if folder and not path.startswith(folder + "/"):
                continue
            haystack = (heading + " " + body).casefold()
            found = sum(1 for w in words if w in haystack)
            if not found:
                continue
            # More of the words found first, then FTS5's own ranking.
            scored.append((-found, rank, path, heading, body, start, title))
        scored.sort(key=lambda s: (s[0], s[1]))
        out, per_note = [], {}
        for _, _, path, heading, body, start, title in scored:
            if per_note.get(path, 0) >= 2:
                continue
            per_note[path] = per_note.get(path, 0) + 1
            out.append(
                {
                    "path": path,
                    "title": title,
                    "heading": heading,
                    "snippet": snippet(body, words),
                    "at": start,
                }
            )
            if len(out) >= limit:
                break
        return out

    def resolve(self, reference):
        """The vault-relative path of a note from its path (with or without .md) or its name."""
        reference = str(reference or "").strip().replace("\\", "/").strip("/")
        if not reference:
            raise NotesError("Say which note.")
        if reference.lower().endswith(SUFFIX):
            reference = reference[: -len(SUFFIX)]
        candidate = reference + SUFFIX
        if not self.excluded(candidate) and self._inside(candidate).is_file():
            return candidate
        self.refresh()
        folded = reference.casefold()
        with self.lock:
            rows = self.db.execute("SELECT path, title FROM files").fetchall()
        for match in (
            lambda p, t: p[: -len(SUFFIX)].casefold() == folded,
            lambda p, t: PurePosixPath(p).stem.casefold() == folded,
            lambda p, t: t.casefold() == folded,
            lambda p, t: folded in p.casefold(),
        ):
            found = [p for p, t in rows if match(p, t)]
            if found:
                return sorted(found, key=len)[0]
        raise NotesError("There is no note called %s." % reference)

    def _inside(self, relative):
        full = (self.root / relative).resolve()
        try:
            full.relative_to(self.root)
        except ValueError as exc:
            raise NotesError("That note is outside the notes folder.") from exc
        return full

    def _folder(self, folder):
        folder = str(folder or "").replace("\\", "/").strip("/")
        if folder and self.excluded(folder):
            raise NotesError("That folder is private.")
        return folder

    def text(self, reference):
        """(path, whole text) of a note."""
        path = self.resolve(reference)
        if self.excluded(path):
            raise NotesError("That note is private.")
        full = self._inside(path)
        if full.stat().st_size > MAX_FILE_BYTES:
            raise NotesError("That note is too large to read here.")
        return path, load(full)

    def read(self, reference, section="", offset=0, max_chars=READ_CHARS):
        """A bounded piece of a note: the section whose heading contains section, or the text
        from offset. {"path", "title", "headings", "text", "offset", "next_offset", "length"};
        next_offset is None at the end."""
        path, text = self.text(reference)
        fields, body = split_frontmatter(text)
        title = note_title(path, fields, body)
        max_chars = max(200, min(int(max_chars or READ_CHARS), MAX_READ_CHARS))
        lead = len(text) - len(body)
        parts = sections(body)
        end = len(text)
        if section:
            wanted = str(section).casefold()
            match = next((p for p in parts if p[0] and wanted in p[0].casefold()), None)
            if match is None:
                raise NotesError("%s has no section called %s." % (path, section))
            heading, start, piece = match
            offset = lead + start
            depth = heading.count(" > ")
            later = [p for p in parts if p[1] > start and p[0].count(" > ") <= depth]
            end = lead + later[0][1] if later else len(text)
        offset = max(lead if not offset else 0, min(int(offset or 0), len(text)))
        stop = min(end, offset + max_chars)
        if stop < end:
            cut = text.rfind("\n", offset + max_chars // 2, stop)
            stop = cut + 1 if cut > 0 else stop
        return {
            "path": path,
            "title": title,
            "headings": [p[0] for p in parts if p[0]][:40],
            "text": text[offset:stop],
            "offset": offset,
            "next_offset": stop if stop < end else None,
            "length": len(text),
        }

    def notes(self, folder="", limit=200, recent=False, tag=""):
        """Notes under folder, and with tag (or a tag nested in it, such as meeting/weekly for
        meeting) when given: [{"path", "title", "modified", "size", "tags"}], by path or newest
        first."""
        self.refresh()
        folder = self._folder(folder)
        wanted = tag.strip().lstrip("#").casefold()
        with self.lock:
            rows = self.db.execute("SELECT path, title, mtime, size, tags FROM files").fetchall()
        found = []
        for p, t, m, s, tags in rows:
            tags = [x for x in (tags or "").split(",") if x]
            if folder and not p.startswith(folder + "/"):
                continue
            if wanted and not any(
                x.casefold() == wanted or x.casefold().startswith(wanted + "/") for x in tags
            ):
                continue
            found.append(
                {
                    "path": p,
                    "title": t,
                    "modified": datetime.fromtimestamp(m).strftime("%Y-%m-%d %H:%M"),
                    "size": s,
                    "mtime": m,
                    "tags": tags,
                }
            )
        found.sort(key=(lambda n: -n["mtime"]) if recent else (lambda n: n["path"].casefold()))
        return found[: max(1, int(limit))]

    def tags(self):
        """[(tag, count)] for every tag in the vault's notes, most used first, then by name."""
        self.refresh()
        with self.lock:
            rows = self.db.execute("SELECT tags FROM files").fetchall()
        counts, spellings = {}, {}
        for (text,) in rows:
            for tag in (text or "").split(","):
                if tag:
                    key = tag.casefold()
                    counts[key] = counts.get(key, 0) + 1
                    spelled = spellings.setdefault(key, {})
                    spelled[tag] = spelled.get(tag, 0) + 1
        # A tag shows as most notes spell it, in lower case when that is a tie.
        names = {k: max(v, key=lambda t, v=v: (v[t], t == t.lower())) for k, v in spellings.items()}
        return sorted(
            ((names[k], n) for k, n in counts.items()), key=lambda item: (-item[1], item[0].casefold())
        )

    def folders(self):
        """Every folder that holds notes, by path."""
        names = set()
        for note in self.notes(limit=100000):
            parts = PurePosixPath(note["path"]).parts[:-1]
            for i in range(1, len(parts) + 1):
                names.add("/".join(parts[:i]))
        return sorted(names, key=str.casefold)

    def backlinks(self, reference):
        """Notes whose [[links]] point at this note."""
        path = self.resolve(reference)
        stem = PurePosixPath(path).stem.casefold()
        with self.lock:
            rows = self.db.execute("SELECT path, links FROM files").fetchall()
        return [p for p, links in rows if p != path and stem in {x.casefold() for x in links.split("\n")}]

    # Writing -------------------------------------------------------------------------------

    def new_path(self, title, folder=None):
        """A free path for a new note in folder (the DayFrame folder unless given)."""
        folder = self._folder(self.write_folder if folder is None else folder)
        base = (folder + "/" if folder else "") + safe_name(title)
        path, n = base + SUFFIX, 2
        while self._inside(path).exists():
            path, n = "%s %d%s" % (base, n, SUFFIX), n + 1
        if self.excluded(path):
            raise NotesError("DayFrame does not write notes in private folders.")
        return path

    def compose(self, title, text, tags=(), source="DayFrame", when=None):
        """A new note's text: front matter (created, source, tags), the title and the body."""
        when = when or datetime.now()
        tags = [re.sub(r"[^\w/\-]", "-", t.strip().lstrip("#")) for t in tags if str(t).strip()]
        lines = ["---", "created: " + when.strftime("%Y-%m-%dT%H:%M"), "source: " + source]
        if tags:
            lines.append("tags: [" + ", ".join(dict.fromkeys(tags)) + "]")
        lines += ["---", "", "# " + " ".join(str(title).split()), "", str(text).strip(), ""]
        return "\n".join(lines)

    def write(self, path, text, expected=None):
        """Write a note's whole text. expected is the text it must still have (None: it must
        not exist yet, "" for any), so an edit never overwrites a change made meanwhile.
        Returns the text it had before (None for a new note)."""
        path = str(path).replace("\\", "/").strip("/")
        if not path.lower().endswith(SUFFIX) or self.excluded(path):
            raise NotesError("DayFrame writes only Markdown notes outside private folders.")
        full = self._inside(path)
        before = load(full) if full.exists() else None
        if expected is None and before is not None:
            raise NotesError("A note called %s already exists." % path)
        if expected not in (None, "") and before != expected:
            raise NotesError("%s changed since it was read. Open it again." % path)
        full.parent.mkdir(parents=True, exist_ok=True)
        temporary = full.with_name(full.name + ".dayframe-tmp")
        with open(temporary, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(temporary, full)
        self.refreshed_at = 0.0
        return before

    def append(self, reference, text, heading=""):
        """Add text at the end of a note, under a new heading when given; returns (path, before)."""
        path, before = self.text(reference)
        addition = (
            ("\n## " + " ".join(heading.split()) + "\n\n" if heading else "\n") + str(text).strip() + "\n"
        )
        after = before.rstrip("\r\n") + "\n" + addition
        if "\r\n" in before:
            # Keep the note's own line endings.
            after = after.replace("\r\n", "\n").replace("\n", "\r\n")
        self.write(path, after, expected=before)
        return path, before

    def restore(self, path, before, after):
        """Undo a write: put back the text from before (None removes a note DayFrame created),
        if the note still has the text DayFrame wrote."""
        full = self._inside(path)
        current = load(full) if full.exists() else None
        if current != after:
            raise NotesError("%s has changed since; it was left as it is." % path)
        if before is None:
            full.unlink()
        else:
            self.write(path, before, expected=after)
        self.refreshed_at = 0.0
