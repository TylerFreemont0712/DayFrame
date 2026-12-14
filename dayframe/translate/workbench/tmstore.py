"""Translation memory persistence: units learned from approvals, and the index at a watermark.

Units are never edited: a replacement retires the old unit. A unit is visible at watermark W
(an event id) when ``created_seq <= W and (retired_seq is null or retired_seq > W)``, which
makes a pipeline run replayable.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from ..config import ProjectConfig, sha256_text
from ..context.classify import context_key
from ..text.normalize import match_form
from ..tm.index import REFERENCE_PREFIX, TMEntry, TMIndex
from .common import project_config

# Raised whenever TM units are deleted, so cached indexes notice the memory changed.
TM_PURGE_SETTING = "tm.purge_seq"
VISIBLE = "created_seq <= ? AND (retired_seq IS NULL OR retired_seq > ?)"


def current_watermark(db):
    return db.latest_event_id()


def segment_context_key(config, seg):
    return context_key(config.context.tm_context_fields, seg["context_class"], seg["speaker"])


def _standing(origin):
    """Which existing units make a new one redundant: any unit for a reference unit, but only
    non-reference units for one of the owner's own."""
    if origin.startswith(REFERENCE_PREFIX):
        return ""
    return " AND origin NOT LIKE '%s%%'" % REFERENCE_PREFIX


def _scope(project_id):
    return ("project_id IS NULL", ()) if project_id is None else ("project_id=?", (project_id,))


def add_unit(
    db, *, project, ja_text, en_text, context, origin, orig_direction, actor, segment_id=None, config=None
):
    """Append a unit (nothing when an identical active unit exists); returns the new unit's id.
    A reference unit (``corpus:…``) never stands in for one of the owner's own."""
    cfg = config or (project_config(project) if project else ProjectConfig())
    opts = cfg.normalization.options()
    ja_match, en_match = match_form(ja_text, "ja", opts), match_form(en_text, "en", opts)
    ja_hash, en_hash = sha256_text(ja_match), sha256_text(en_match)
    project_id = project["id"] if project else None
    scope, params = _scope(project_id)
    active = db.one(
        "tm_units",
        "SELECT * FROM tm_units WHERE ja_hash=? AND en_hash=? AND context_key=? AND retired_seq IS NULL AND "
        + scope
        + _standing(origin)
        + " ORDER BY id LIMIT 1",
        (ja_hash, en_hash, context, *params),
    )
    if (
        active is not None
        and active["ja_text"] == ja_text
        and active["en_text"] == en_text
        and (segment_id is None or active["segment_id"] == segment_id)
    ):
        return None
    event = db.emit(
        actor,
        "tm.unit_added",
        "tm_unit",
        project_id=project_id,
        payload={"segment_id": segment_id, "origin": origin, "context_key": context},
    )
    if segment_id is not None:
        retire_for_segment(db, segment_id, event)
    unit = db.insert(
        "tm_units",
        {
            "project_id": project_id,
            "ja_text": ja_text,
            "en_text": en_text,
            "ja_match": ja_match,
            "en_match": en_match,
            "ja_hash": ja_hash,
            "en_hash": en_hash,
            "context_key": context,
            "origin": origin,
            "orig_direction": orig_direction,
            "segment_id": segment_id,
            "approved_by": actor,
            "created_seq": event,
            "created_at": _now(),
        },
    )
    db.execute("UPDATE events SET entity_id=? WHERE id=?", (unit, event))
    return unit


