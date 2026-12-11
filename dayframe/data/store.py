"""Transactional, account-scoped SQLite storage shared by native views and sync."""

from __future__ import annotations
import base64
import copy
import hashlib
import json
import mimetypes
import os
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from datetime import date, datetime, time as clock_time, timedelta
from importlib.resources import files
from pathlib import Path
from zoneinfo import ZoneInfo
from ..core import domain as D
from ..core import knowledge as KN
from ..core import map_layout as ML
from ..core import meeting_import as MI
from ..core import planning as P
from ..core import preferences
from ..core import workhours as WH
from ..core import workcodes as WC


# Schema 5: version-control records. Kept here so the migration and schema.sql agree.
REPOSITORIES_TABLE = (
    "CREATE TABLE IF NOT EXISTS repositories(account_id TEXT NOT NULL,id TEXT NOT NULL,project_id TEXT NOT NULL,"
    "provider TEXT NOT NULL,name TEXT NOT NULL,remote_url TEXT NOT NULL,github_repo TEXT NOT NULL,"
    "default_branch TEXT NOT NULL,archived INTEGER NOT NULL,PRIMARY KEY(account_id,id),"
    "FOREIGN KEY(account_id,project_id) REFERENCES projects(account_id,id))"
)
CHANGESETS_TABLE = (
    "CREATE TABLE IF NOT EXISTS changesets(account_id TEXT NOT NULL,id TEXT NOT NULL,repo_id TEXT NOT NULL,"
    "ticket_id TEXT NOT NULL,title TEXT NOT NULL,branch TEXT NOT NULL,base_commit TEXT NOT NULL,"
    "diff TEXT NOT NULL,stat TEXT NOT NULL,updated_at REAL NOT NULL,archived INTEGER NOT NULL,"
    "PRIMARY KEY(account_id,id),FOREIGN KEY(account_id,repo_id) REFERENCES repositories(account_id,id),"
    "FOREIGN KEY(account_id,ticket_id) REFERENCES tickets(account_id,id))"
)
CHANGESETS_INDEX = "CREATE INDEX IF NOT EXISTS changesets_ticket ON changesets(account_id,ticket_id)"
# Schema 6: ticket discussion and screenshots.
POSTS_TABLE = (
    "CREATE TABLE IF NOT EXISTS posts(account_id TEXT NOT NULL,id TEXT NOT NULL,ticket_id TEXT NOT NULL,"
    "body TEXT NOT NULL,author TEXT NOT NULL,created_at REAL NOT NULL,edited_at REAL NOT NULL,"
    "archived INTEGER NOT NULL,PRIMARY KEY(account_id,id),"
    "FOREIGN KEY(account_id,ticket_id) REFERENCES tickets(account_id,id))"
)
ATTACHMENTS_TABLE = (
    "CREATE TABLE IF NOT EXISTS attachments(account_id TEXT NOT NULL,id TEXT NOT NULL,ticket_id TEXT NOT NULL,"
    "post_id TEXT NOT NULL,name TEXT NOT NULL,media_type TEXT NOT NULL,data TEXT NOT NULL,size REAL NOT NULL,"
    "width REAL NOT NULL,height REAL NOT NULL,created_at REAL NOT NULL,archived INTEGER NOT NULL,"
    "PRIMARY KEY(account_id,id),FOREIGN KEY(account_id,ticket_id) REFERENCES tickets(account_id,id))"
)
DISCUSSION_INDEXES = (
    "CREATE INDEX IF NOT EXISTS posts_ticket ON posts(account_id,ticket_id)",
    "CREATE INDEX IF NOT EXISTS attachments_ticket ON attachments(account_id,ticket_id)",
)
# Schema 7: type-specific details and reminders, free section layout, related links,
# ticket templates, files of any type, and this device's notifications.
SCHEMA7_COLUMNS = (
    ("events", "details", "TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(details))"),
    ("events", "reminders", "TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(reminders))"),
    ("tickets", "ticket_type", "TEXT NOT NULL DEFAULT 'task'"),
    ("tickets", "details", "TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(details))"),
    ("tickets", "reminders", "TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(reminders))"),
    ("map_sections", "x", "REAL NOT NULL DEFAULT 0"),
    ("map_sections", "y", "REAL NOT NULL DEFAULT 0"),
    ("map_sections", "width", "REAL NOT NULL DEFAULT 0"),
    ("map_sections", "height", "REAL NOT NULL DEFAULT 0"),
    ("map_sections", "placed", "INTEGER NOT NULL DEFAULT 0"),
)
SCHEMA7_TABLES = (
    "CREATE TABLE IF NOT EXISTS ticket_relations(account_id TEXT NOT NULL,id TEXT NOT NULL,"
    "ticket_id TEXT NOT NULL,other_id TEXT NOT NULL,archived INTEGER NOT NULL,PRIMARY KEY(account_id,id),"
    "FOREIGN KEY(account_id,ticket_id) REFERENCES tickets(account_id,id),"
    "FOREIGN KEY(account_id,other_id) REFERENCES tickets(account_id,id))",
    "CREATE TABLE IF NOT EXISTS ticket_templates(account_id TEXT NOT NULL,id TEXT NOT NULL,"
    "project_id TEXT NOT NULL,name TEXT NOT NULL,ticket_type TEXT NOT NULL,title TEXT NOT NULL,"
    "description TEXT NOT NULL,priority TEXT NOT NULL,labels TEXT NOT NULL CHECK(json_valid(labels)),"
    "estimate_min REAL NOT NULL,checklist TEXT NOT NULL CHECK(json_valid(checklist)),"
    "details TEXT NOT NULL CHECK(json_valid(details)),children TEXT NOT NULL CHECK(json_valid(children)),"
    "archived INTEGER NOT NULL,PRIMARY KEY(account_id,id))",
    "CREATE TABLE IF NOT EXISTS files(account_id TEXT NOT NULL,id TEXT NOT NULL,owner_kind TEXT NOT NULL,"
    "owner_id TEXT NOT NULL,post_id TEXT NOT NULL,name TEXT NOT NULL,media_type TEXT NOT NULL,"
    "size REAL NOT NULL,sha256 TEXT NOT NULL,parts REAL NOT NULL,role TEXT NOT NULL,version_of TEXT NOT NULL,"
    "created_at REAL NOT NULL,device_only INTEGER NOT NULL,archived INTEGER NOT NULL,PRIMARY KEY(account_id,id))",
    "CREATE TABLE IF NOT EXISTS file_parts(account_id TEXT NOT NULL,id TEXT NOT NULL,sha256 TEXT NOT NULL,"
    "idx REAL NOT NULL,data TEXT NOT NULL,device_only INTEGER NOT NULL,PRIMARY KEY(account_id,id))",
    # Notifications are this device's history and never sync.
    "CREATE TABLE IF NOT EXISTS notices(account_id TEXT NOT NULL,id TEXT NOT NULL,source TEXT NOT NULL,"
    "title TEXT NOT NULL,body TEXT NOT NULL,target TEXT NOT NULL,created_at REAL NOT NULL,"
    "read INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS relations_ticket ON ticket_relations(account_id,ticket_id)",
    "CREATE INDEX IF NOT EXISTS files_owner ON files(account_id,owner_kind,owner_id)",
    "CREATE INDEX IF NOT EXISTS notices_time ON notices(account_id,created_at)",
)
# Schema 8: receipts for 楽楽精算 (D-091). Receipts are device-only, so the hub needs no update.
SCHEMA8_TABLES = (
    "CREATE TABLE IF NOT EXISTS receipts(account_id TEXT NOT NULL,id TEXT NOT NULL,date TEXT NOT NULL,"
    "amount REAL NOT NULL,payee TEXT NOT NULL,category TEXT NOT NULL,purpose TEXT NOT NULL,"
    "invoice_number TEXT NOT NULL,payment TEXT NOT NULL,notes TEXT NOT NULL,link_kind TEXT NOT NULL,"
    "link_id TEXT NOT NULL,state TEXT NOT NULL,slip_number TEXT NOT NULL,submitted_on TEXT NOT NULL,"
    "created_at REAL NOT NULL,device_only INTEGER NOT NULL,archived INTEGER NOT NULL,"
    "PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS receipts_date ON receipts(account_id,date)",
)
# Schema 9: section colors, and sections can be removed (archived) with Undo.
SCHEMA9_COLUMNS = (
    ("map_sections", "color", "TEXT NOT NULL DEFAULT ''"),
    ("map_sections", "archived", "INTEGER NOT NULL DEFAULT 0"),
)
# Schema 10: work hours (D-092): the weekly schedule, clock-in periods per day and the
# written summary per week. All three sync, so the hub needs the update before a client
# sends them.
SCHEMA10_TABLES = (
    "CREATE TABLE IF NOT EXISTS work_schedules(account_id TEXT NOT NULL,id TEXT NOT NULL,"
    "enabled INTEGER NOT NULL,days TEXT NOT NULL CHECK(json_valid(days)),hard_stop TEXT NOT NULL,"
    "warn_minutes REAL NOT NULL,auto_stop INTEGER NOT NULL,PRIMARY KEY(account_id,id))",
    "CREATE TABLE IF NOT EXISTS work_days(account_id TEXT NOT NULL,id TEXT NOT NULL,date TEXT NOT NULL,"
    "spans TEXT NOT NULL CHECK(json_valid(spans)),late INTEGER NOT NULL,auto_out INTEGER NOT NULL,"
    "note TEXT NOT NULL,PRIMARY KEY(account_id,id))",
    "CREATE TABLE IF NOT EXISTS work_weeks(account_id TEXT NOT NULL,id TEXT NOT NULL,week_start TEXT NOT NULL,"
    "summary TEXT NOT NULL,updated_at REAL NOT NULL,PRIMARY KEY(account_id,id))",
)
# Schema 11: local AI assistant conversations (D-095). Device-only, like notices: never
# queued for sync, removed by Clear workspace.
SCHEMA11_TABLES = (
    "CREATE TABLE IF NOT EXISTS assistant_chats(account_id TEXT NOT NULL,id TEXT NOT NULL,"
    "title TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL,"
    "data TEXT NOT NULL CHECK(json_valid(data)),PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS assistant_chats_time ON assistant_chats(account_id,updated_at)",
)
# Schema 12: time entries and work blocks can be removed (archived) and restored. The flag
# syncs, so the hub needs the update before a client sends it.
SCHEMA12_COLUMNS = (
    ("time_entries", "archived", "INTEGER NOT NULL DEFAULT 0"),
    ("work_blocks", "archived", "INTEGER NOT NULL DEFAULT 0"),
)
# Schema 13: the work-code library for the company timesheet (D-098). PJCD and 業務CD codes
# are records of their own; projects, tickets and sessions carry the ids of their codes. All
# of it syncs, so the hub needs the update before a client sends it.
SCHEMA13_TABLES = (
    "CREATE TABLE IF NOT EXISTS work_codes(account_id TEXT NOT NULL,id TEXT NOT NULL,code_type TEXT NOT NULL,"
    "code TEXT NOT NULL,name TEXT NOT NULL,note TEXT NOT NULL,variant TEXT NOT NULL,work_type TEXT NOT NULL,"
    "pinned INTEGER NOT NULL,archived INTEGER NOT NULL,PRIMARY KEY(account_id,id))",
)
SCHEMA13_COLUMNS = (
    ("projects", "pj_code", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "task_code", "TEXT NOT NULL DEFAULT ''"),
    ("tickets", "task_code", "TEXT NOT NULL DEFAULT ''"),
    ("time_entries", "pj_code", "TEXT NOT NULL DEFAULT ''"),
    ("time_entries", "task_code", "TEXT NOT NULL DEFAULT ''"),
)
# Schema 14: the full record of each Assistant answer (D-101): its thinking, tool calls and
# timings, kept apart from the conversation, which keeps a summary and the run's id.
# Device-only like the conversations: never queued for sync, removed with their conversation
# and by Clear workspace, so the hub needs no update.
SCHEMA14_TABLES = (
    "CREATE TABLE IF NOT EXISTS assistant_runs(account_id TEXT NOT NULL,id TEXT NOT NULL,chat_id TEXT NOT NULL,"
    "created_at REAL NOT NULL,size INTEGER NOT NULL,data TEXT NOT NULL CHECK(json_valid(data)),"
    "PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS assistant_runs_chat ON assistant_runs(account_id,chat_id,created_at)",
)
# Schema 15: projects, tickets and events can be deleted into the Trash. deleted_at is the
# moment of deletion, shared by everything one delete took with it (a project's tickets, a
# ticket's children), so a restore brings back exactly that. The field syncs, so the hub
# needs the update before a client sends it.
SCHEMA15_COLUMNS = tuple(
    (table, "deleted_at", "REAL NOT NULL DEFAULT 0") for table in ("projects", "tickets", "events")
)
# Schema 16: tickets carry their own PJCD, and a work code names the labels it books (D-106).
# Both sync, so the hub needs the update before a client sends them.
SCHEMA16_COLUMNS = (
    ("tickets", "pj_code", "TEXT NOT NULL DEFAULT ''"),
    ("work_codes", "labels", "TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(labels))"),
)
# Schema 17: a ticket keeps references to files or folders on disk, vault notes and web links
# (D-107). They sync, so the hub needs the update before a client sends them.
SCHEMA17_COLUMNS = (("tickets", "refs", "TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(refs))"),)
# Schema 18: a work event names the ticket it is (D-110). It syncs, so the hub needs the
# update before a client sends it.
SCHEMA18_COLUMNS = (("events", "ticket_id", "TEXT NOT NULL DEFAULT ''"),)
# Schema 19: notes become DayFrame's Knowledge (D-120). Notes gain a type, a folder, tags, the
# subject of a note about a record or period, a date, an AI summary, details, the private,
# pinned and inbox switches, times and the Trash. The activity table logs changes to ticket
# fields for timelines (D-121); both sync, so the hub needs the update first. Note versions
# and the Review queue stay on the device.
SCHEMA19_COLUMNS = (
    ("notes", "note_type", "TEXT NOT NULL DEFAULT 'note'"),
    ("notes", "folder", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "tags", "TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(tags))"),
    ("notes", "subject_id", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "date", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "summary", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "details", "TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(details))"),
    ("notes", "private", "INTEGER NOT NULL DEFAULT 0"),
    ("notes", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("notes", "inbox", "INTEGER NOT NULL DEFAULT 0"),
    ("notes", "created_at", "REAL NOT NULL DEFAULT 0"),
    ("notes", "updated_at", "REAL NOT NULL DEFAULT 0"),
    ("notes", "archived", "INTEGER NOT NULL DEFAULT 0"),
    ("notes", "deleted_at", "REAL NOT NULL DEFAULT 0"),
)
SCHEMA19_TABLES = (
    "CREATE TABLE IF NOT EXISTS activity(account_id TEXT NOT NULL,id TEXT NOT NULL,ticket_id TEXT NOT NULL,"
    "at REAL NOT NULL,field TEXT NOT NULL,old_value TEXT NOT NULL,new_value TEXT NOT NULL,"
    "PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS activity_ticket ON activity(account_id,ticket_id,at)",
    "CREATE INDEX IF NOT EXISTS activity_time ON activity(account_id,at)",
    "CREATE TABLE IF NOT EXISTS note_versions(account_id TEXT NOT NULL,id TEXT NOT NULL,note_id TEXT NOT NULL,"
    "saved_at REAL NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,source TEXT NOT NULL,"
    "PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS note_versions_note ON note_versions(account_id,note_id,saved_at)",
    "CREATE TABLE IF NOT EXISTS review_items(account_id TEXT NOT NULL,id TEXT NOT NULL,created_at REAL NOT NULL,"
    "source TEXT NOT NULL,summary TEXT NOT NULL,proposals TEXT NOT NULL CHECK(json_valid(proposals)),"
    "state TEXT NOT NULL,decided_at REAL NOT NULL,result TEXT NOT NULL,PRIMARY KEY(account_id,id))",
    "CREATE INDEX IF NOT EXISTS review_items_time ON review_items(account_id,created_at)",
)
# Commands a proposal in the Review queue may run, and how many decided items are kept.
REVIEW_METHODS = ("note.save", "note.append", "ticket.save", "ticket.capture")
MAX_REVIEW_DONE = 200
# A version is kept when a note's text changes after this long without a save, so typing
# saved every few seconds leaves one version per sitting (D-124).
NOTE_VERSION_GAP_MS = 10 * 60 * 1000
MAX_NOTE_VERSIONS = 60
TRASH_KINDS = ("project", "ticket", "event", "note")
# Ticket fields the event dialog edits on an event's ticket (D-112).
TICKET_EVENT_FIELDS = (
    "project_id",
    "status",
    "priority",
    "labels",
    "pj_code",
    "task_code",
    "checklist",
)
# Kinds whose removed (archived) records the snapshot leaves out: nothing shows or counts them.
# Removed work codes stay in it, so sessions booked to them keep their label.
HIDDEN_WHEN_ARCHIVED = ("entry", "block")
SCHEMA_VERSION = 19
MAX_CHATS = 50
MAX_CHAT_BYTES = 2_000_000
MAX_RUN_BYTES = 1_000_000
WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *("COM%d" % n for n in range(1, 10)),
    *("LPT%d" % n for n in range(1, 10)),
}
NOTICE_SOURCES = ("reminder", "system", "work", "assistant")
NOTICE_DAYS = 30
# Fields that identify a stored file's content and owner; they never change after saving.
FIXED_FILE_FIELDS = {
    "file": ("owner_kind", "owner_id", "sha256", "parts", "size", "device_only"),
    "file_part": ("sha256", "idx", "data", "device_only"),
}


