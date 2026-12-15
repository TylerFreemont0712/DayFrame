"""The translation database: one SQLite file per account, kept on this device (D-131).

It never syncs: the translation memory alone can hold hundreds of thousands of units. Jobs
stay DayFrame tickets in timemanager.db and record their progress there, so other devices see
where a job stands.

Writes take the lock up front (BEGIN IMMEDIATE); a write opened inside another runs in a
savepoint, so a method can call others and still commit everything as one transaction, and a
failure inside the inner call rolls back only that part. Every write records an event in the
same transaction: the events table is both the audit trail and the sequence the translation
memory's watermarks count in.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from ..errors import NotFoundError, WorkspaceError

SCHEMA_VERSION = 3
# Each later version's tables, applied in order on top of schema.sql (version 1, LocForge's).
# They are written to run safely on a file that already has them.
UPGRADES = {
    # Alignments the owner saved, the phrase pairs taken from them, and character profiles (D-138).
    2: """
CREATE TABLE IF NOT EXISTS alignments (
	id INTEGER NOT NULL,
	segment_id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	target TEXT NOT NULL,
	links JSON NOT NULL,
	actor VARCHAR(120) NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_alignments PRIMARY KEY (id),
	CONSTRAINT uq_alignments_segment_id UNIQUE (segment_id),
	CONSTRAINT fk_alignments_segment_id_segments FOREIGN KEY(segment_id) REFERENCES segments (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS phrase_pairs (
	id INTEGER NOT NULL,
	alignment_id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	source_lang VARCHAR(2) NOT NULL,
	source TEXT NOT NULL,
	source_norm TEXT NOT NULL,
	target TEXT NOT NULL,
	CONSTRAINT pk_phrase_pairs PRIMARY KEY (id),
	CONSTRAINT fk_phrase_pairs_alignment_id_alignments FOREIGN KEY(alignment_id) REFERENCES alignments (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_phrase_pairs_lookup ON phrase_pairs (project_id, source_lang, source_norm);
CREATE TABLE IF NOT EXISTS character_profiles (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	name VARCHAR(200) NOT NULL,
	concept_id INTEGER,
	first_person VARCHAR(40),
	addresses TEXT,
	register VARCHAR(60),
	pronouns VARCHAR(60),
	voice TEXT,
	samples JSON NOT NULL,
	colour VARCHAR(9),
	revision INTEGER NOT NULL,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	CONSTRAINT pk_character_profiles PRIMARY KEY (id),
	CONSTRAINT uq_character_profiles_project_id_name UNIQUE (project_id, name),
	CONSTRAINT fk_character_profiles_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT,
	CONSTRAINT fk_character_profiles_concept_id_concepts FOREIGN KEY(concept_id) REFERENCES concepts (id) ON DELETE SET NULL
);
""",
    # Fit runs and the changes they made for the owner to accept or undo (D-139).
    3: """
CREATE TABLE IF NOT EXISTS fit_runs (
	id INTEGER NOT NULL,
	project_id INTEGER NOT NULL,
	document_id INTEGER NOT NULL,
	actor VARCHAR(120) NOT NULL,
	status VARCHAR(20) NOT NULL,
	limits JSON NOT NULL,
	summary JSON NOT NULL,
	created_at DATETIME NOT NULL,
	finished_at DATETIME,
	CONSTRAINT pk_fit_runs PRIMARY KEY (id),
	CONSTRAINT ck_fit_runs_status CHECK (status IN ('running', 'done', 'stopped', 'failed')),
	CONSTRAINT fk_fit_runs_document_id_documents FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS fit_changes (
	id INTEGER NOT NULL,
	run_id INTEGER,
	project_id INTEGER NOT NULL,
	document_id INTEGER NOT NULL,
	container VARCHAR(120) NOT NULL,
	kind VARCHAR(20) NOT NULL,
	place JSON NOT NULL,
	change JSON NOT NULL,
	segment_id INTEGER,
	proposal_id INTEGER,
	status VARCHAR(20) NOT NULL,
	actor VARCHAR(120) NOT NULL,
	reviewer VARCHAR(120),
	reviewed_at DATETIME,
	created_at DATETIME NOT NULL,
	CONSTRAINT pk_fit_changes PRIMARY KEY (id),
	CONSTRAINT ck_fit_changes_status CHECK (status IN ('pending', 'accepted', 'undone', 'superseded')),
	CONSTRAINT fk_fit_changes_run_id_fit_runs FOREIGN KEY(run_id) REFERENCES fit_runs (id) ON DELETE SET NULL,
	CONSTRAINT fk_fit_changes_document_id_documents FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE,
	CONSTRAINT fk_fit_changes_segment_id_segments FOREIGN KEY(segment_id) REFERENCES segments (id) ON DELETE CASCADE,
	CONSTRAINT fk_fit_changes_proposal_id_proposals FOREIGN KEY(proposal_id) REFERENCES proposals (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_fit_changes_document ON fit_changes (document_id, status);
""",
}
BUSY_TIMEOUT_MS = 5000
# Backups kept in the translation folder's backups/ (each reason keeps its own newest few).
KEEP_BACKUPS = 5

# Columns stored as JSON text, decoded when a row is read with row().
JSON_COLUMNS = {
    "drafts": ("content",),
    "projects": ("config_json",),
    "settings": ("value",),
    "documents": ("profile",),
    "events": ("payload",),
    "segments": ("context_json", "context_reasons", "locator"),
    "translations": ("breakdown",),
    "snapshot_entries": ("entry",),
    "term_changes": ("before", "after"),
    "edit_events": ("diff",),
    "jobs": ("inputs", "summary"),
    "pattern_rules": ("slots",),
    "proposals": ("payload", "qa"),
    "fit_runs": ("limits", "summary"),
    "fit_changes": ("place", "change"),
    "term_candidates": ("features", "kwic", "evidence"),
    "document_versions": ("profile", "summary"),
    "job_results": ("breakdown",),
    "segment_flags": ("detail",),
    "alignments": ("links",),
    "character_profiles": ("samples",),
}
BOOL_COLUMNS = {
    "projects": ("archived",),
    "documents": ("archived",),
    "segments": ("archived",),
    "glossaries": ("archived",),
    "project_glossaries": ("enabled",),
    "concepts": ("dnt",),
    "term_forms": ("case_sensitive",),
    "pattern_rules": ("active",),
    "job_results": ("applied",),
}


def utcnow():
    """The timestamp format LocForge's databases use: naive UTC with microseconds."""
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def loads(value):
    if value is None or not isinstance(value, (str, bytes)):
        return value
    return json.loads(value)


def row(table, record):
    """A database row as a dict, with its JSON and boolean columns decoded."""
    if record is None:
        return None
    data = dict(record)
    for column in JSON_COLUMNS.get(table, ()):
        if column in data:
            data[column] = loads(data[column])
    for column in BOOL_COLUMNS.get(table, ()):
        if column in data and data[column] is not None:
            data[column] = bool(data[column])
    return data


class Database:
    def __init__(self, path, create=True):
        self.path = Path(path)
        if not self.path.exists() and not create:
            raise WorkspaceError("There is no translation database at %s." % self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._depth = 0
        self.conn = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000
        )
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.executescript(
                "PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA synchronous=NORMAL;"
                " PRAGMA busy_timeout=%d; PRAGMA journal_size_limit=67108864;" % BUSY_TIMEOUT_MS
            )
            self._migrate()
        except BaseException:
            self.conn.close()
            raise

    # ------------------------------------------------------------------ schema
    def _migrate(self):
        with self.lock:
            tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise WorkspaceError(
                    "This translation database is from a newer DayFrame (schema %d, this one reads %d)."
                    % (version, SCHEMA_VERSION)
                )
            if "projects" not in tables:
                script = resources.files("dayframe.translate").joinpath("schema.sql").read_text("utf-8")
                script += "".join(UPGRADES[v] for v in sorted(UPGRADES))
                self.conn.executescript(
                    "BEGIN;" + script + "PRAGMA user_version=%d; COMMIT;" % SCHEMA_VERSION
                )
                return
            if version == 0:
                # A LocForge workspace copied in by the migration: its revision 0005 is this
                # schema's version 1, without Alembic's table and the work packets DayFrame does
                # not use.
                revision = None
                if "alembic_version" in tables:
                    found = self.conn.execute("SELECT version_num FROM alembic_version").fetchone()
                    revision = found[0] if found else None
                if revision != "0005":
                    raise WorkspaceError(
                        "This LocForge workspace is at revision %s; DayFrame reads revision 0005. "
                        "Open it in LocForge once to update it." % revision
                    )
                self.conn.executescript(
                    "BEGIN; DROP TABLE alembic_version; DROP TABLE IF EXISTS packets;"
                    " PRAGMA user_version=1; COMMIT;"
                )
                version = 1
            for upgrade in sorted(v for v in UPGRADES if v > version):
                self.conn.executescript(
                    "BEGIN;" + UPGRADES[upgrade] + "PRAGMA user_version=%d; COMMIT;" % upgrade
                )

    def close(self):
        with self.lock:
            self.conn.close()

    # ------------------------------------------------------------------ transactions
    @contextmanager
    def write(self):
        """Commit on success, roll back on any exception; nested writes use savepoints."""
        with self.lock:
            if self._depth:
                name = "sp%d" % self._depth
                self.conn.execute("SAVEPOINT " + name)
                self._depth += 1
                try:
                    yield self
                except BaseException:
                    self.conn.execute("ROLLBACK TO " + name)
                    self.conn.execute("RELEASE " + name)
                    raise
                finally:
                    self._depth -= 1
                self.conn.execute("RELEASE " + name)
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield self
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            finally:
                self._depth = 0
            self.conn.execute("COMMIT")

    @contextmanager
    def read(self):
        with self.lock:
            yield self

    @property
    def in_write(self):
        return self._depth > 0

    # ------------------------------------------------------------------ helpers
    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def executemany(self, sql, rows):
        return self.conn.executemany(sql, rows)

    def scalar(self, sql, params=()):
        found = self.conn.execute(sql, params).fetchone()
        return found[0] if found else None

    def one(self, table, sql, params=()):
        return row(table, self.conn.execute(sql, params).fetchone())

    def all(self, table, sql, params=()):
        return [row(table, r) for r in self.conn.execute(sql, params).fetchall()]

    def get(self, table, ident, what=None):
        found = self.one(table, "SELECT * FROM %s WHERE id=?" % table, (ident,))
        if found is None and what:
            raise NotFoundError("%s not found: %s" % (what, ident))
        return found

    def insert(self, table, values):
        values = self._encode(table, values)
        columns = ", ".join('"%s"' % c for c in values)
        marks = ", ".join("?" for _ in values)
        cursor = self.conn.execute(
            "INSERT INTO %s (%s) VALUES (%s)" % (table, columns, marks), tuple(values.values())
        )
        return cursor.lastrowid

    def update(self, table, ident, values, key="id"):
        if not values:
            return
        values = self._encode(table, values)
        assignments = ", ".join('"%s"=?' % c for c in values)
        self.conn.execute(
            "UPDATE %s SET %s WHERE %s=?" % (table, assignments, key), (*values.values(), ident)
        )

    def _encode(self, table, values):
        encoded = dict(values)
        for column in JSON_COLUMNS.get(table, ()):
            if column in encoded and encoded[column] is not None:
                encoded[column] = dumps(encoded[column])
        for column in BOOL_COLUMNS.get(table, ()):
            if column in encoded and encoded[column] is not None:
                encoded[column] = int(bool(encoded[column]))
        return encoded

    def emit(self, actor, kind, entity, entity_id=None, project_id=None, payload=None):
        """Record an event inside the caller's transaction; returns its id."""
        return self.insert(
            "events",
            {
                "at": utcnow(),
                "actor": actor,
                "kind": kind,
                "entity": entity,
                "entity_id": entity_id,
                "project_id": project_id,
                "payload": payload or {},
            },
        )

    def latest_event_id(self):
        return int(self.scalar("SELECT coalesce(max(id), 0) FROM events") or 0)

    def data_version(self):
        """Changes when another connection commits (used to notice changes from workers)."""
        return self.scalar("PRAGMA data_version")

    def setting(self, key, default=None):
        found = self.one("settings", 'SELECT value FROM settings WHERE "key"=?', (key,))
        return default if found is None else found["value"]

    def set_setting(self, key, value):
        self.conn.execute(
            'INSERT INTO settings ("key", value, updated_at) VALUES (?, ?, ?) '
            'ON CONFLICT("key") DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
            (key, dumps(value), utcnow()),
        )

    # ------------------------------------------------------------------ backups
    def backup(self, reason, folder=None):
        """Copy the database with SQLite's backup API into backups/ and check the copy.
        Keeps the newest few copies for each reason. Returns the copy's path."""
        folder = Path(folder) if folder else self.path.parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = folder / ("%s-%s-%s.db" % (self.path.stem, stamp, reason))
        number = 1
        while target.exists():
            number += 1
            target = folder / ("%s-%s-%s-%d.db" % (self.path.stem, stamp, reason, number))
        with self.lock, closing(sqlite3.connect(target)) as other:
            self.conn.backup(other)
            if other.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise WorkspaceError("The translation backup could not be verified.")
        kept = sorted(folder.glob("%s-*-%s*.db" % (self.path.stem, reason)), key=lambda p: p.name)
        for old in kept[:-KEEP_BACKUPS]:
            try:
                old.unlink()
            except OSError:
                pass
        return target

    def copy_to(self, destination):
        """A consistent copy of the database at destination (Settings > Backup)."""
        destination = Path(destination)
        with self.lock, closing(sqlite3.connect(destination)) as other:
            self.conn.backup(other)
        return destination


def import_file(source, destination):
    """Copy another SQLite file (a LocForge workspace) to destination with the backup API,
    reading the source read-only. The source is never changed."""
    source, destination = Path(source), Path(destination)
    if destination.exists():
        raise WorkspaceError("%s already exists." % destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(".partial")
    if partial.exists():
        partial.unlink()
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        src.execute("PRAGMA busy_timeout=%d" % BUSY_TIMEOUT_MS)
        with closing(sqlite3.connect(partial)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise WorkspaceError("The copy of %s did not pass SQLite's integrity check." % source.name)
    shutil.move(str(partial), str(destination))
    return destination