def add_units(db, *, project, pairs, context, origin, orig_direction, actor):
    """Append many units under one ``tm.units_added`` event (bulk imports). A pair identical to
    an active unit in the same scope and context is skipped, and so is a repeat inside
    ``pairs``. Returns the new units' count."""
    cfg = project_config(project) if project else ProjectConfig()
    opts = cfg.normalization.options()
    project_id = project["id"] if project else None
    scope, params = _scope(project_id)
    have = {
        (r[0], r[1])
        for r in db.execute(
            "SELECT ja_text, en_text FROM tm_units WHERE context_key=? AND retired_seq IS NULL AND "
            + scope
            + _standing(origin),
            (context, *params),
        )
    }
    fresh = []
    for ja_text, en_text in pairs:
        if (ja_text, en_text) in have:
            continue
        have.add((ja_text, en_text))
        fresh.append((ja_text, en_text, match_form(ja_text, "ja", opts), match_form(en_text, "en", opts)))
    if not fresh:
        return 0
    event = db.emit(
        actor,
        "tm.units_added",
        "tm_unit",
        project_id=project_id,
        payload={"origin": origin, "context_key": context, "count": len(fresh)},
    )
    now = _now()
    db.executemany(
        "INSERT INTO tm_units (project_id, ja_text, en_text, ja_match, en_match, ja_hash, en_hash,"
        " context_key, origin, orig_direction, segment_id, approved_by, created_seq, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?,?,?)",
        [
            (project_id, ja, en, ja_m, en_m, sha256_text(ja_m), sha256_text(en_m), context, origin,
             orig_direction, actor, event, now)
            for ja, en, ja_m, en_m in fresh
        ],
    )  # fmt: skip
    return len(fresh)


def retire_for_segment(db, segment_id, seq):
    cursor = db.execute(
        "UPDATE tm_units SET retired_seq=? WHERE segment_id=? AND retired_seq IS NULL", (seq, segment_id)
    )
    return cursor.rowcount


def learn_from_segment(db, *, seg, project, target, origin, actor):
    config = project_config(project)
    ja, en = (seg["source_raw"], target) if seg["source_lang"] == "ja" else (target, seg["source_raw"])
    direction = "ja>en" if seg["source_lang"] == "ja" else "en>ja"
    return add_unit(
        db,
        project=project,
        ja_text=ja,
        en_text=en,
        context=segment_context_key(config, seg),
        origin=origin,
        orig_direction=direction,
        actor=actor,
        segment_id=seg["id"],
        config=config,
    )


def unlearn_segment(db, *, seg, project_id, actor):
    active = db.scalar(
        "SELECT count(*) FROM tm_units WHERE segment_id=? AND retired_seq IS NULL", (seg["id"],)
    )
    if not active:
        return 0
    event = db.emit(actor, "tm.unit_retired", "segment", entity_id=seg["id"], project_id=project_id)
    return retire_for_segment(db, seg["id"], event)


def load_index(db, project_id, source_lang, watermark, include_corpora=True):
    """Units of this project plus global units visible at ``watermark``, keyed by ``source_lang``
    (either side of a unit can be the source)."""
    ja = source_lang == "ja"
    columns = (
        "id, ja_text, en_text, ja_match, ja_hash" if ja else "id, en_text, ja_text, en_match, en_hash"
    ) + ", context_key, origin, project_id, segment_id"
    sql = "SELECT %s FROM tm_units WHERE %s AND (project_id=? OR project_id IS NULL)" % (columns, VISIBLE)
    if not include_corpora:
        sql += " AND origin NOT LIKE '%s%%'" % REFERENCE_PREFIX
    entries = [TMEntry(*r) for r in db.execute(sql + " ORDER BY id", (watermark, watermark, project_id))]
    return TMIndex(entries, project_id=project_id)


def mark_tm_changed(db):
    """Make every TM cache reload; call after emitting the delete event."""
    db.set_setting(TM_PURGE_SETTING, db.latest_event_id())


def tm_version(db):
    """Changes whenever a unit is added, retired or deleted (workspace-wide, from the indexes)."""
    created = db.scalar("SELECT max(created_seq) FROM tm_units") or 0
    retired = db.scalar("SELECT max(retired_seq) FROM tm_units") or 0
    purged = db.setting(TM_PURGE_SETTING, 0)
    return max(int(created), int(retired), int(purged) if isinstance(purged, int) else 0)


class IndexCache:
    """The last few TM indexes, keyed by database, project, language, TM version and corpora."""

    def __init__(self, size=6):
        self._lock = threading.Lock()
        self._size = size
        self._items = OrderedDict()

    def get(self, key):
        with self._lock:
            hit = self._items.get(key)
            if hit is not None:
                self._items.move_to_end(key)
            return hit

    def put(self, key, index):
        with self._lock:
            self._items[key] = index
            while len(self._items) > self._size:
                self._items.popitem(last=False)


CACHE = IndexCache()


def _now():
    from .db import utcnow

    return utcnow()