# Every table that holds workspace records, children before the rows they reference.
WORKSPACE_TABLES = (
    "review_items",
    "note_versions",
    "activity",
    "assistant_runs",
    "assistant_chats",
    "work_codes",
    "work_weeks",
    "work_days",
    "work_schedules",
    "notices",
    "file_parts",
    "files",
    "receipts",
    "ticket_relations",
    "ticket_templates",
    "attachments",
    "posts",
    "changesets",
    "repositories",
    "work_blocks",
    "map_placements",
    "ticket_dependencies",
    "ticket_labels",
    "time_entries",
    "timers",
    "tickets",
    "map_sections",
    "notes",
    "events",
    "projects",
    "outbox",
    "conflicts",
    "sync_meta",
)
# Device preferences that point at cleared records or at a hub that still holds them.
WORKSPACE_PREFERENCES = ("repoPaths", "activeChangesets", "syncUrl", "syncEnabled", "syncFingerprint")


def guess_media_type(name):
    guessed = mimetypes.guess_type(name, strict=False)[0]
    return guessed if guessed and D.media_type(guessed) else "application/octet-stream"


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / "timemanager.db", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        # journal_size_limit shrinks the write-ahead log back after a large write, such as a big
        # file, instead of leaving it at that size.
        self.db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;"
            " PRAGMA journal_size_limit=67108864;"
        )
        self.db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY)")
        self._migrate()
        self.account = None
        self.failed_logins = {}
        self.session_error = None

    @classmethod
    def reader(cls, root):
        """A Store that only reads the database in root, for tools outside the window (the
        MCP server). It never creates, migrates or writes the database, and refuses one from
        another DayFrame version."""
        path = Path(root) / "timemanager.db"
        if not path.is_file():
            raise ValueError("There is no DayFrame database in %s." % root)
        store = cls.__new__(cls)
        store.root = Path(root)
        store.lock = threading.RLock()
        store.db = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False, isolation_level=None
        )
        store.db.row_factory = sqlite3.Row
        store.db.execute("PRAGMA busy_timeout=5000")
        try:
            version = store.db.execute("SELECT coalesce(max(version),0) FROM schema_migrations").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            store.db.close()
            raise ValueError("The DayFrame database could not be read: %s" % exc) from exc
        if version != SCHEMA_VERSION:
            store.db.close()
            raise ValueError(
                "This database is from another DayFrame version (schema %d, this one reads %d). "
                "Open it in DayFrame first, or update this checkout." % (version, SCHEMA_VERSION)
            )
        store.account = None
        store.failed_logins = {}
        store.session_error = None
        return store

    def use_account(self, username=""):
        """Sign a reader in without a password: the named account, else the one this profile
        remembers, else the only one."""
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM accounts").fetchall()]
            if username:
                found = [r for r in rows if r["username"].casefold() == username.casefold()]
                if not found:
                    raise ValueError("There is no account called %s in this profile." % username)
                self.account = found[0]
                return self.account
            if self.restore_session():
                return self.account
            if len(rows) == 1:
                self.account = rows[0]
                return self.account
            raise ValueError("Choose the account with --account; this profile has %d." % len(rows))

    def _migrate(self):
        version = self.db.execute("SELECT coalesce(max(version),0) FROM schema_migrations").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError("This database requires a newer DayFrame version.")
        if not version:
            self.db.executescript(files("dayframe.data").joinpath("schema.sql").read_text(encoding="utf-8"))
            return
        if version == 1:
            with self.atomic():
                self.db.execute(
                    "CREATE TABLE work_blocks(account_id TEXT NOT NULL,ticket_id TEXT NOT NULL,id TEXT NOT NULL,date TEXT NOT NULL,start_time TEXT NOT NULL,end_time TEXT NOT NULL,PRIMARY KEY(account_id,id),FOREIGN KEY(account_id,ticket_id) REFERENCES tickets(account_id,id))"
                )
                self.db.execute("CREATE INDEX work_blocks_day ON work_blocks(account_id,date,start_time)")
                self.db.execute("INSERT INTO schema_migrations VALUES(2)")
        if version < 3:
            with self.atomic():
                columns = {row[1] for row in self.db.execute("PRAGMA table_info(events)")}
                for field in ("end_date", "description", "location", "color", "recurrence"):
                    if field not in columns:
                        self.db.execute(
                            "ALTER TABLE events ADD COLUMN " + field + " TEXT NOT NULL DEFAULT ''"
                        )
                if "archived" not in columns:
                    self.db.execute("ALTER TABLE events ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
                self.db.execute("INSERT INTO schema_migrations VALUES(3)")
        if version < 4:
            with self.atomic():
                for table, field, default in (
                    ("tickets", "parent_id", ""),
                    ("map_sections", "parent_id", ""),
                    ("map_sections", "predecessor_ids", "[]"),
                ):
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute(
                            "ALTER TABLE "
                            + table
                            + " ADD COLUMN "
                            + field
                            + " TEXT NOT NULL DEFAULT '"
                            + default
                            + "'"
                        )
                self.db.execute("INSERT INTO schema_migrations VALUES(4)")
        if version < 5:
            with self.atomic():
                self.db.execute(REPOSITORIES_TABLE)
                self.db.execute(CHANGESETS_TABLE)
                self.db.execute(CHANGESETS_INDEX)
                self.db.execute("INSERT INTO schema_migrations VALUES(5)")
        if version < 6:
            with self.atomic():
                columns = {row[1] for row in self.db.execute("PRAGMA table_info(tickets)")}
                for field in ("created_at", "completed_at"):
                    if field not in columns:
                        self.db.execute(
                            "ALTER TABLE tickets ADD COLUMN " + field + " REAL NOT NULL DEFAULT 0"
                        )
                self.db.execute(POSTS_TABLE)
                self.db.execute(ATTACHMENTS_TABLE)
                for statement in DISCUSSION_INDEXES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(6)")
        if version < 7:
            with self.atomic():
                for table, field, definition in SCHEMA7_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                for statement in SCHEMA7_TABLES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(7)")
        if version < 8:
            with self.atomic():
                for statement in SCHEMA8_TABLES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(8)")
        if version < 9:
            with self.atomic():
                for table, field, definition in SCHEMA9_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(9)")
        if version < 10:
            with self.atomic():
                for statement in SCHEMA10_TABLES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(10)")
        if version < 11:
            with self.atomic():
                for statement in SCHEMA11_TABLES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(11)")
        if version < 12:
            with self.atomic():
                for table, field, definition in SCHEMA12_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(12)")
        if version < 13:
            with self.atomic():
                for statement in SCHEMA13_TABLES:
                    self.db.execute(statement)
                for table, field, definition in SCHEMA13_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(13)")
        if version < 14:
            with self.atomic():
                for statement in SCHEMA14_TABLES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(14)")
        if version < 15:
            with self.atomic():
                for table, field, definition in SCHEMA15_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(15)")
        if version < 16:
            with self.atomic():
                for table, field, definition in SCHEMA16_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(16)")
        if version < 17:
            with self.atomic():
                for table, field, definition in SCHEMA17_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(17)")
        if version < 18:
            with self.atomic():
                for table, field, definition in SCHEMA18_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                self.db.execute("INSERT INTO schema_migrations VALUES(18)")
        if version < 19:
            with self.atomic():
                for table, field, definition in SCHEMA19_COLUMNS:
                    columns = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
                    if field not in columns:
                        self.db.execute("ALTER TABLE " + table + " ADD COLUMN " + field + " " + definition)
                for statement in SCHEMA19_TABLES:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES(19)")

    def remember_session(self):
        """Remember trusted local access without storing a password or syncing it.

        The marker is deliberately outside SQLite backups and the change outbox.
        It is a convenience setting protected by the user's OS profile, not an
        additional encryption or authorization boundary.
        """
        with self.lock:
            account = self.auth()
            temporary = self.root / (".local-session-" + uuid.uuid4().hex + ".tmp")
            try:
                with temporary.open("x", encoding="utf-8") as stream:
                    json.dump(
                        {"version": 1, "account_id": account["id"], "device_id": account["device_id"]}, stream
                    )
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(temporary, 0o600)
                os.replace(temporary, self.root / ".local-session.json")
                self.session_error = None
                return True
            except OSError as exc:
                self.session_error = "Sign-in succeeded, but this device could not remember it: " + str(exc)
                return False
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def restore_session(self):
        """Restore this profile's remembered account; return False for first use/logout."""
        with self.lock:
            if self.account:
                return True
            try:
                marker = json.loads((self.root / ".local-session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            if (
                not isinstance(marker, dict)
                or marker.get("version") != 1
                or not isinstance(marker.get("account_id"), str)
                or not isinstance(marker.get("device_id"), str)
            ):
                return False
            row = self.db.execute(
                "SELECT * FROM accounts WHERE id=? AND device_id=?",
                (marker["account_id"], marker["device_id"]),
            ).fetchone()
            if not row:
                return False
            self.account = dict(row)
            return True

    def _forget_session(self):
        try:
            (self.root / ".local-session.json").unlink(missing_ok=True)
        except OSError as exc:
            raise ValueError("Could not finish logging out on this device. Try again: " + str(exc)) from exc
        self.session_error = None

    @contextmanager
    def atomic(self):
        with self.lock:
            nested = self.db.in_transaction
            name = "sp_" + uuid.uuid4().hex
            self.db.execute("SAVEPOINT " + name if nested else "BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("RELEASE " + name if nested else "COMMIT")
            except Exception:
                if nested:
                    self.db.execute("ROLLBACK TO " + name)
                    self.db.execute("RELEASE " + name)
                else:
                    self.db.execute("ROLLBACK")
                raise

    def auth(self):
        if not self.account:
            raise ValueError("Please sign in.")
        return self.account

    def status(self):
        with self.lock:
            return {
                "configured": bool(self.db.execute("SELECT id FROM accounts LIMIT 1").fetchone()),
                "account": {k: self.account[k] for k in ("id", "username")} if self.account else None,
            }

    def register(self, username, password, account_id=None):
        username = D.text(username, 80, True).lower()
        if account_id:
            uuid.UUID(account_id)
        if self.status()["configured"]:
            raise ValueError("This installation is configured. Sign in to your existing account.")
        salt, digest = D.hash_password(password)
        with self.atomic():
            if self.status()["configured"]:
                raise ValueError("This installation is already configured.")
            self.account = {
                "id": account_id or str(uuid.uuid4()),
                "username": username,
                "password_hash": digest,
                "salt": salt,
                "device_id": str(uuid.uuid4()),
            }
            self.db.execute(
                "INSERT INTO accounts VALUES(?,?,?,?,?)",
                tuple(self.account[k] for k in ("id", "username", "password_hash", "salt", "device_id")),
            )
        self.remember_session()
        return self.status()

    def login(self, username, password):
        username = D.text(username, 80, True).lower()
        now = time.monotonic()
        failure = self.failed_logins.get(username, {"count": 0, "until": 0})
        if failure["until"] > now:
            raise ValueError("Too many attempts. Wait a minute.")
        with self.lock:
            row = self.db.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()
        if not row or not D.verify_password(password, row):
            failure["count"] += 1
            if failure["count"] >= 5:
                failure["until"] = now + 60
            self.failed_logins[username] = failure
            raise ValueError("Username or password is incorrect.")
        self.failed_logins.pop(username, None)
        self.account = dict(row)
        self.remember_session()
        return self.status()

    def logout(self):
        with self.lock:
            self._forget_session()
            self.account = None

    def change_password(self, new_password):
        """Change only this installation's password; hub credentials are separate."""
        account_id = self.auth()["id"]
        salt, digest = D.hash_password(new_password)
        with self.lock:
            if self.auth()["id"] != account_id:
                raise ValueError("The signed-in account changed. Try again.")
            with self.atomic():
                result = self.db.execute(
                    "UPDATE accounts SET password_hash=?,salt=? WHERE id=?", (digest, salt, account_id)
                )
                if result.rowcount != 1:
                    raise ValueError("This account is no longer available.")
            self.account = {**self.account, "password_hash": digest, "salt": salt}
        return self.status()

    def read(self, kind, record_id):
        with self.lock:
            account = self.auth()
            definition = D.DEFINITIONS[kind]
            row = self.db.execute(
                f"SELECT * FROM {definition['table']} WHERE account_id=? AND id=?", (account["id"], record_id)
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            del result["account_id"]
            for key in definition.get("json", []):
                result[key] = json.loads(result[key])
            if kind == "ticket":
                result["labels"] = [
                    x[0]
                    for x in self.db.execute(
                        "SELECT label FROM ticket_labels WHERE account_id=? AND ticket_id=? ORDER BY label",
                        (account["id"], record_id),
                    )
                ]
                result["dependencies"] = [
                    x[0]
                    for x in self.db.execute(
                        "SELECT prerequisite_id FROM ticket_dependencies WHERE account_id=? AND ticket_id=?",
                        (account["id"], record_id),
                    )
                ]
            return result

    def list(self, kind, summary=False):
        """All records of a kind. summary=True replaces large fields (diffs) with their size."""
        with self.lock:
            account = self.auth()
            table = D.DEFINITIONS[kind]["table"]
            ids = self.db.execute(
                f"SELECT id FROM {table} WHERE account_id=? ORDER BY rowid", (account["id"],)
            ).fetchall()
            records = [self.read(kind, row[0]) for row in ids]
            for key in D.DEFINITIONS[kind].get("heavy", []) if summary else ():
                for record in records:
                    record[key + "_size"] = len(record.pop(key))
            return records

    def _save(self, kind, payload, queue=True, source=""):
        account = self.auth()
        if kind not in D.DEFINITIONS:
            raise ValueError("Unknown record type.")
        definition = D.DEFINITIONS[kind]
        record_id = payload.get("id") or str(uuid.uuid4())
        D.text(record_id, 120, True)
        old = self.read(kind, record_id)
        patch = {k: v for k, v in payload.items() if k != "id"}
        D.validate(kind, patch)
        next_record = {**copy.deepcopy(definition["defaults"]), **(old or {}), **patch}
        next_record.pop("id", None)
        D.validate(kind, next_record)
        if kind in D.KEYED_KINDS:
            D.check_record_id(kind, record_id, next_record)
        if kind == "note":
            D.check_note_id(record_id, next_record)
            if queue:
                now = int(time.time() * 1000)
                if not old and not next_record["created_at"]:
                    next_record["created_at"] = now
                if "updated_at" not in patch:
                    next_record["updated_at"] = now
        if queue and kind in ("project", "ticket", "entry"):
            # Codes set here must be in the library; a synced record may name one that has
            # not arrived yet, so only local edits are checked.
            for key, code_type in (("pj_code", "project"), ("task_code", "task")):
                if patch.get(key):
                    code = self.read("workcode", patch[key])
                    if not code or code["code_type"] != code_type:
                        raise ValueError("Choose a code from the library.")
        if kind == "workcode" and queue and not next_record["archived"]:
            for other in self.list("workcode"):
                if (
                    other["id"] != record_id
                    and not other["archived"]
                    and other["code_type"] == next_record["code_type"]
                    and other["code"].casefold() == next_record["code"].casefold()
                ):
                    raise ValueError("The library already has the code " + other["code"] + ".")
        if kind in ("ticket", "section") and not self.read("project", next_record["project_id"]):
            raise ValueError("Choose an existing project.")
        if kind in ("ticket", "section"):
            D.check_map_relations(self.list(kind), record_id, next_record)
        if kind == "ticket":
            for dep in next_record["dependencies"]:
                other = self.read("ticket", dep)
                if not other or other["project_id"] != next_record["project_id"]:
                    raise ValueError("Dependency must belong to the same project.")
            D.assert_acyclic(self.list("ticket"), record_id, next_record["dependencies"])
        if kind == "placement":
            ticket = self.read("ticket", next_record["ticket_id"])
            if not ticket:
                raise ValueError("Ticket not found.")
            if next_record["section_id"]:
                section = self.read("section", next_record["section_id"])
                if not section or section["project_id"] != ticket["project_id"]:
                    raise ValueError("Section belongs to another project.")
                # A device that has not heard of the removal yet may still send a placement.
                moved = not old or old["section_id"] != next_record["section_id"]
                if queue and moved and section["archived"]:
                    raise ValueError("That section was removed.")
        if kind == "ticket" and queue:
            # Lifecycle times feed the Tickets overview. Only local edits set them; synced
            # records keep the values from the device that made the change.
            now = int(time.time() * 1000)
            if not old and not next_record["created_at"]:
                next_record["created_at"] = now
            if "completed_at" not in patch:
                if next_record["status"] == "done" and (not old or old["status"] != "done"):
                    next_record["completed_at"] = now
                elif next_record["status"] != "done":
                    next_record["completed_at"] = 0
        if kind in ("repo", "changeset", "post", "attachment"):
            D.check_code_relations(kind, next_record, self.read)
            # Only local edits are refused; a duplicate arriving through sync is kept and the
            # Code page uses the first one.
            if kind == "repo" and queue and not next_record["archived"]:
                if any(
                    r["id"] != record_id
                    and r["project_id"] == next_record["project_id"]
                    and not r["archived"]
                    for r in self.list("repo")
                ):
                    raise ValueError("This project already has a repository.")
        if (
            kind in ("entry", "timer", "block")
            and next_record["ticket_id"]
            and not self.read("ticket", next_record["ticket_id"])
        ):
            raise ValueError("Ticket not found.")
        if kind in D.LINKED_KINDS:
            D.check_links(kind, record_id, next_record, self.read)
        if kind in ("file", "file_part"):
            if old and any(old[k] != next_record[k] for k in FIXED_FILE_FIELDS[kind]):
                raise ValueError("A stored file's content and owner cannot change.")
            if not queue and next_record["device_only"]:
                raise ValueError("Device-only files never arrive through sync.")
        if kind == "receipt" and not queue:
            raise ValueError("Receipts never arrive through sync.")
        columns = [k for k in definition["fields"] if k not in definition.get("virtual", [])]
        values = [
            json.dumps(next_record[k], ensure_ascii=False)
            if k in definition.get("json", [])
            else next_record[k]
            for k in columns
        ]
        sql = (
            f"INSERT INTO {definition['table']}(account_id,id,{','.join(columns)}) "
            f"VALUES({','.join('?' for _ in range(len(columns) + 2))}) "
            "ON CONFLICT(account_id,id) DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in columns)
        )
        self.db.execute(sql, [account["id"], record_id] + values)
        if kind == "ticket":
            self.db.execute(
                "DELETE FROM ticket_labels WHERE account_id=? AND ticket_id=?", (account["id"], record_id)
            )
            for label in dict.fromkeys(next_record["labels"]):
                self.db.execute("INSERT INTO ticket_labels VALUES(?,?,?)", (account["id"], record_id, label))
            self.db.execute(
                "DELETE FROM ticket_dependencies WHERE account_id=? AND ticket_id=?",
                (account["id"], record_id),
            )
            for dep in dict.fromkeys(next_record["dependencies"]):
                self.db.execute(
                    "INSERT INTO ticket_dependencies VALUES(?,?,?)", (account["id"], record_id, dep)
                )
        delta = D.changes(old, next_record)
        # Device-only files are written without outbox rows, so nothing about them leaves this device.
        if queue and delta and not next_record.get("device_only"):
            base = {k: old[k] for k in definition["fields"]} if old else {}
            if kind == "file_part":
                # The part's data is already in file_parts and never changes, so the outbox only
                # names it and sync reads the data when it pushes. A large file is not stored twice.
                delta = {k: v for k, v in delta.items() if k != "data"}
            self.db.execute(
                "INSERT INTO outbox(account_id,operation_id,kind,entity_id,base,patch) VALUES(?,?,?,?,?,?)",
                (account["id"], str(uuid.uuid4()), kind, record_id, json.dumps(base), json.dumps(delta)),
            )
        if kind == "ticket" and queue and old:
            self._log_ticket(record_id, old, next_record)
        if (
            kind == "note"
            and old
            and (old["body"], old["title"]) != (next_record["body"], next_record["title"])
        ):
            self._keep_note_version(record_id, old, source or ("edit" if queue else "sync"))
        if kind == "event" and queue and old and old["ticket_id"] != next_record["ticket_id"]:
            # A meeting's note follows it when it becomes a ticket, and back on Undo.
            if next_record["ticket_id"] and not old["ticket_id"]:
                self._move_note("event:" + record_id, D.note_id("ticket", next_record["ticket_id"]))
            elif old["ticket_id"] and not next_record["ticket_id"]:
                self._move_note(D.note_id("ticket", old["ticket_id"]), "event:" + record_id)
        return {"id": record_id, **next_record}

    def save(self, kind, payload, queue=True):
        with self.atomic():
            return self._save(kind, payload, queue)

    def settings(self, patch=None):
        with self.lock:
            account = self.auth()
            row = self.db.execute("SELECT data FROM settings WHERE account_id=?", (account["id"],)).fetchone()
            current = preferences.sanitize(json.loads(row[0]) if row else {})
            if patch is None:
                return {**preferences.DEFAULTS, **current}
            preferences.validate(patch)
            self.db.execute(
                "INSERT INTO settings VALUES(?,?) ON CONFLICT(account_id) DO UPDATE SET data=excluded.data",
                (account["id"], json.dumps({**current, **patch})),
            )
            return {**preferences.DEFAULTS, **current, **patch}

    def snapshot(self):
        with self.lock:
            a = self.auth()
            result = {"account": {k: a[k] for k in ("id", "username")}, "settings": self.settings()}
            result.update({kind: self.list(kind, summary=True) for kind in D.SNAPSHOT_KINDS})
            for kind in HIDDEN_WHEN_ARCHIVED:
                result[kind] = [r for r in result[kind] if not r["archived"]]
            # Deleted records stay in the snapshot, so time booked to them keeps its ticket,
            # project and codes, but read as archived: every view, count and lookup that
            # leaves archived records out leaves them out too. The Trash lists them.
            for kind in TRASH_KINDS:
                for record in result[kind]:
                    if record["deleted_at"]:
                        record["archived"] = 1
            gone = {t["id"] for t in result["ticket"] if t["deleted_at"]}
            if gone:
                result["block"] = [b for b in result["block"] if b["ticket_id"] not in gone]
                result["relation"] = [
                    r for r in result["relation"] if r["ticket_id"] not in gone and r["other_id"] not in gone
                ]
            rows = self.db.execute("SELECT * FROM conflicts WHERE account_id=?", (a["id"],)).fetchall()
            result["conflicts"] = [
                {**dict(r), "remote": json.loads(r["remote"]), "fields": json.loads(r["fields"])}
                for r in rows
            ]
            result["pending"] = self.db.execute(
                "SELECT count(*) FROM outbox WHERE account_id=?", (a["id"],)
            ).fetchone()[0]
            return result

    # Knowledge (D-120) ------------------------------------------------------------------------

    def _log_ticket(self, ticket_id, old, new):
        """Changes to a ticket's stage, priority, due date, title, project, archive state and
        Trash state, for its timeline (D-121). Only local edits are logged: a change that
        arrives through sync brings the other device's log rows with it."""
        now = int(time.time() * 1000)
        for field in D.ACTIVITY_FIELDS:
            before, after = old.get(field), new.get(field)
            if before == after:
                continue
            self._save(
                "activity",
                {
                    "ticket_id": ticket_id,
                    "at": now,
                    "field": field,
                    "old_value": str(before if before is not None else "")[:500],
                    "new_value": str(after if after is not None else "")[:500],
                },
            )

    def activity(self, ticket_id=None, since=0, until=None):
        """Logged ticket changes, oldest first: [{id, ticket_id, at, field, old_value,
        new_value}], for one ticket or all, between since and until (ms)."""
        with self.lock:
            account = self.auth()
            sql = "SELECT * FROM activity WHERE account_id=? AND at>=?"
            args = [account["id"], since or 0]
            if until is not None:
                sql += " AND at<?"
                args.append(until)
            if ticket_id is not None:
                sql += " AND ticket_id=?"
                args.append(ticket_id)
            rows = self.db.execute(sql + " ORDER BY at, rowid", args).fetchall()
            return [{k: r[k] for k in r.keys() if k != "account_id"} for r in rows]

    def note_texts(self):
        """{note id: text} for the notes that are not archived or in the Trash; the snapshot
        leaves note texts out."""
        with self.lock:
            account = self.auth()
            rows = self.db.execute(
                "SELECT id, body FROM notes WHERE account_id=? AND archived=0 AND deleted_at=0",
                (account["id"],),
            ).fetchall()
            return {r[0]: r[1] for r in rows}

    def _note_defaults(self, payload):
        """A note payload with the type, subject and date a fixed id implies (day:2026-12-11
        is the daily note of that day), and today's date for a new free note."""
        p = dict(payload)
        record_id = p.get("id") or ""
        prefix, _, subject = record_id.partition(":")
        kinds = {v: k for k, v in D.KEYED_NOTES.items()}
        old = self.read("note", record_id) if record_id else None
        if not old and prefix in kinds and subject:
            p.setdefault("note_type", kinds[prefix])
            p.setdefault("subject_id", subject)
            if prefix == "day":
                p.setdefault("date", subject)
        if not record_id and p.get("note_type") in D.KEYED_NOTES and p.get("subject_id"):
            p["id"] = D.note_id(p["note_type"], p["subject_id"])
            if self.read("note", p["id"]):
                return self._note_defaults(p)
        if not old and not p.get("date") and p.get("note_type", "note") in ("note", "reference", "person"):
            p["date"] = D.day_key(self.settings()["timezone"])
        if not old and not str(p.get("title", "")).strip():
            p["title"] = p.get("subject_id") or "Untitled"
        return p

    def _revive_note(self, p, old):
        """A fixed-id note left archived (moved away, or taken back by Undo) starts over empty
        when it is written to again, instead of bringing its old text back."""
        if old and old["archived"] and "archived" not in p:
            p["archived"] = 0
            for field, empty in (("body", ""), ("summary", ""), ("tags", []), ("private", 0), ("pinned", 0)):
                p.setdefault(field, empty)
            return {**old, "body": "", "summary": "", "tags": []}
        return old

    def save_note(self, payload, source=""):
        p = self._note_defaults(payload)
        if p.get("id"):
            self._revive_note(p, self.read("note", p["id"]))
        return self._save("note", p, source=source)

    def append_note(self, payload, source=""):
        """Add text at the end of a note's own text, under a heading when given; the note is
        made when it does not exist yet (a ticket's or a day's, for example)."""
        p = self._note_defaults(payload)
        text = D.text(p.pop("text", ""), 100000, True)
        heading = " ".join(str(p.pop("heading", "") or "").split())
        old = self._revive_note(p, self.read("note", p["id"]) if p.get("id") else None)
        body = (old or {}).get("body", "").rstrip()
        addition = ("## " + heading + "\n\n" if heading else "") + text.strip()
        p["body"] = (body + "\n\n" if body else "") + addition + "\n"
        return self._save("note", p, source=source)

    def _move_note(self, from_id, to_id):
        """Carry a note's own text, tags and summary to another fixed id; the old record is
        archived, so the move syncs."""
        moving = self.read("note", from_id)
        if not moving or moving["archived"] or moving["deleted_at"]:
            return
        target = self.read("note", to_id)
        if target and (target["archived"] or target["deleted_at"]):
            # Left behind by an earlier move (or in the Trash): its text is not current.
            target = {**target, "body": "", "tags": [], "summary": "", "private": 0}
        body = moving["body"]
        if target and target["body"].strip():
            body = target["body"].rstrip() + "\n\n" + body
        fields = {
            "body": body,
            "tags": list(dict.fromkeys([*(target or {}).get("tags", []), *moving["tags"]])),
            "summary": (target or {}).get("summary") or moving["summary"],
            "private": max(moving["private"], (target or {}).get("private", 0)),
            "archived": 0,
        }
        if not target:
            fields["title"] = moving["title"]
        self.save_note({"id": to_id, **fields}, source="move")
        self._save("note", {"id": from_id, "archived": 1})

    def _keep_note_version(self, note_id, old, source):
        """Keep the text a note had before a change: at most one version per sitting of
        typing, and always before a change from sync, an AI, an import or a restore."""
        account = self.auth()
        latest = self.db.execute(
            "SELECT saved_at, source FROM note_versions WHERE account_id=? AND note_id=? "
            "ORDER BY saved_at DESC LIMIT 1",
            (account["id"], note_id),
        ).fetchone()
        now = int(time.time() * 1000)
        if latest and source == "edit" and latest["source"] == "edit":
            last_change = old.get("updated_at") or latest["saved_at"]
            if now - last_change < NOTE_VERSION_GAP_MS:
                return
        self.db.execute(
            "INSERT INTO note_versions VALUES(?,?,?,?,?,?,?)",
            (account["id"], str(uuid.uuid4()), note_id, now, old["title"], old["body"], source),
        )
        self.db.execute(
            "DELETE FROM note_versions WHERE account_id=? AND note_id=? AND id NOT IN ("
            "SELECT id FROM note_versions WHERE account_id=? AND note_id=? ORDER BY saved_at DESC LIMIT ?)",
            (account["id"], note_id, account["id"], note_id, MAX_NOTE_VERSIONS),
        )

    def note_versions(self, note_id):
        """A note's kept versions, newest first: [{id, saved_at, title, body, source}]."""
        with self.lock:
            account = self.auth()
            rows = self.db.execute(
                "SELECT id, saved_at, title, body, source FROM note_versions WHERE account_id=? AND note_id=? "
                "ORDER BY saved_at DESC",
                (account["id"], note_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def import_notes(self, notes):
        """Notes from a Markdown folder (D-120), saved together or not at all. An item with
        append=True adds its text to a note that exists (a ticket's); returns the ids."""
        if not isinstance(notes, list) or len(notes) > 20000:
            raise ValueError("Import at most 20,000 notes at a time.")
        ids = []
        for item in notes:
            item = dict(item)
            if item.pop("append", False):
                ids.append(self.append_note(item, source="import")["id"])
            else:
                ids.append(self.save_note(item, source="import")["id"])
        return ids

    def merge_people(self, p):
        """Merge one person or client page into another (KNW-11): the target gets the source's
        names as aliases, its tags and its text under "From <name>", and the source is archived.
        Returns the target and what Undo needs to put both back."""
        source, target = p.get("source", ""), p.get("target", "")
        if not (source.startswith("person:") and target.startswith("person:")) or source == target:
            raise ValueError("Choose two different person or client pages.")
        old_source, old_target = self.read("note", source), self.read("note", target)
        if old_target and old_target["archived"]:
            old_target = None
        source_title = (old_source or {}).get("title") or " ".join(str(p.get("source_title", "")).split())
        target_title = (old_target or {}).get("title") or " ".join(str(p.get("target_title", "")).split())
        if not source_title or not target_title:
            raise ValueError("Both pages need a name.")
        keep = ("body", "details", "tags", "title", "archived")
        undo = {
            "source": source,
            "target": target,
            "source_before": {k: old_source[k] for k in keep}
            if old_source and not old_source["archived"]
            else None,
            "target_before": {k: old_target[k] for k in keep} if old_target else None,
        }
        details = dict((old_target or {}).get("details") or {})
        names = list(details.get("aliases", []))
        moved = [source_title] + list(((old_source or {}).get("details") or {}).get("aliases", []))
        seen = {KN.person_key(n) for n in names} | {KN.person_key(target_title)}
        for name in moved:
            if KN.person_key(name) and KN.person_key(name) not in seen:
                names.append(name)
                seen.add(KN.person_key(name))
        details["aliases"] = names[:40]
        body = (old_target or {}).get("body", "")
        if old_source and not old_source["archived"] and old_source["body"].strip():
            body = (
                body.rstrip()
                + ("\n\n" if body.strip() else "")
                + "## From "
                + source_title
                + "\n\n"
                + old_source["body"].strip()
                + "\n"
            )
        tags = list(
            dict.fromkeys(
                list((old_target or {}).get("tags") or []) + list((old_source or {}).get("tags") or [])
            )
        )
        merged = self.save_note(
            {
                "id": target,
                "title": target_title,
                "details": details,
                "body": body,
                "tags": tags[:40],
                "archived": 0,
            },
            source="merge",
        )
        if old_source and not old_source["archived"]:
            self.save_note({"id": source, "archived": 1}, source="merge")
        return {"id": merged["id"], "undo": undo}

    def unmerge_people(self, undo):
        """Put both pages back as they were before merge_people."""
        for key, before in (("target", undo.get("target_before")), ("source", undo.get("source_before"))):
            note_id = undo.get(key, "")
            if not note_id.startswith("person:"):
                raise ValueError("That is not a merge to undo.")
            if before is None:
                if key == "target" and self.read("note", note_id):
                    self.save_note({"id": note_id, "archived": 1}, source="merge")
                continue
            self.save_note({"id": note_id, **before}, source="merge")
        return {"id": undo["source"]}

    def unimport_notes(self, notes):
        """Undo an import: each item gives a note's id and the text it had before (None for a
        note the import made, which is archived again)."""
        if not isinstance(notes, list) or len(notes) > 20000:
            raise ValueError("Undo at most 20,000 notes at a time.")
        for item in notes:
            current = self.read("note", item["id"])
            if not current:
                continue
            if item.get("body") is None:
                self._save("note", {"id": item["id"], "archived": 1}, source="import")
            else:
                self._save("note", {"id": item["id"], "body": item["body"]}, source="import")
        return len(notes)

    # Review queue (D-125) ------------------------------------------------------------------

    def review_add(self, item):
        """Add proposals waiting for the owner: {"source", "summary", "proposals": [{"method",
        "payload", "summary", "kind", "record_id"}]}. Device-only, like the Assistant's chats."""
        account = self.auth()
        proposals = item.get("proposals")
        if not isinstance(proposals, list) or not 1 <= len(proposals) <= 20:
            raise ValueError("A review item holds one to twenty proposals.")
        for p in proposals:
            if (
                not isinstance(p, dict)
                or p.get("method") not in REVIEW_METHODS
                or not isinstance(p.get("payload"), dict)
            ):
                raise ValueError("Only note and ticket changes can wait for review.")
        text = json.dumps(proposals, ensure_ascii=False)
        if len(text) > 200_000:
            raise ValueError("That review item is too large.")
        review_id = str(item.get("id") or uuid.uuid4())
        if self.db.execute(
            "SELECT 1 FROM review_items WHERE account_id=? AND id=?", (account["id"], review_id)
        ).fetchone():
            return {"id": review_id}
        self.db.execute(
            "INSERT INTO review_items VALUES(?,?,?,?,?,?,?,?,?)",
            (
                account["id"],
                review_id,
                int(item.get("created_at") or time.time() * 1000),
                " ".join(str(item.get("source") or "")[:40].split()) or "Claude",
                " ".join(str(item.get("summary") or "")[:300].split())
                or proposals[0].get("summary", "")[:300],
                text,
                "pending",
                0,
                "",
            ),
        )
        rows = self.db.execute(
            "SELECT id FROM review_items WHERE account_id=? AND state!='pending' ORDER BY created_at DESC",
            (account["id"],),
        ).fetchall()
        for row in rows[MAX_REVIEW_DONE:]:
            self.db.execute("DELETE FROM review_items WHERE account_id=? AND id=?", (account["id"], row[0]))
        return {"id": review_id}

    def review_items(self, state=None):
        """Review items, newest first: [{id, created_at, source, summary, proposals, state,
        decided_at, result}]."""
        with self.lock:
            account = self.auth()
            sql = "SELECT * FROM review_items WHERE account_id=?"
            args = [account["id"]]
            if state:
                sql += " AND state=?"
                args.append(state)
            rows = self.db.execute(sql + " ORDER BY created_at DESC", args).fetchall()
            out = []
            for r in rows:
                item = {k: r[k] for k in r.keys() if k != "account_id"}
                item["proposals"] = json.loads(item["proposals"])
                item["result"] = json.loads(item["result"]) if item["result"] else None
                out.append(item)
            return out

    def review_decide(self, review_id, state, result=None):
        if state not in ("pending", "applied", "skipped", "undone"):
            raise ValueError("Unknown review state.")
        account = self.auth()
        changed = self.db.execute(
            "UPDATE review_items SET state=?, decided_at=?, result=? WHERE account_id=? AND id=?",
            (
                state,
                0 if state == "pending" else int(time.time() * 1000),
                json.dumps(result, ensure_ascii=False, default=str) if result is not None else "",
                account["id"],
                review_id,
            ),
        ).rowcount
        if not changed:
            raise ValueError("That review item is gone.")
        return {"id": review_id, "state": state}

    # Event tickets (D-110) ------------------------------------------------------------------

    def _calendar_project(self):
        """The project event tickets go to by default, made the first time it is needed."""
        project = self.read("project", D.CALENDAR_PROJECT)
        if not project:
            project = self._save(
                "project",
                {
                    "id": D.CALENDAR_PROJECT,
                    "name": "Calendar",
                    "project_key": "CAL",
                    "description": "Meetings, appointments and other work events.",
                },
            )
        elif project["deleted_at"] or project["archived"]:
            raise ValueError("The Calendar project is archived or in the Trash; choose another project.")
        return project["id"]

    def _event_ticket_for(self, event, project_id="", fields=None):
        """Make the ticket a work event is, in project_id or the Calendar project, with any
        status, priority and labels given. A meeting carries the Meeting label, spelled as the
        owner's tickets already spell it."""
        fields = dict(fields or {})
        labels = list(fields.pop("labels", None) or [])
        key = D.MEETING_LABEL.casefold()
        if event.get("event_type") == "meeting" and not any(n.casefold() == key for n in labels):
            known = (n for t in self.list("ticket") for n in t["labels"] if n.casefold() == key)
            labels.append(next(known, D.MEETING_LABEL))
        fields.pop("project_id", None)
        return self.command(
            "ticket.save",
            {
                "status": "inbox",
                **fields,
                "project_id": project_id or self._calendar_project(),
                "title": event.get("title", ""),
                "ticket_type": D.EVENT_TICKET,
                "labels": labels,
            },
        )

    def _move_ticket(self, ticket, project_id):
        """Move a ticket to another project. Parentage, blockers and Map placement stay inside
        one project, so the ticket leaves them behind; a ticket with child tickets stays put."""
        project = self.read("project", project_id)
        if not project or project["deleted_at"] or project["archived"]:
            raise ValueError("Choose an existing project.")
        tickets = self.list("ticket")
        if any(t["parent_id"] == ticket["id"] and not t["deleted_at"] for t in tickets):
            raise ValueError("Move its child tickets first, or detach them.")
        for other in tickets:
            if ticket["id"] in other["dependencies"]:
                self._save(
                    "ticket",
                    {
                        "id": other["id"],
                        "dependencies": [d for d in other["dependencies"] if d != ticket["id"]],
                    },
                )
        placement = next((p for p in self.list("placement") if p["ticket_id"] == ticket["id"]), None)
        if placement:
            self._save("placement", {"id": placement["id"], "section_id": "", "manual": 0, "x": 0, "y": 0})
        self.command(
            "ticket.save", {"id": ticket["id"], "project_id": project_id, "parent_id": "", "dependencies": []}
        )

    def _wall_ms(self, moment, zone):
        return int(moment.replace(tzinfo=zone).timestamp() * 1000)

    def _yield_timer(self, start_ms, end_ms, now_ms):
        """Take [start_ms, end_ms) out of the running timer: the part it ran before start_ms
        becomes a session, and it counts on from end_ms. Returns the session made, or None."""
        timer = self.read("timer", "active")
        if not timer or not timer["start_at"] or timer["start_at"] >= end_ms:
            return None
        split = None
        if timer["start_at"] < start_ms:
            split = self._save(
                "entry",
                {
                    "ticket_id": timer["ticket_id"],
                    "start_at": timer["start_at"],
                    "end_at": start_ms,
                    "device_id": timer["device_id"],
                },
            )
        ran = max(0, start_ms - timer["start_at"])
        self._save(
            "timer",
            {"id": "active", "session_ms": timer["session_ms"] + ran, "start_at": min(end_ms, now_ms)},
        )
        return split

    def complete_work(self, kind, record_id, project_id="", now_ms=None, codes=None, ahead=False):
        """Put a timed work event or a work block on the timesheet as a session of its ticket
        (D-112): from its start to its end, or to now when it is still going. The session books
        the ticket's codes like any other; codes ({"pj_code", "task_code"}), when given, become
        the ticket's own first. A running timer gives up the overlapping time. A completed
        event's ticket is Complete (a work event that is not a ticket yet becomes one, in
        project_id or the Calendar project); a completed block leaves the calendar. ahead books
        the whole planned time of work that has not started yet. Returns what changed, for
        work.uncomplete."""
        now_ms, now, zone = self._local_now(now_ms)
        with self.atomic():
            record = self.read(kind, record_id) if kind in ("event", "block") else None
            if not record or record["archived"] or record.get("deleted_at"):
                raise ValueError("That item was removed.")
            day = date.fromisoformat(record["date"])
            if kind == "event":
                if record["event_type"] not in D.TICKET_EVENT_TYPES:
                    raise ValueError(
                        "Only meetings, appointments, work sessions and other events go on the timesheet."
                    )
                if record["recurrence"]:
                    raise ValueError("A yearly event cannot go on the timesheet.")
                if not record["start_time"] or not record["end_time"]:
                    raise ValueError("Give the event a start and end time first.")
                last = P.event_end(record)
            else:
                last = datetime.combine(day, clock_time.fromisoformat(record["end_time"]))
            first = datetime.combine(day, clock_time.fromisoformat(record["start_time"]))
            start_ms = self._wall_ms(first, zone)
            early = ahead and start_ms >= now_ms
            end_ms = self._wall_ms(last, zone) if early else min(self._wall_ms(last, zone), now_ms)
            if start_ms >= now_ms and not early:
                raise ValueError("It has not started yet.")
            made = ""
            ticket = self.read("ticket", record["ticket_id"]) if record["ticket_id"] else None
            if not ticket or ticket["deleted_at"]:
                if kind != "event":
                    raise ValueError("Its ticket was removed.")
                ticket = self._event_ticket_for(record, project_id)
                self._save("event", {"id": record_id, "ticket_id": ticket["id"]})
                made = ticket["id"]
            if any(
                e["ticket_id"] == ticket["id"] and e["start_at"] == start_ms and not e["archived"]
                for e in self.list("entry")
            ):
                raise ValueError("That time is already on the timesheet.")
            codes_before = {}
            chosen = {k: v for k, v in (codes or {}).items() if k in ("pj_code", "task_code") and v}
            if chosen:
                library = {c["id"] for c in self.list("workcode")}
                if any(v not in library for v in chosen.values()):
                    raise ValueError("That work code is not in the library.")
                codes_before = {k: ticket[k] for k in chosen}
                ticket = self._save("ticket", {"id": ticket["id"], **chosen})
            timer = self.read("timer", "active")
            # Work booked ahead lies after now, where the timer has not run.
            split = None if early else self._yield_timer(start_ms, end_ms, now_ms)
            yielded = self.read("timer", "active")
            entry = self._save(
                "entry",
                {
                    "ticket_id": ticket["id"],
                    "start_at": start_ms,
                    "end_at": end_ms,
                    "device_id": self.account["device_id"],
                },
            )
            result = {
                "kind": kind,
                "id": record_id,
                "ticket_id": ticket["id"],
                "entry": entry["id"],
                "split": split["id"] if split else "",
                "timer": timer,
                "yielded": yielded,
                "made": made,
                "status": ticket["status"],
                "completed_at": ticket["completed_at"],
                "details": record.get("details"),
                "codes": codes_before,
            }
            if kind == "event":
                details = {**record["details"], D.EVENT_ENDED: last.isoformat(timespec="minutes")}
                self._save("event", {"id": record_id, "details": details})
                if ticket["status"] != "done":
                    self._save("ticket", {"id": ticket["id"], "status": "done", "completed_at": end_ms})
            else:
                self._save("block", {"id": record_id, "archived": 1})
            return result

    def uncomplete_work(self, done):
        """Undo complete_work: remove its sessions, give the timer its time back while it is
        still the same run, and put the event's ticket or the block back as it was."""
        with self.atomic():
            for entry_id in filter(None, (done["entry"], done["split"])):
                if self.read("entry", entry_id):
                    self._save("entry", {"id": entry_id, "archived": 1})
            # The timer gets its time back only while it is still the run complete_work left:
            # once it was paused, restarted or moved to another ticket, its sessions stand.
            timer, yielded, now = done.get("timer"), done.get("yielded"), self.read("timer", "active")
            if (
                timer
                and yielded
                and now
                and timer["start_at"]
                and all(now[k] == yielded[k] for k in ("ticket_id", "start_at", "session_ms"))
            ):
                self._save(
                    "timer",
                    {"id": "active", "start_at": timer["start_at"], "session_ms": timer["session_ms"]},
                )
            if done["kind"] == "block":
                self._save("block", {"id": done["id"], "archived": 0})
                if done.get("codes") and self.read("ticket", done["ticket_id"]):
                    self._save("ticket", {"id": done["ticket_id"], **done["codes"]})
                return done
            event = self.read("event", done["id"])
            if event and done.get("details") is not None:
                self._save("event", {"id": done["id"], "details": done["details"]})
            if done["made"]:
                if event and event["ticket_id"] == done["made"]:
                    self._save("event", {"id": done["id"], "ticket_id": ""})
                self.delete_record("ticket", done["made"])
            elif self.read("ticket", done["ticket_id"]):
                self._save(
                    "ticket",
                    {
                        "id": done["ticket_id"],
                        "status": done["status"],
                        "completed_at": done["completed_at"],
                        **(done.get("codes") or {}),
                    },
                )
            return done

    def label_code(self, name, code_type, code_id=""):
        """Make code_id the one code of code_type that tickets with the label name book (D-106),
        or none with "": the label leaves every other code of the type. Returns [{"id",
        "labels"}] with each changed code's labels as they were, for Undo."""
        name = D.text(name, 100, True)
        if code_type not in D.WORK_CODE_TYPES:
            raise ValueError("Unknown kind of work code.")
        key = name.casefold()
        changed = []
        with self.atomic():
            codes = [c for c in self.list("workcode") if c["code_type"] == code_type]
            if code_id and not any(c["id"] == code_id and not c["archived"] for c in codes):
                raise ValueError("That work code is not in the library.")
            for code in codes:
                labels = list(code["labels"])
                named = any(x.casefold() == key for x in labels)
                if code["id"] == code_id:
                    if not named:
                        labels.append(name)
                elif named:
                    labels = [x for x in labels if x.casefold() != key]
                if labels != code["labels"]:
                    changed.append({"id": code["id"], "labels": list(code["labels"])})
                    self._save("workcode", {"id": code["id"], "labels": labels})
        return changed

    def complete_many(self, items, now_ms=None):
        """complete_work for several items ({"kind", "id", "codes", "ahead", "project_id"}) in one
        transaction. An item that cannot be completed (already on the timesheet, removed, not
        started) is left out and reported. Returns {"done": [work.uncomplete records],
        "skipped": [{"kind", "id", "reason"}]}."""
        done, skipped = [], []
        with self.atomic():
            for item in items:
                try:
                    with self.atomic():
                        done.append(
                            self.complete_work(
                                item["kind"],
                                item["id"],
                                item.get("project_id", ""),
                                now_ms,
                                item.get("codes"),
                                bool(item.get("ahead")),
                            )
                        )
                except ValueError as exc:
                    skipped.append({"kind": item["kind"], "id": item["id"], "reason": str(exc)})
        return {"done": done, "skipped": skipped}

    def _local_now(self, now_ms=None):
        """(milliseconds, naive wall-clock time in the workspace zone, zone) for now_ms or now."""
        zone = ZoneInfo(self.settings()["timezone"])
        now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        return now_ms, datetime.fromtimestamp(now_ms / 1000, zone).replace(tzinfo=None), zone

    def _event_ticket_follows(self, before, event):
        """After an event changes: its ticket keeps its title, and a ticket that completed
        itself when the event ended opens again when the event moves to a later end."""
        ticket = self.read("ticket", event["ticket_id"]) if event["ticket_id"] else None
        if not ticket or ticket["deleted_at"]:
            return
        patch = {}
        if ticket["title"] != event["title"]:
            patch["title"] = event["title"]
        end = P.event_end(event)
        mark = event["details"].get(D.EVENT_ENDED)
        if (
            before
            and ticket["status"] == "done"
            and mark
            and end
            and mark != end.isoformat(timespec="minutes")
        ):
            if end > self._local_now()[1]:
                patch["status"] = "inbox"
        if patch:
            self._save("ticket", {"id": ticket["id"], **patch})

    def complete_ended_events(self, now_ms=None):
        """Complete the event tickets whose one-off event has ended (D-110). It happens once per
        end, recorded on the event, so a ticket opened again stays open until its event moves.
        Returns the completed tickets' ids."""
        now_ms, now, zone = self._local_now(now_ms)
        completed = []
        with self.atomic():
            for event in self.list("event"):
                if not event["ticket_id"] or event["archived"] or event["deleted_at"]:
                    continue
                end = P.event_end(event)
                mark = end.isoformat(timespec="minutes") if end else ""
                if not end or end > now or event["details"].get(D.EVENT_ENDED) == mark:
                    continue
                ticket = self.read("ticket", event["ticket_id"])
                if not ticket or ticket["deleted_at"] or ticket["archived"]:
                    continue
                self._save("event", {"id": event["id"], "details": {**event["details"], D.EVENT_ENDED: mark}})
                if ticket["status"] != "done":
                    ended_ms = int(end.replace(tzinfo=zone).timestamp() * 1000)
                    self._save(
                        "ticket",
                        {"id": ticket["id"], "status": "done", "completed_at": min(now_ms, ended_ms)},
                    )
                    completed.append(ticket["id"])
        return completed

    # Meetings from Outlook (D-119) -----------------------------------------------------------

    def _rule_snapshot(self):
        """The records the import and the code rules read, shaped like snapshot()'s lists but
        with Trash records as stored (deleted_at set, not marked archived)."""
        return {
            "settings": self.settings(),
            **{kind: self.list(kind) for kind in ("event", "ticket", "project", "workcode")},
            "entry": [e for e in self.list("entry") if not e["archived"]],
        }

    def import_meetings(self, meetings, first, last, now_ms=None):
        """Bring meetings read for the dates first..last (ISO, last exclusive) into the calendar
        as core.meeting_import plans it, in one transaction. A new meeting becomes an event and
        the ticket it is, in the Calendar project, with the labels and codes the rules give.
        Returns the event ids under "created", "linked", "updated", "restored" and "removed",
        and under "skipped" {"title", "reason"} for meetings that could not be applied."""
        now_ms, now, _zone = self._local_now(now_ms)
        result = {key: [] for key in ("created", "linked", "updated", "restored", "removed", "skipped")}
        names = {"create": "created", "link": "linked", "update": "updated", "restore": "restored"}
        with self.atomic():
            rules = self._rule_snapshot()
            for op in MI.plan(rules, meetings, first, last, now):
                try:
                    # One meeting that cannot be applied leaves the others to go ahead.
                    with self.atomic():
                        result[names.get(op["op"], "removed")].append(self._apply_meeting(rules, op))
                except ValueError as exc:
                    title = (op.get("meeting") or {}).get("title", "")
                    result["skipped"].append({"title": title, "reason": str(exc)})
                rules["ticket"] = self.list("ticket")
        return result

    def _apply_meeting(self, rules, op):
        """Apply one step of an import plan; returns the event's id."""
        if op["op"] == "remove":
            event = self.read("event", op["event"])
            link = {**MI.link_of(event), "removed": True}
            self._save("event", {"id": event["id"], "details": {**event["details"], MI.LINK: link}})
            self.delete_record("event", event["id"])
            return event["id"]
        meeting = op["meeting"]
        if op["op"] == "create":
            event = MI.new_event(meeting)
            event["ticket_id"] = self._new_meeting_ticket(rules, event, meeting)["id"]
            return self._save("event", event)["id"]
        if op["op"] == "restore":
            self.restore_record("event", op["event"])
        before = self.read("event", op["event"])
        patch = op.get("patch") or {}
        if op["op"] == "link":
            patch = {"details": {**before["details"], MI.LINK: MI.snapshot_of(meeting)}}
        event = self._save("event", {"id": before["id"], **patch}) if patch else before
        self._event_ticket_follows(before, event)
        self._meeting_ticket(rules, event, meeting)
        return event["id"]

    def _new_meeting_ticket(self, rules, event, meeting):
        draft = WC.work_ticket(rules, "event", event)
        fields = MI.ticket_patch(rules, draft, meeting)
        # _event_ticket_for adds the Meeting label as the owner's tickets spell it.
        key = D.MEETING_LABEL.casefold()
        fields["labels"] = [x for x in fields.get("labels", []) if x.casefold() != key]
        return self._event_ticket_for(event, "", fields)

    def _meeting_ticket(self, rules, event, meeting):
        """Give an imported event's ticket the labels and codes the rules find; a work event
        that is not a ticket yet becomes one."""
        if event["event_type"] not in D.TICKET_EVENT_TYPES:
            return
        ticket = self.read("ticket", event["ticket_id"]) if event["ticket_id"] else None
        if ticket and not ticket["deleted_at"]:
            patch = MI.ticket_patch(rules, ticket, meeting)
            if patch:
                self.command("ticket.save", {"id": ticket["id"], **patch})
            return
        made = self._new_meeting_ticket(rules, event, meeting)
        self._save("event", {"id": event["id"], "ticket_id": made["id"]})

    def book_imported_meetings(self, now_ms=None):
        """Put imported meetings that ended this week on the timesheet when the rules decide
        both their codes (D-119), as work.complete_many does; the rest wait in Book past
        events. Returns complete_many's {"done", "skipped"}."""
        now_ms, now, _zone = self._local_now(now_ms)
        with self.atomic():
            events = MI.to_book(self._rule_snapshot(), now, MI.book_from(now.date()))
            if not events:
                return {"done": [], "skipped": []}
            return self.complete_many([{"kind": "event", "id": e["id"]} for e in events], now_ms)

    def make_event_tickets(self, ids=None, project_id=""):
        """Turn work events that are not tickets yet into tickets (all of them, or those in
        ids). Events that have already ended become Complete tickets, finished when they ended.
        Returns [{"event", "ticket"}] for Undo."""
        made = []
        with self.atomic():
            now_ms, now, zone = self._local_now()
            for event in self.list("event"):
                if (
                    event["archived"]
                    or event["deleted_at"]
                    or event["event_type"] not in D.TICKET_EVENT_TYPES
                ):
                    continue
                if ids is not None and event["id"] not in ids:
                    continue
                owner = self.read("ticket", event["ticket_id"]) if event["ticket_id"] else None
                if owner and not owner["deleted_at"]:
                    continue
                ticket = self._event_ticket_for(event, project_id)
                patch = {"id": event["id"], "ticket_id": ticket["id"]}
                end = P.event_end(event)
                if end and end <= now:
                    ended_ms = int(end.replace(tzinfo=zone).timestamp() * 1000)
                    self._save("ticket", {"id": ticket["id"], "status": "done", "completed_at": ended_ms})
                    patch["details"] = {**event["details"], D.EVENT_ENDED: end.isoformat(timespec="minutes")}
                self._save("event", patch)
                made.append({"event": event["id"], "ticket": ticket["id"]})
        return made

    def _trash_record(self, kind, record_id):
        if kind not in TRASH_KINDS:
            raise ValueError("Only projects, tickets, events and notes can be deleted.")
        record = self.read(kind, record_id)
        if not record:
            raise ValueError("That " + kind + " no longer exists.")
        return record

    def _descendants(self, ticket_id, tickets):
        found, todo = [], [ticket_id]
        while todo:
            parent = todo.pop()
            for t in tickets:
                if t["parent_id"] == parent and t["id"] not in found and t["id"] != ticket_id:
                    found.append(t["id"])
                    todo.append(t["id"])
        return found

    def delete_record(self, kind, record_id):
        """Move a project, ticket or event to the Trash. A project takes its tickets and a
        ticket its children; they share one deleted_at, which restore_record uses. A timer on a
        deleted ticket stops first, so its time is kept. Returns what was deleted."""
        with self.atomic():
            record = self._trash_record(kind, record_id)
            if record["deleted_at"]:
                raise ValueError("That " + kind + " is already in the Trash.")
            stamp = int(time.time() * 1000)
            tickets = self.list("ticket")
            ticket_ids = []
            if kind == "project":
                ticket_ids = [
                    t["id"] for t in tickets if t["project_id"] == record_id and not t["deleted_at"]
                ]
            elif kind == "ticket":
                live = [t for t in tickets if not t["deleted_at"]]
                ticket_ids = [record_id, *self._descendants(record_id, live)]
            elif kind == "event" and record["ticket_id"]:
                # An event ticket and its event go to the Trash together (D-110).
                owner = self.read("ticket", record["ticket_id"])
                if owner and not owner["deleted_at"]:
                    live = [t for t in tickets if not t["deleted_at"]]
                    ticket_ids = [owner["id"], *self._descendants(owner["id"], live)]
            timer = self.read("timer", "active")
            if timer and timer["ticket_id"] in ticket_ids and (timer["start_at"] or timer["paused"]):
                self.timer_action("stop")
            if kind != "ticket":
                self._save(kind, {"id": record_id, "deleted_at": stamp})
            for ticket_id in ticket_ids:
                self._save("ticket", {"id": ticket_id, "deleted_at": stamp})
            events = [
                e["id"]
                for e in self.list("event")
                if e["ticket_id"] in set(ticket_ids) and not e["deleted_at"]
            ]
            for event_id in events:
                self._save("event", {"id": event_id, "deleted_at": stamp})
            return {
                "kind": kind,
                "id": record_id,
                "deleted_at": stamp,
                "tickets": ticket_ids,
                "events": events,
            }

    def restore_record(self, kind, record_id):
        """Bring a record back from the Trash with everything its delete took along."""
        with self.atomic():
            record = self._trash_record(kind, record_id)
            stamp = record["deleted_at"]
            if not stamp:
                raise ValueError("That " + kind + " is not in the Trash.")
            if kind == "ticket":
                project = self.read("project", record["project_id"])
                if project and project["deleted_at"]:
                    raise ValueError("Its project is in the Trash; restore the project first.")
            restored = []
            if kind == "project":
                restored = [
                    t["id"]
                    for t in self.list("ticket")
                    if t["project_id"] == record_id and t["deleted_at"] == stamp
                ]
            elif kind == "ticket":
                deleted = [t for t in self.list("ticket") if t["deleted_at"] == stamp]
                restored = [record_id, *self._descendants(record_id, deleted)]
            elif kind == "event" and record["ticket_id"]:
                owner = self.read("ticket", record["ticket_id"])
                if owner and owner["deleted_at"] == stamp:
                    project = self.read("project", owner["project_id"])
                    if project and project["deleted_at"]:
                        raise ValueError("Its ticket's project is in the Trash; restore the project first.")
                    deleted = [t for t in self.list("ticket") if t["deleted_at"] == stamp]
                    restored = [owner["id"], *self._descendants(owner["id"], deleted)]
            if kind != "ticket":
                self._save(kind, {"id": record_id, "deleted_at": 0})
            for ticket_id in restored:
                self._save("ticket", {"id": ticket_id, "deleted_at": 0})
            for event in self.list("event"):
                if event["ticket_id"] in set(restored) and event["deleted_at"] == stamp:
                    self._save("event", {"id": event["id"], "deleted_at": 0})
            if kind == "ticket" and record["parent_id"]:
                parent = self.read("ticket", record["parent_id"])
                if not parent or parent["deleted_at"]:
                    # Its parent stays deleted: the ticket comes back on its own.
                    self._save("ticket", {"id": record_id, "parent_id": ""})
            return {"kind": kind, "id": record_id, "tickets": restored}

    def trash(self):
        """What is in the Trash, newest first: [{kind, id, title, deleted_at, project, tickets}].
        Tickets deleted along with a project or parent are listed under it, not on their own."""
        with self.lock:
            projects = {p["id"]: p for p in self.list("project")}
            tickets = self.list("ticket")
            items = []
            for p in projects.values():
                if p["deleted_at"]:
                    count = sum(
                        t["project_id"] == p["id"] and t["deleted_at"] == p["deleted_at"] for t in tickets
                    )
                    items.append(
                        {
                            "kind": "project",
                            "id": p["id"],
                            "title": p["name"],
                            "deleted_at": p["deleted_at"],
                            "project": p["name"],
                            "tickets": count,
                        }
                    )
            by_id = {t["id"]: t for t in tickets}
            for t in tickets:
                if not t["deleted_at"]:
                    continue
                project = projects.get(t["project_id"]) or {}
                if project.get("deleted_at") == t["deleted_at"]:
                    continue
                parent = by_id.get(t["parent_id"])
                if parent and parent["deleted_at"] == t["deleted_at"]:
                    continue
                count = len(
                    self._descendants(t["id"], [x for x in tickets if x["deleted_at"] == t["deleted_at"]])
                )
                items.append(
                    {
                        "kind": "ticket",
                        "id": t["id"],
                        "title": t["title"],
                        "deleted_at": t["deleted_at"],
                        "project": project.get("name", ""),
                        "project_key": project.get("project_key", "T"),
                        "tickets": count,
                    }
                )
            for e in self.list("event"):
                owner = by_id.get(e["ticket_id"])
                if owner and owner["deleted_at"] == e["deleted_at"]:
                    # An event ticket's event is listed as its ticket (D-110).
                    continue
                if e["deleted_at"]:
                    items.append(
                        {
                            "kind": "event",
                            "id": e["id"],
                            "title": e["title"],
                            "deleted_at": e["deleted_at"],
                            "project": "",
                            "tickets": 0,
                            "date": e["date"],
                        }
                    )
            names = {p["id"]: p["name"] for p in projects.values()}
            for n in self.list("note", summary=True):
                if n["deleted_at"]:
                    items.append(
                        {
                            "kind": "note",
                            "id": n["id"],
                            "title": n["title"] or "Untitled note",
                            "deleted_at": n["deleted_at"],
                            "project": names.get(n["project_id"], ""),
                            "tickets": 0,
                        }
                    )
            return sorted(items, key=lambda item: -item["deleted_at"])

    def _forget(self, kind, record_id):
        account = self.auth()
        self.db.execute(
            "DELETE FROM " + D.DEFINITIONS[kind]["table"] + " WHERE account_id=? AND id=?",
            (account["id"], record_id),
        )

    def _forget_where(self, kind, field, value):
        account = self.auth()
        table = D.DEFINITIONS[kind]["table"]
        ids = [
            row[0]
            for row in self.db.execute(
                "SELECT id FROM " + table + " WHERE account_id=? AND " + field + "=?", (account["id"], value)
            )
        ]
        for record_id in ids:
            self._forget(kind, record_id)
        return ids

    def _purge_ticket(self, ticket_id, snapshot):
        account = self.auth()
        # Time stays on the timesheet: sessions keep the codes they book and the ticket's
        # title as their note, and become General work.
        for e in [e for e in self.list("entry") if e["ticket_id"] == ticket_id]:
            pj, task = WC.resolve(snapshot, e)
            ticket = next((t for t in snapshot["ticket"] if t["id"] == ticket_id), {})
            self._save(
                "entry",
                {
                    "id": e["id"],
                    "ticket_id": "",
                    "pj_code": pj,
                    "task_code": task,
                    "note": e["note"] or ticket.get("title", ""),
                },
            )
        timer = self.read("timer", "active")
        if timer and timer["ticket_id"] == ticket_id:
            self._save("timer", {"id": "active", "ticket_id": ""})
        for kind in ("placement", "block", "attachment", "post", "changeset"):
            self._forget_where(kind, "ticket_id", ticket_id)
        self._forget_where("relation", "ticket_id", ticket_id)
        self._forget_where("relation", "other_id", ticket_id)
        for f in [f for f in self.list("file") if f["owner_kind"] == "ticket" and f["owner_id"] == ticket_id]:
            self._forget("file", f["id"])
        used = {
            D.part_id(f["sha256"], i, f["device_only"]) for f in self.list("file") for i in range(f["parts"])
        }
        for row in self.db.execute(
            "SELECT id FROM file_parts WHERE account_id=?", (account["id"],)
        ).fetchall():
            if row[0] not in used:
                self._forget("file_part", row[0])
        self.db.execute(
            "DELETE FROM ticket_dependencies WHERE account_id=? AND (ticket_id=? OR prerequisite_id=?)",
            (account["id"], ticket_id, ticket_id),
        )
        self.db.execute(
            "DELETE FROM ticket_labels WHERE account_id=? AND ticket_id=?", (account["id"], ticket_id)
        )
        for t in self.list("ticket"):
            if t["parent_id"] == ticket_id:
                self._save("ticket", {"id": t["id"], "parent_id": ""})
        self._forget("ticket", ticket_id)

    def _forget_note(self, note_id):
        account = self.auth()
        self._forget("note", note_id)
        self.db.execute(
            "DELETE FROM note_versions WHERE account_id=? AND note_id=?", (account["id"], note_id)
        )
        files = [f for f in self.list("file") if f["owner_kind"] == "note" and f["owner_id"] == note_id]
        for f in files:
            self._forget("file", f["id"])
        if files:
            self._forget_unused_parts()

    def _forget_unused_parts(self):
        account = self.auth()
        used = {
            D.part_id(f["sha256"], i, f["device_only"]) for f in self.list("file") for i in range(f["parts"])
        }
        for row in self.db.execute(
            "SELECT id FROM file_parts WHERE account_id=?", (account["id"],)
        ).fetchall():
            if row[0] not in used:
                self._forget("file_part", row[0])

    def purge_record(self, kind, record_id, notes=False):
        """Delete a record in the Trash for good, on this device only. Other devices keep it in
        their Trash. Sessions booked to a purged ticket stay as General work with their codes.
        Notes about purged tickets and projects stay unless notes is true (D-126)."""
        with self.atomic():
            record = self._trash_record(kind, record_id)
            if not record["deleted_at"]:
                raise ValueError("Move it to the Trash first.")
            if kind == "note":
                self._forget_note(record_id)
                return {"kind": kind, "id": record_id, "tickets": []}
            snapshot = self.snapshot()
            stamp = record["deleted_at"]
            owner = (
                self.read("ticket", record["ticket_id"]) if kind == "event" and record["ticket_id"] else None
            )
            if kind == "event" and (not owner or owner["deleted_at"] != stamp):
                self._forget("event", record_id)
                return {"kind": kind, "id": record_id, "tickets": []}
            if kind == "event":
                # Its ticket went to the Trash with it, so it goes for good with it too.
                deleted = [t for t in self.list("ticket") if t["deleted_at"] == stamp]
                ids = [owner["id"], *self._descendants(owner["id"], deleted)]
            elif kind == "project":
                ids = [t["id"] for t in self.list("ticket") if t["project_id"] == record_id]
                if any(not self.read("ticket", i)["deleted_at"] for i in ids):
                    raise ValueError("Some of its tickets were restored; delete them first.")
            else:
                deleted = [t for t in self.list("ticket") if t["deleted_at"] == stamp]
                ids = [record_id, *self._descendants(record_id, deleted)]
            for ticket_id in reversed(ids):
                self._purge_ticket(ticket_id, snapshot)
                self._forget_where("activity", "ticket_id", ticket_id)
                if notes:
                    self._forget_note(D.note_id("ticket", ticket_id))
            for event in self.list("event"):
                if event["deleted_at"] == stamp and (
                    event["ticket_id"] in set(ids) or event["id"] == record_id
                ):
                    self._forget("event", event["id"])
            if kind == "project":
                for other in ("section", "template"):
                    self._forget_where(other, "project_id", record_id)
                if notes:
                    for note in self.list("note", summary=True):
                        if note["project_id"] == record_id:
                            self._forget_note(note["id"])
                    self._forget_note(D.note_id("project", record_id))
                for repo in self._forget_where("repo", "project_id", record_id):
                    self._forget_where("changeset", "repo_id", repo)
                self._forget("project", record_id)
            return {"kind": kind, "id": record_id, "tickets": ids}

    # Files ------------------------------------------------------------------------------------

    def _add_file(self, p):
        """Store a file's bytes in parts and its record, in the caller's transaction."""
        content = p["content"]
        if not isinstance(content, (bytes, bytearray)):
            raise ValueError("Choose a file to attach.")
        if len(content) > D.MAX_FILE_BYTES:
            raise ValueError(f"This file is larger than the {D.MAX_FILE_BYTES // (1024 * 1024)} MB limit.")
        device_only = 1 if p.get("device_only") else 0
        account = self.auth()
        digest = hashlib.sha256(content).hexdigest()
        count = -(-len(content) // D.FILE_PART_BYTES)
        for index in range(count):
            part = D.part_id(digest, index, device_only)
            exists = self.db.execute(
                "SELECT 1 FROM file_parts WHERE account_id=? AND id=?", (account["id"], part)
            ).fetchone()
            if not exists:
                chunk = content[index * D.FILE_PART_BYTES : (index + 1) * D.FILE_PART_BYTES]
                self._save(
                    "file_part",
                    {
                        "id": part,
                        "sha256": digest,
                        "idx": index,
                        "data": base64.b64encode(chunk).decode("ascii"),
                        "device_only": device_only,
                    },
                )
        name = D.safe_file_name(p.get("name", ""))
        if p.get("id") and self.read("file", p["id"]):
            raise ValueError("That file is already stored.")
        return self._save(
            "file",
            {
                # An id given ahead lets a note's text link the picture before it is stored.
                "id": p.get("id", ""),
                "owner_kind": p.get("owner_kind", "ticket"),
                "owner_id": p.get("owner_id", ""),
                "post_id": p.get("post_id", ""),
                "name": name,
                "media_type": p.get("media_type") or guess_media_type(name),
                "size": len(content),
                "sha256": digest,
                "parts": count,
                "role": p.get("role", "other"),
                "version_of": p.get("version_of", ""),
                "created_at": int(time.time() * 1000),
                "device_only": device_only,
            },
        )

    def read_file(self, file_id):
        """The bytes of a stored file, checked against its hash."""
        with self.lock:
            account = self.auth()
            record = self.read("file", file_id)
            if not record:
                raise ValueError("File not found.")
            ids = [D.part_id(record["sha256"], i, record["device_only"]) for i in range(int(record["parts"]))]
            rows = {}
            for start in range(0, len(ids), 500):
                batch = ids[start : start + 500]
                rows.update(
                    (row[0], row[1])
                    for row in self.db.execute(
                        "SELECT id,data FROM file_parts WHERE account_id=? AND id IN ("
                        + ",".join("?" for _ in batch)
                        + ")",
                        [account["id"], *batch],
                    )
                )
            if len(rows) != len(ids):
                raise ValueError("This file has not finished syncing to this device yet.")
            content = b"".join(base64.b64decode(rows[i]) for i in ids)
            if hashlib.sha256(content).hexdigest() != record["sha256"]:
                raise ValueError("This file is damaged: its content does not match its checksum.")
            return content

    def file_copy(self, file_id):
        """A copy of a stored file in this profile's files folder, for opening or dragging out.

        The folder is named after the content hash, so a copy is written once and reused. A
        copy that was edited after opening is replaced, so dragging out always gives the
        stored content.
        """
        record = self.read("file", file_id)
        if not record:
            raise ValueError("File not found.")
        name = record["name"]
        if name.split(".")[0].upper() in WINDOWS_RESERVED:
            name = "_" + name
        folder = self.root / "files" / record["sha256"][:16]
        target = folder / name
        if target.is_file() and target.stat().st_size == record["size"]:
            digest = hashlib.sha256()
            with target.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            if digest.hexdigest() == record["sha256"]:
                return target
        content = self.read_file(file_id)
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / (".partial-" + uuid.uuid4().hex)
        try:
            temporary.write_bytes(content)
            os.replace(temporary, target)
        except PermissionError as exc:
            # Windows refuses to replace a copy that another program has open.
            raise ValueError("Close the open copy of " + record["name"] + " and try again.") from exc
        finally:
            temporary.unlink(missing_ok=True)
        return target

    # Notifications (this device only) -----------------------------------------------------------

    def add_notice(self, notice_id, source, title, body="", target="", created_at=None):
        """Record a notification once; returns False when it was already recorded."""
        if source not in NOTICE_SOURCES:
            raise ValueError("Unknown notification source.")
        values = (
            D.text(notice_id, 300, True),
            source,
            D.text(title, 500, True),
            D.text(body, 2000),
            D.text(target, 300),
            int(time.time() * 1000) if created_at is None else int(created_at),
        )
        with self.atomic():
            account = self.auth()
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO notices(account_id,id,source,title,body,target,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (account["id"], *values),
            )
            cutoff = int(time.time() * 1000) - NOTICE_DAYS * 86_400_000
            self.db.execute(
                "DELETE FROM notices WHERE account_id=? AND created_at<?", (account["id"], cutoff)
            )
            return cursor.rowcount == 1

    def notices(self, limit=100):
        with self.lock:
            account = self.auth()
            return [
                dict(row)
                for row in self.db.execute(
                    "SELECT id,source,title,body,target,created_at,read FROM notices WHERE account_id=? "
                    "ORDER BY created_at DESC, id LIMIT ?",
                    (account["id"], limit),
                )
            ]

    def mark_notices_read(self, ids=None):
        with self.atomic():
            account = self.auth()
            if ids is None:
                self.db.execute("UPDATE notices SET read=1 WHERE account_id=?", (account["id"],))
            else:
                for notice_id in ids:
                    self.db.execute(
                        "UPDATE notices SET read=1 WHERE account_id=? AND id=?", (account["id"], notice_id)
                    )

    # Assistant conversations: on this device only -------------------------------------------

    def chats(self):
        """This account's conversations on this device, newest first, without their messages:
        {"id", "title", "created_at", "updated_at", "pinned", "folder", "mode", "size"}, size in
        bytes with the answers' kept thinking."""
        with self.lock:
            account = self.auth()
            return [
                {**dict(row), "pinned": bool(row["pinned"])}
                for row in self.db.execute(
                    "SELECT c.id,c.title,c.created_at,c.updated_at,"
                    "coalesce(json_extract(c.data,'$.pinned'),0) AS pinned,"
                    "coalesce(json_extract(c.data,'$.folder'),'') AS folder,"
                    "coalesce(json_extract(c.data,'$.mode'),'') AS mode,"
                    "length(CAST(c.data AS BLOB))+coalesce((SELECT sum(r.size) FROM assistant_runs r "
                    "WHERE r.account_id=c.account_id AND r.chat_id=c.id),0) AS size "
                    "FROM assistant_chats c WHERE c.account_id=? ORDER BY c.updated_at DESC, c.id",
                    (account["id"],),
                )
            ]

    def chat(self, chat_id):
        with self.lock:
            account = self.auth()
            row = self.db.execute(
                "SELECT id,title,created_at,updated_at,data FROM assistant_chats WHERE account_id=? AND id=?",
                (account["id"], chat_id),
            ).fetchone()
            if not row:
                return None
            return {
                **json.loads(row["data"]),
                **{k: row[k] for k in ("id", "title", "created_at", "updated_at")},
            }

    def save_chat(self, chat, touch=True):
        """Save a conversation ({"id", "title", ...}); only the newest MAX_CHATS are kept, and
        pinned ones and those filed in a folder always. Without touch (a rename, pin or move)
        it keeps its place in the list."""
        chat_id = D.text(chat.get("id", ""), 120, True)
        title = D.text(chat.get("title") or "New chat", 200)
        data = json.dumps(
            {k: v for k, v in chat.items() if k not in ("id", "title", "created_at", "updated_at")},
            ensure_ascii=False,
        )
        if len(data.encode("utf-8")) > MAX_CHAT_BYTES:
            raise ValueError("This conversation is too long to keep. Start a new chat.")
        now = int(time.time() * 1000)
        with self.atomic():
            account = self.auth()
            self.db.execute(
                "INSERT INTO assistant_chats(account_id,id,title,created_at,updated_at,data) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(account_id,id) DO UPDATE SET title=excluded.title,"
                "updated_at=CASE WHEN ? THEN excluded.updated_at ELSE assistant_chats.updated_at END,"
                "data=excluded.data",
                (account["id"], chat_id, title, int(chat.get("created_at") or now), now, data, bool(touch)),
            )
            self.db.execute(
                "DELETE FROM assistant_chats WHERE account_id=? AND coalesce(json_extract(data,'$.pinned'),0)=0 "
                "AND coalesce(json_extract(data,'$.folder'),'')='' "
                "AND id NOT IN (SELECT id FROM assistant_chats WHERE account_id=? "
                "AND coalesce(json_extract(data,'$.pinned'),0)=0 AND coalesce(json_extract(data,'$.folder'),'')='' "
                "ORDER BY updated_at DESC, id LIMIT ?)",
                (account["id"], account["id"], MAX_CHATS),
            )
            self.db.execute(
                "DELETE FROM assistant_runs WHERE account_id=? AND chat_id NOT IN "
                "(SELECT id FROM assistant_chats WHERE account_id=?)",
                (account["id"], account["id"]),
            )
        return self.chat(chat_id)

    def remove_chat(self, chat_id):
        with self.atomic():
            account = self.auth()
            self.db.execute(
                "DELETE FROM assistant_chats WHERE account_id=? AND id=?", (account["id"], chat_id)
            )
            self.db.execute(
                "DELETE FROM assistant_runs WHERE account_id=? AND chat_id=?", (account["id"], chat_id)
            )

    def save_run(self, chat_id, run):
        """Keep an answer's run record (integrations/trace.py) for its conversation."""
        run_id = D.text(run.get("id", ""), 120, True)
        data = json.dumps(run, ensure_ascii=False)
        size = len(data.encode("utf-8"))
        if size > MAX_RUN_BYTES:
            raise ValueError("This answer's thinking is too long to keep.")
        with self.atomic():
            account = self.auth()
            self.db.execute(
                "INSERT INTO assistant_runs(account_id,id,chat_id,created_at,size,data) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(account_id,id) DO UPDATE SET chat_id=excluded.chat_id,size=excluded.size,"
                "data=excluded.data",
                (
                    account["id"],
                    run_id,
                    chat_id,
                    int(run.get("started_at") or time.time() * 1000),
                    size,
                    data,
                ),
            )

    def run(self, run_id):
        """An answer's run record, or None when it was not kept or was removed."""
        with self.lock:
            account = self.auth()
            row = self.db.execute(
                "SELECT data FROM assistant_runs WHERE account_id=? AND id=?", (account["id"], run_id)
            ).fetchone()
            return json.loads(row["data"]) if row else None

    def runs(self, chat_id):
        """[{"id", "created_at", "size"}] of a conversation's kept runs, oldest first."""
        with self.lock:
            account = self.auth()
            return [
                dict(row)
                for row in self.db.execute(
                    "SELECT id,created_at,size FROM assistant_runs WHERE account_id=? AND chat_id=? "
                    "ORDER BY created_at, id",
                    (account["id"], chat_id),
                )
            ]

    def remove_runs(self, before=None, ids=None):
        """Remove kept thinking: runs started before a time (milliseconds), or these ids. The
        conversations keep their answers and the folded summaries. Returns how many went."""
        with self.atomic():
            account = self.auth()
            if ids is not None:
                ids = list(ids)
                removed = 0
                for start in range(0, len(ids), 500):
                    part = ids[start : start + 500]
                    removed += self.db.execute(
                        "DELETE FROM assistant_runs WHERE account_id=? AND id IN (%s)"
                        % ",".join("?" * len(part)),
                        (account["id"], *part),
                    ).rowcount
                return removed
            return self.db.execute(
                "DELETE FROM assistant_runs WHERE account_id=? AND created_at<?", (account["id"], before or 0)
            ).rowcount

    def drop_inspected(self, keep=5):
        """Clear the Inspector's data (what was sent and received) from all but the newest keep
        runs that have it; the runs keep their thinking. Returns how many were cleared."""
        with self.atomic():
            account = self.auth()
            old = [
                row[0]
                for row in self.db.execute(
                    "SELECT id FROM assistant_runs WHERE account_id=? "
                    "AND json_type(data,'$.inspect') IN ('object','array') "
                    "ORDER BY created_at DESC, id DESC LIMIT -1 OFFSET ?",
                    (account["id"], max(0, int(keep))),
                )
            ]
            for run_id in old:
                self.db.execute(
                    "UPDATE assistant_runs SET data=json_set(data,'$.inspect',json('null')) "
                    "WHERE account_id=? AND id=?",
                    (account["id"], run_id),
                )
                self.db.execute(
                    "UPDATE assistant_runs SET size=length(CAST(data AS BLOB)) WHERE account_id=? AND id=?",
                    (account["id"], run_id),
                )
            return len(old)

    def runs_size(self):
        """Bytes of kept thinking on this device for this account."""
        with self.lock:
            account = self.auth()
            return self.db.execute(
                "SELECT coalesce(sum(size),0) FROM assistant_runs WHERE account_id=?", (account["id"],)
            ).fetchone()[0]

    def auto_placement(self, ticket):
        placement = next((p for p in self.list("placement") if p["ticket_id"] == ticket["id"]), None)
        if placement and placement["manual"]:
            return
        sections = [
            s for s in self.list("section") if s["project_id"] == ticket["project_id"] and not s["archived"]
        ]
        hierarchy = list(sections)
        sections.sort(key=lambda s: (-len(D.section_path(hierarchy, s["id"])), s["sort_order"], s["id"]))
        section = next(
            (s for s in sections if s["rule_field"] and D.section_matches(sections, s, ticket)), None
        )
        self._save(
            "placement",
            {
                "id": placement["id"] if placement else ticket["id"],
                "ticket_id": ticket["id"],
                "section_id": section["id"] if section else "",
                "manual": 0,
                "x": 0,
                "y": 0,
            },
        )

    def timer_action(self, action, ticket_id=None, now=None, entry_id=None):
        with self.atomic():
            a = self.auth()
            timer = self.read("timer", "active")
            now = int(time.time() * 1000) if now is None else now
            if timer and timer["start_at"]:
                if now < timer["start_at"]:
                    raise ValueError("The clock moved backwards. Review this timer before saving.")
                self._save(
                    "entry",
                    {
                        **({"id": entry_id} if entry_id else {}),
                        "ticket_id": timer["ticket_id"],
                        "start_at": timer["start_at"],
                        "end_at": now,
                        "device_id": timer["device_id"],
                    },
                )
                timer = {**timer, "session_ms": timer["session_ms"] + now - timer["start_at"], "start_at": 0}
            if action == "stop":
                return self._save("timer", {"id": "active", **D.DEFINITIONS["timer"]["defaults"]})
            if action == "pause":
                return self._save(
                    "timer", {"id": "active", **(timer or D.DEFINITIONS["timer"]["defaults"]), "paused": 1}
                )
            if action != "start":
                raise ValueError("Unknown timer action.")
            if ticket_id is not None and (not timer or timer["ticket_id"] != ticket_id):
                timer = {**D.DEFINITIONS["timer"]["defaults"], "ticket_id": ticket_id}
            return self._save(
                "timer",
                {
                    **D.DEFINITIONS["timer"]["defaults"],
                    **(timer or {}),
                    "id": "active",
                    "ticket_id": ticket_id if ticket_id is not None else (timer or {}).get("ticket_id", ""),
                    "start_at": now,
                    "paused": 0,
                    "device_id": a["device_id"],
                },
            )

    def _clock(self, action, at, auto=False, day=None):
        """Clock in, out or working late on the work day that holds `at`, in the caller's
        transaction. Returns the saved work day, or None when nothing changed."""
        zone = self.settings()["timezone"]
        day = day or WH.local_day(at, zone).isoformat()
        record = self.read("workday", day) or {"date": day}
        if action == "in":
            spans = WH.clock_in(record, at)
            if spans == record.get("spans"):
                return None
            patch = {"spans": spans, "auto_out": 0}
        elif action == "out":
            if not WH.on_clock(record):
                if auto:
                    return None
                raise ValueError("You are not clocked in.")
            patch = {"spans": WH.clock_out(record, at), "auto_out": 1 if auto else 0}
        else:
            patch = {"late": 1 if action == "late" else 0}
        return self._save("workday", {"id": day, "date": day, **patch})

    def auto_stop(self, now=None):
        """Stop the timer and close open work days whose cut-off has passed (D-092).

        Uses the persisted start times, so a timer left running while DayFrame was closed
        stops at its cut-off rather than when DayFrame opens again. Returns what stopped.
        """
        now = int(time.time() * 1000) if now is None else now
        with self.atomic():
            schedule = self.read("schedule", WH.SCHEDULE_ID)
            if not schedule or not schedule["enabled"] or not schedule["auto_stop"]:
                return {"timer": None, "days": []}
            zone = self.settings()["timezone"]
            stopped = None
            timer = self.read("timer", "active")
            if timer and timer["start_at"]:
                day = WH.local_day(timer["start_at"], zone).isoformat()
                cut, reason = WH.cutoff(schedule, self.read("workday", day), timer["start_at"], zone)
                if cut is not None and now >= cut:
                    entry_id = WH.auto_entry_id(timer)
                    self.timer_action("stop", now=max(cut, timer["start_at"]), entry_id=entry_id)
                    stopped = {
                        "at": cut,
                        "reason": reason,
                        "entry_id": entry_id,
                        "ticket_id": timer["ticket_id"],
                    }
            closed = []
            for record in self.list("workday"):
                cut, reason = WH.clock_cutoff(schedule, record, zone)
                if cut is not None and now >= cut:
                    self._clock("out", cut, auto=True, day=record["id"])
                    closed.append({"date": record["id"], "at": cut, "reason": reason})
            return {"timer": stopped, "days": closed}

    def command(self, method, payload=None):
        p = payload or {}
        self.auth()
        if method == "data.snapshot":
            return self.snapshot()
        if method == "settings.save":
            return self.settings(p)
        if method == "timer.action":
            with self.atomic():
                result = self.timer_action(p["action"], p.get("ticket_id"))
                # The timer is mainly for work: starting it clocks in when work hours are on.
                schedule = self.read("schedule", WH.SCHEDULE_ID)
                if p["action"] == "start" and schedule and schedule["enabled"]:
                    self._clock("in", result["start_at"])
                return result
        if method == "work.auto_stop":
            return self.auto_stop(p.get("now"))
        if method == "examples.load":
            return self.load_examples()
        if method == "demo.load":
            from .demo import load_demo

            return load_demo(self)
        if method == "workspace.clear":
            return self.clear_workspace()
        if method == "trash.delete":
            return self.delete_record(p["kind"], p["id"])
        if method == "trash.restore":
            return self.restore_record(p["kind"], p["id"])
        if method == "trash.purge":
            return self.purge_record(p["kind"], p["id"], p.get("notes", False))
        with self.atomic():
            if method in ("note.save", "note.append"):
                # source says who wrote it (an AI, an import) for the note's version history.
                fields = {k: v for k, v in p.items() if k != "source"}
                save = self.save_note if method == "note.save" else self.append_note
                return save(fields, str(p.get("source", ""))[:20])
            if method == "note.import":
                return self.import_notes(p["notes"])
            if method == "note.unimport":
                return self.unimport_notes(p["notes"])
            if method == "note.merge":
                return self.merge_people(p)
            if method == "note.unmerge":
                return self.unmerge_people(p)
            if method == "review.add":
                return self.review_add(p)
            if method == "review.decide":
                return self.review_decide(p["id"], p["state"], p.get("result"))
            direct = {
                "project.save": "project",
                "block.save": "block",
                "repo.save": "repo",
                "changeset.save": "changeset",
                "post.save": "post",
                "attachment.save": "attachment",
                "template.save": "template",
                "file.save": "file",
                "receipt.save": "receipt",
            }
            if method in direct:
                return self._save(direct[method], p)
            if method == "event.save":
                before = self.read("event", p["id"]) if p.get("id") else None
                event = self._save("event", p)
                self._event_ticket_follows(before, event)
                return event
            if method == "event.capture":
                # A work event and the ticket it is are made together (D-110); other event
                # types, or ticket=False, make a plain calendar entry.
                event = dict(p["event"])
                if event.get("event_type") in D.TICKET_EVENT_TYPES and p.get("ticket", True):
                    fields = {k: v for k, v in (p.get("fields") or {}).items() if k in TICKET_EVENT_FIELDS}
                    event["ticket_id"] = self._event_ticket_for(event, p.get("project_id", ""), fields)["id"]
                return self._save("event", event)
            if method == "event.edit":
                # An event and the ticket it is, edited together from the event's dialog (D-112).
                before = self.read("event", p["event"]["id"])
                event = self._save("event", p["event"])
                self._event_ticket_follows(before, event)
                ticket = self.read("ticket", event["ticket_id"]) if event["ticket_id"] else None
                fields = {k: v for k, v in (p.get("ticket") or {}).items() if k in TICKET_EVENT_FIELDS}
                if ticket and not ticket["deleted_at"] and fields:
                    if fields.get("project_id") and fields["project_id"] != ticket["project_id"]:
                        self._move_ticket(ticket, fields["project_id"])
                    fields.pop("project_id", None)
                    if fields:
                        self.command("ticket.save", {"id": ticket["id"], **fields})
                return self.read("event", event["id"])
            if method == "work.complete":
                return self.complete_work(
                    p["kind"], p["id"], p.get("project_id", ""), p.get("now"), p.get("codes"), p.get("ahead")
                )
            if method == "work.uncomplete":
                return self.uncomplete_work(p)
            if method == "workcode.label":
                return self.label_code(p["label"], p["code_type"], p.get("code_id", ""))
            if method == "work.complete_many":
                return self.complete_many(p["items"], p.get("now"))
            if method == "work.uncomplete_many":
                # Undo for work.complete_many, latest first.
                for done in reversed(p["done"]):
                    self.uncomplete_work(done)
                return len(p["done"])
            if method == "event.make_tickets":
                return self.make_event_tickets(p.get("ids"), p.get("project_id", ""))
            if method == "event.unmake_tickets":
                # Undo for make_event_tickets: the events become plain entries again and the
                # tickets made for them go to the Trash.
                for made in p["made"]:
                    event = self.read("event", made["event"])
                    if event and event["ticket_id"] == made["ticket"]:
                        self._save("event", {"id": event["id"], "ticket_id": ""})
                    ticket = self.read("ticket", made["ticket"])
                    if ticket and not ticket["deleted_at"]:
                        self.delete_record("ticket", made["ticket"])
                return len(p["made"])
            if method == "event.complete_ended":
                return self.complete_ended_events(p.get("now"))
            if method == "event.import":
                return self.import_meetings(p["meetings"], p["first"], p["last"], p.get("now"))
            if method == "event.book_imported":
                return self.book_imported_meetings(p.get("now"))
            if method == "event.unbook_imported":
                # Undo for event.book_imported. The meetings are held, so the next check does
                # not book them again; Book past events still can.
                for done in reversed(p["done"]):
                    self.uncomplete_work(done)
                for done in p["done"]:
                    event = self.read("event", done["id"])
                    link = MI.link_of(event) if event else None
                    if link:
                        details = {**event["details"], MI.LINK: {**link, "hold": True}}
                        self._save("event", {"id": event["id"], "details": details})
                return len(p["done"])
            if method == "file.add":
                return self._add_file(p)
            if method == "file.add_many":
                # Several files from one drop or file dialog are stored together or not at all.
                return [self._add_file(item) for item in p["files"]]
            if method == "file.save_many":
                return [self._save("file", item) for item in p["files"]]
            if method == "receipt.add_many":
                # Each file becomes one receipt; all of them are saved together or not at all.
                now = int(time.time() * 1000)
                created = []
                for item in p["files"]:
                    receipt = self._save("receipt", {"created_at": now, "device_only": 1})
                    self._add_file(
                        {
                            **item,
                            "owner_kind": "receipt",
                            "owner_id": receipt["id"],
                            "role": "receipt",
                            "device_only": True,
                        }
                    )
                    created.append(receipt)
                return created
            if method == "receipt.save_many":
                return [self._save("receipt", item) for item in p["receipts"]]
            if method == "relation.save":
                # A related link has no direction; one id per pair lets two devices converge.
                if "ticket_id" in p or "other_id" in p:
                    first, second = sorted((p.get("ticket_id", ""), p.get("other_id", "")))
                    p = {
                        **p,
                        "id": p.get("id") or first + ":" + second,
                        "ticket_id": first,
                        "other_id": second,
                    }
                return self._save("relation", p)
            if method == "ticket.capture":
                # Capture, inherited fields and explicit map placement form one transaction.
                ticket = self.command("ticket.save", p["ticket"])
                if ticket.get("parent_id"):
                    self.command(
                        "ticket.relate", {"parent_id": ticket["parent_id"], "child_id": ticket["id"]}
                    )
                if p.get("section_id"):
                    self.command(
                        "placement.save",
                        {
                            "ticket_id": ticket["id"],
                            "section_id": p["section_id"],
                            "manual": 1,
                            "x": 0,
                            "y": 0,
                        },
                    )
                if p.get("block"):
                    # Planned work time, separate from the deadline (D-108).
                    block = p["block"]
                    self.command(
                        "block.save",
                        {
                            "ticket_id": ticket["id"],
                            "date": block.get("date", ""),
                            "start_time": block.get("start_time", ""),
                            "end_time": block.get("end_time", ""),
                        },
                    )
                return self.read("ticket", ticket["id"])
            if method == "ticket.create_many":
                # A template's tickets (a job and its follow-ups) are made together or not at
                # all; parents come before their children in the list.
                tickets = p.get("tickets")
                if not isinstance(tickets, list) or not tickets or len(tickets) > 51:
                    raise ValueError("Give between 1 and 51 tickets.")
                return [
                    self.command(
                        "ticket.capture",
                        {"ticket": t, "section_id": p.get("section_id", "") if i == 0 else ""},
                    )
                    for i, t in enumerate(tickets)
                ]
            if method == "post.capture":
                # A comment and its screenshots are saved together or not at all.
                post = self._save("post", p["post"])
                for attachment in p.get("attachments", []):
                    self._save(
                        "attachment", {**attachment, "ticket_id": post["ticket_id"], "post_id": post["id"]}
                    )
                return post
            if method == "ticket.relate":
                child = self.read("ticket", p["child_id"])
                parent = self.read("ticket", p["parent_id"])
                if not child or not parent or child["project_id"] != parent["project_id"]:
                    raise ValueError("Choose two tickets in the same project.")
                patch = {"parent_id": parent["id"]}
                if p.get("inherit", True):
                    patch["labels"] = list(dict.fromkeys(child["labels"] + parent["labels"]))
                    for field in ("component", "milestone"):
                        if not child[field] and parent[field]:
                            patch[field] = parent[field]
                child = self._save("ticket", {"id": child["id"], **patch})
                self.auto_placement(child)
                placements = {x["ticket_id"]: x for x in self.list("placement")}
                own = placements.get(child["id"])
                anchor = placements.get(parent["id"])
                if own and not own["section_id"] and anchor and anchor["section_id"]:
                    self._save(
                        "placement",
                        {
                            "id": own["id"],
                            "ticket_id": child["id"],
                            "section_id": anchor["section_id"],
                            "manual": 1,
                            "x": anchor["x"] + 210,
                            "y": anchor["y"],
                        },
                    )
                return child
            if method == "map.save":
                # Layout only: section position and size, card coordinates. Classification and
                # links go through their own commands.
                for record in p["records"]:
                    if record["kind"] not in ("section", "placement"):
                        raise ValueError("Unsupported map change.")
                    allowed = {"id", "x", "y", "width", "height", "placed"}
                    if set(record["data"]) - allowed:
                        raise ValueError("Unsupported map change.")
                    if not self.read(record["kind"], record["data"]["id"]):
                        raise ValueError("That map item no longer exists.")
                    self._save(record["kind"], record["data"])
                return True
            if method == "section.remove":
                # Nested sections move up a level and cards go back to automatic placement
                # (Unsorted unless a rule matches). The record is kept, archived, for Undo.
                section = self.read("section", p["id"])
                if not section or section["archived"]:
                    raise ValueError("That section was already removed.")
                for other in self.list("section"):
                    if other["archived"] or other["id"] == section["id"]:
                        continue
                    patch = {}
                    if other["parent_id"] == section["id"]:
                        patch.update(parent_id=section["parent_id"], placed=0, x=0, y=0)
                    if section["id"] in other["predecessor_ids"]:
                        patch["predecessor_ids"] = [x for x in other["predecessor_ids"] if x != section["id"]]
                    if patch:
                        self._save("section", {"id": other["id"], **patch})
                released = []
                for placement in self.list("placement"):
                    if placement["section_id"] == section["id"]:
                        self._save(
                            "placement",
                            {"id": placement["id"], "section_id": "", "manual": 0, "x": 0, "y": 0},
                        )
                        released.append(placement["ticket_id"])
                removed = self._save(
                    "section", {"id": section["id"], "archived": 1, "parent_id": "", "predecessor_ids": []}
                )
                for ticket_id in released:
                    self.auto_placement(self.read("ticket", ticket_id))
                return removed
            if method == "section.group":
                # A new section and the chosen cards moved into it, in one step.
                tickets = [self.read("ticket", ticket_id) for ticket_id in dict.fromkeys(p["ticket_ids"])]
                if not tickets or any(not t or t["archived"] for t in tickets):
                    raise ValueError("Choose the tickets to group.")
                if len({t["project_id"] for t in tickets}) != 1:
                    raise ValueError("Choose tickets from one project.")
                section = self._save("section", {**p["section"], "project_id": tickets[0]["project_id"]})
                for index, ticket in enumerate(tickets):
                    self.command(
                        "placement.save",
                        {
                            "ticket_id": ticket["id"],
                            "section_id": section["id"],
                            "manual": 1,
                            "x": 0,
                            "y": index * (ML.CARD_HEIGHT + ML.CARD_GAP),
                        },
                    )
                return section
            if method == "ticket.relate_many":
                # Several children for one parent: one confirmation, one transaction, one Undo.
                children = list(dict.fromkeys(p["child_ids"]))
                if not children or p["parent_id"] in children:
                    raise ValueError("Choose a parent that is not one of the selected tickets.")
                return [
                    self.command("ticket.relate", {"parent_id": p["parent_id"], "child_id": child})
                    for child in children
                ]
            if method == "ticket.set_links":
                # One ticket's whole list of blockers, blocked tickets or related tickets in
                # one transaction; Undo saves the previous list the same way.
                ticket = self.read("ticket", p["ticket_id"])
                if not ticket or ticket["archived"]:
                    raise ValueError("Ticket not found.")
                kind = p["kind"]
                if kind not in D.LINK_KINDS:
                    raise ValueError("Choose blockers, blocked tickets or related tickets.")
                others = list(dict.fromkeys(p["other_ids"]))
                if ticket["id"] in others:
                    raise ValueError("A ticket cannot be linked to itself.")
                tickets = self.list("ticket")
                by_id = {t["id"]: t for t in tickets}
                for other in others:
                    record = by_id.get(other)
                    if not record or record["archived"]:
                        raise ValueError("Ticket not found.")
                    # Related links may join projects (D-107); blockers stay inside one.
                    if kind != "related" and record["project_id"] != ticket["project_id"]:
                        raise ValueError("Link tickets in the same project.")
                if kind == "blocked_by":
                    # Archived blockers are not offered for editing, so they stay as they are.
                    kept = [d for d in ticket["dependencies"] if d in by_id and by_id[d]["archived"]]
                    self._save(
                        "ticket", {"id": ticket["id"], "dependencies": list(dict.fromkeys(kept + others))}
                    )
                elif kind == "blocks":
                    changed = [
                        o
                        for o in tickets
                        if not o["archived"]
                        and o["project_id"] == ticket["project_id"]
                        and (o["id"] in others) != (ticket["id"] in o["dependencies"])
                    ]
                    # Removals first, so swapping links never looks like a cycle half way through.
                    for other in sorted(changed, key=lambda o: o["id"] in others):
                        deps = [d for d in other["dependencies"] if d != ticket["id"]]
                        if other["id"] in others:
                            deps.append(ticket["id"])
                        self._save("ticket", {"id": other["id"], "dependencies": deps})
                else:
                    current = {}
                    for r in self.list("relation"):
                        if ticket["id"] in (r["ticket_id"], r["other_id"]):
                            current[r["other_id"] if r["ticket_id"] == ticket["id"] else r["ticket_id"]] = r
                    for other_id, r in current.items():
                        wanted = 0 if other_id in others else 1
                        if r["archived"] != wanted:
                            self._save("relation", {"id": r["id"], "archived": wanted})
                    for other_id in others:
                        if other_id not in current:
                            self.command("relation.save", {"ticket_id": ticket["id"], "other_id": other_id})
                return {"ticket_id": ticket["id"], "kind": kind, "other_ids": others}
            if method == "placement.move_many":
                return [
                    self.command(
                        "placement.save",
                        {
                            "ticket_id": item["ticket_id"],
                            "section_id": p["section_id"],
                            "manual": 1,
                            "x": item["x"],
                            "y": item["y"],
                        },
                    )
                    for item in p["items"]
                ]
            if method == "map.restore":
                for record in p["records"]:
                    self._save(record["kind"], record["data"])
                return True
            if method == "ticket.save":
                ticket = self._save("ticket", p)
                self.auto_placement(ticket)
                if ticket["ticket_type"] == D.EVENT_TICKET and "title" in p:
                    # An event ticket and its event share one title (D-110).
                    for event in self.list("event"):
                        if event["ticket_id"] == ticket["id"] and event["title"] != ticket["title"]:
                            self._save("event", {"id": event["id"], "title": ticket["title"]})
                return ticket
            if method == "section.save":
                original = self.read("section", p.get("id", ""))
                section = self._save("section", p)
                if original and "parent_id" in p and original.get("parent_id") != section["parent_id"]:
                    sections = self.list("section")
                    descendants = {
                        s["id"]
                        for s in sections
                        if section["id"] in [x["id"] for x in D.section_path(sections, s["id"])]
                    }
                    for placement in self.list("placement"):
                        if placement["section_id"] in descendants:
                            ticket = self.read("ticket", placement["ticket_id"])
                            patch = D.section_classification(sections, placement["section_id"], ticket)
                            if patch:
                                self._save("ticket", {"id": ticket["id"], **patch})
                for ticket in self.list("ticket"):
                    if ticket["project_id"] == section["project_id"]:
                        self.auto_placement(ticket)
                return section
            if method == "placement.save":
                ticket = self.read("ticket", p["ticket_id"])
                if not ticket:
                    raise ValueError("Ticket not found.")
                if p.get("section_id"):
                    section = self.read("section", p["section_id"])
                    if not section or section["project_id"] != ticket["project_id"]:
                        raise ValueError("Invalid section.")
                    patch = D.section_classification(self.list("section"), section["id"], ticket)
                    if patch:
                        ticket = self._save("ticket", {"id": ticket["id"], **patch})
                placement = self._save("placement", {**p, "id": ticket["id"], "manual": p.get("manual", 1)})
                if not placement["manual"]:
                    self.auto_placement(ticket)
                return placement
            if method == "placement.restore":
                ticket = self._save("ticket", {"id": p["ticket_id"], **p["classification"]})
                return self._save(
                    "placement", {**p["placement"], "id": ticket["id"], "ticket_id": ticket["id"]}
                )
            if method == "time.add":
                return self._save("entry", {**p, "device_id": self.account["device_id"]})
            if method in ("time.remove", "time.restore"):
                # Removing sessions keeps them, archived, so Undo and other devices can follow.
                removed = []
                for entry_id in dict.fromkeys(p["ids"]):
                    if not self.read("entry", entry_id):
                        raise ValueError("That session no longer exists.")
                    removed.append(
                        self._save("entry", {"id": entry_id, "archived": 1 if method == "time.remove" else 0})
                    )
                return removed
            if method == "time.codes":
                # The PJCD and 業務CD of several sessions at once ("" = follow the defaults).
                saved = []
                for item in p["items"]:
                    if set(item) - {"id", "pj_code", "task_code"}:
                        raise ValueError("Only a session's codes can be set here.")
                    if not self.read("entry", item.get("id", "")):
                        raise ValueError("That session no longer exists.")
                    saved.append(self._save("entry", item))
                return saved
            if method == "time.split":
                # One session becomes several, end to end; the first part keeps the original id.
                entry = self.read("entry", p["id"])
                if not entry:
                    raise ValueError("That session no longer exists.")
                parts = []
                for index, (start, end, piece) in enumerate(WH.split_entry(entry, p["pieces"])):
                    parts.append(
                        self._save(
                            "entry",
                            {
                                **({"id": entry["id"]} if index == 0 else {}),
                                "ticket_id": piece.get("ticket_id", ""),
                                "start_at": start,
                                "end_at": end,
                                "note": D.text(piece.get("note", ""), 500),
                                "device_id": entry["device_id"],
                            },
                        )
                    )
                return parts
            if method == "schedule.save":
                return self._save("schedule", {**p, "id": WH.SCHEDULE_ID})
            if method == "workday.clock":
                if p.get("action") not in ("in", "out", "late", "on_time"):
                    raise ValueError("Clock in, clock out or work late.")
                at = int(time.time() * 1000)
                if p["action"] == "out":
                    # Clocking out ends the work timer too.
                    timer = self.read("timer", "active")
                    if timer and timer["start_at"]:
                        self.timer_action("stop", now=max(at, timer["start_at"]))
                return self._clock(p["action"], at, day=p.get("date"))
            if method == "workday.save":
                if not p.get("id") or p.get("date", p["id"]) != p["id"]:
                    raise ValueError("A work day is saved under its date.")
                D.calendar_date(p["id"])
                return self._save("workday", {**p, "date": p["id"]})
            if method == "workcode.save":
                return self._save("workcode", p)
            if method == "workweek.save":
                D.calendar_date(p.get("week_start", ""))
                return self._save(
                    "workweek",
                    {**p, "id": p["week_start"], "updated_at": int(time.time() * 1000)},
                )
            raise ValueError("Unsupported action.")

    def backup(self, destination):
        destination = Path(destination)
        if destination.resolve() == (self.root / "timemanager.db").resolve():
            raise ValueError("Choose a different file for the backup.")
        # closing() releases the file as soon as the copy is done, so it can be moved or opened.
        with self.lock, closing(sqlite3.connect(destination)) as other:
            self.db.backup(other)
        return str(destination)

    def workspace_counts(self):
        """How many records of each kind the signed-in account has, plus unsent changes."""
        with self.lock:
            account = self.auth()
            counts = {
                kind: self.db.execute(
                    f"SELECT count(*) FROM {D.DEFINITIONS[kind]['table']} WHERE account_id=?",
                    (account["id"],),
                ).fetchone()[0]
                for kind in D.DEFINITIONS
            }
            counts["pending"] = self.db.execute(
                "SELECT count(*) FROM outbox WHERE account_id=?", (account["id"],)
            ).fetchone()[0]
            return counts

    def clear_workspace(self):
        """Delete every record of the signed-in account and start over with an empty workspace.

        A complete backup is written to the profile's backups folder and checked before
        anything is deleted. The account, its password and the appearance preferences
        stay. Sync history goes too, and the hub connection is switched off: the hub has
        no delete operation, so a connected device would only download everything again.
        """
        with self.lock:
            account = self.auth()
            counts = self.workspace_counts()
            folder = self.root / "backups"
            folder.mkdir(exist_ok=True)
            name = "before-clear-" + time.strftime("%Y%m%d-%H%M%S")
            target = folder / (name + ".db")
            number = 1
            while target.exists():
                number += 1
                target = folder / (name + "-" + str(number) + ".db")
            self.backup(target)
            copy_ = sqlite3.connect(target)
            try:
                saved = copy_.execute(
                    "SELECT count(*) FROM tickets WHERE account_id=?", (account["id"],)
                ).fetchone()[0]
                if copy_.execute("PRAGMA quick_check").fetchone()[0] != "ok" or saved != counts["ticket"]:
                    raise ValueError("The backup could not be verified, so nothing was deleted.")
            finally:
                copy_.close()
            with self.atomic():
                for table in WORKSPACE_TABLES:
                    self.db.execute(f"DELETE FROM {table} WHERE account_id=?", (account["id"],))
                row = self.db.execute(
                    "SELECT data FROM settings WHERE account_id=?", (account["id"],)
                ).fetchone()
                if row:
                    kept = {k: v for k, v in json.loads(row[0]).items() if k not in WORKSPACE_PREFERENCES}
                    self.db.execute(
                        "UPDATE settings SET data=? WHERE account_id=?", (json.dumps(kept), account["id"])
                    )
            try:
                # Hand the space used by screenshots, stored diffs and files back to the disk.
                self.db.execute("VACUUM")
            except sqlite3.Error:
                pass
            # Local copies made for opening files belong to the cleared records.
            shutil.rmtree(self.root / "files", ignore_errors=True)
            return {"backup": str(target), "removed": counts}

    def import_database(self, source):
        if self.status()["configured"]:
            raise ValueError("Import is available only before creating an account on this device.")
        source = Path(source).resolve()
        if source == (self.root / "timemanager.db").resolve():
            raise ValueError("Choose a different database.")
        # Importing someone else's account data never imports their local unlock.
        self._forget_session()
        with self.lock, sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as original:
            tables = {r[0] for r in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"accounts", "tickets", "schema_migrations"}.issubset(tables):
                raise ValueError("That is not a DayFrame database.")
            if original.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] not in range(
                1, SCHEMA_VERSION + 1
            ):
                raise ValueError("Unsupported database version.")
            if original.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("The source database failed its integrity check.")
            original.backup(self.db)
            self._migrate()
        self.db.execute("PRAGMA foreign_keys=ON")
        return self.status()

    def load_examples(self):
        with self.atomic():
            if self.list("project"):
                raise ValueError("Examples can only be loaded into an empty workspace.")
            today = date.fromisoformat(D.day_key(self.settings()["timezone"]))
            day = lambda n: (today + timedelta(days=n)).isoformat()
            website = self._save(
                "project",
                {
                    "name": "Website",
                    "project_key": "WEB",
                    "description": "Example workspace — replace it with your own project.",
                },
            )
            home = self._save("project", {"name": "Home", "project_key": "HOME"})
            learning = self._save("project", {"name": "Learning", "project_key": "LEARN"})
            self._save(
                "section",
                {
                    "project_id": website["id"],
                    "name": "Frontend",
                    "rule_field": "component",
                    "rule_value": "Frontend",
                },
            )
            self._save(
                "section",
                {
                    "project_id": website["id"],
                    "name": "Release 1",
                    "rule_field": "milestone",
                    "rule_value": "R1",
                    "sort_order": 1,
                },
            )
            first = self._save(
                "ticket",
                {
                    "project_id": website["id"],
                    "title": "Sketch project views",
                    "status": "done",
                    "estimate_min": 80,
                    "component": "Frontend",
                },
            )
            active = self._save(
                "ticket",
                {
                    "project_id": website["id"],
                    "title": "Build project dashboard",
                    "status": "doing",
                    "priority": "high",
                    "estimate_min": 120,
                    "component": "Frontend",
                    "due_date": day(2),
                    "pinned": 1,
                    "labels": ["ui", "dashboard"],
                    "dependencies": [first["id"]],
                    "description": "Create a clear overview for projects, tickets, and tracked time.",
                    "checklist": [
                        {"text": "Layout structure", "done": True},
                        {"text": "Ticket summary", "done": False},
                        {"text": "Timer widget", "done": False},
                    ],
                },
            )
            examples = [
                {
                    "project_id": website["id"],
                    "title": "Review navigation",
                    "status": "ready",
                    "estimate_min": 45,
                    "component": "Frontend",
                    "due_date": day(0),
                    "pinned": 1,
                },
                {
                    "project_id": website["id"],
                    "title": "Add timer shortcuts",
                    "status": "review",
                    "estimate_min": 60,
                    "milestone": "R1",
                    "dependencies": [active["id"]],
                },
                {"project_id": website["id"], "title": "Write setup notes", "estimate_min": 30},
                {
                    "project_id": home["id"],
                    "title": "Plan weekend errands",
                    "status": "ready",
                    "estimate_min": 30,
                    "pinned": 1,
                    "due_date": day(0),
                },
                {
                    "project_id": learning["id"],
                    "title": "Read chapter 4",
                    "estimate_min": 30,
                    "due_date": day(0),
                },
                {
                    "project_id": website["id"],
                    "title": "Update project notes",
                    "status": "ready",
                    "due_date": day(-2),
                },
            ]
            for item in examples:
                self._save("ticket", item)
            for ticket in self.list("ticket"):
                self.auto_placement(ticket)
            for event in [
                {"title": "Weekly planning", "start_time": "09:00", "end_time": "10:00"},
                {"title": "Lunch", "start_time": "12:00", "end_time": "13:00"},
                {"title": "Walk", "start_time": "17:00", "end_time": "17:30", "event_type": "routine"},
            ]:
                self._save("event", {"date": day(0), **event})
            self._save(
                "block",
                {"ticket_id": active["id"], "date": day(0), "start_time": "10:00", "end_time": "12:00"},
            )
            for title, n in (("Project launch", 14), ("Weekend trip", 18), ("Annual review", 30)):
                self._save("event", {"title": title, "date": day(n), "major": 1})
            front = next(
                sec
                for sec in self.list("section")
                if sec["project_id"] == website["id"] and sec["name"] == "Frontend"
            )
            self._save(
                "section",
                {
                    "project_id": website["id"],
                    "name": "Calendar",
                    "parent_id": front["id"],
                    "rule_field": "label",
                    "rule_value": "calendar",
                    "sort_order": 2,
                },
            )
            calendar_ticket = self._save(
                "ticket",
                {
                    "project_id": website["id"],
                    "title": "Build week timeline",
                    "component": "Frontend",
                    "labels": ["calendar"],
                    "parent_id": active["id"],
                    "estimate_min": 60,
                },
            )
            self.auto_placement(calendar_ticket)
            for title, n, kind, length in (
                ("Family birthday", 2, "birthday", 0),
                ("Weekend away", 3, "trip", 2),
            ):
                self._save(
                    "event",
                    {
                        "title": title,
                        "date": day(n),
                        "end_date": day(n + length),
                        "start_time": "",
                        "end_time": "",
                        "event_type": kind,
                        "recurrence": "yearly" if kind == "birthday" else "",
                        "description": "Example event details",
                        "location": "Home" if kind == "birthday" else "Kyoto",
                    },
                )
            self._save(
                "note",
                {
                    "title": "Welcome to DayFrame",
                    "body": "This is an example workspace. The same tickets appear on your board, map, and daily plan.",
                    "project_id": website["id"],
                },
            )
        return True

    def close(self):
        with self.lock:
            self.db.close()
