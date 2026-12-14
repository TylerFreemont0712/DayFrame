"""Permanent deletion of documents, projects, glossaries and terms.

The workbench archives by default and keeps history. Deleting is the one exception, for clearing
out work that is no longer wanted (a trial, a wrong import, starting over). It is always an
explicit request from the owner; the database is backed up first (reason ``pre-delete``); what
goes includes its history (revisions, flags, questions, proposals, edits, events), and one
``*.deleted`` event records what was removed.

The helpers run inside the caller's write transaction and delete children before parents, so
the RESTRICT foreign keys hold throughout.
"""

from __future__ import annotations

from .common import chunks, marks
from .tmstore import TM_PURGE_SETTING, mark_tm_changed

# Workspace-wide glossaries (starter library, reference corpora): deleting a project unlinks
# them but never deletes them.
SHARED_GLOSSARY_PREFIXES = ("Starter: ", "Reference: ")

__all__ = [
    "SHARED_GLOSSARY_PREFIXES",
    "TM_PURGE_SETTING",
    "mark_tm_changed",
    "owned_glossaries",
    "purge_concepts",
    "purge_document",
    "purge_glossary",
    "purge_project",
    "purge_segments",
    "report",
]


def report(entity, entity_id, name, counts, backup):
    return {
        "entity": entity,
        "entity_id": entity_id,
        "name": name,
        "counts": dict(sorted(counts.items())),
        "backup": backup,
    }


def _add(counts, key, n):
    if n:
        counts[key] = counts.get(key, 0) + int(n)


def _delete(db, sql, params=()):
    return db.execute(sql, params).rowcount


def _in(db, sql, ids, counts=None, key=None, extra=()):
    total = 0
    for chunk in chunks(ids):
        total += _delete(db, sql % marks(chunk), (*extra, *chunk))
    if counts is not None and key:
        _add(counts, key, total)
    return total


def purge_segments(db, segment_ids, *, forget_tm, counts):
    """Delete lines with their translations, revisions, flags, questions, edits, run results,
    proposals and events. ``forget_tm`` also deletes the memory units learned from them;
    otherwise those units stay, detached from the deleted lines."""
    ids = sorted(set(segment_ids))
    for chunk in chunks(ids):
        t_ids = [
            r[0]
            for r in db.execute("SELECT id FROM translations WHERE segment_id IN (%s)" % marks(chunk), chunk)
        ]
        _in(db, "DELETE FROM translation_revisions WHERE translation_id IN (%s)", t_ids, counts, "revisions")
    _in(db, "DELETE FROM translations WHERE segment_id IN (%s)", ids, counts, "translations")
    _in(db, "DELETE FROM segment_flags WHERE segment_id IN (%s)", ids)
    _in(db, "DELETE FROM queries WHERE segment_id IN (%s)", ids, counts, "queries")
    _in(db, "DELETE FROM edit_events WHERE segment_id IN (%s)", ids)
    _in(db, "DELETE FROM drafts WHERE entity='segment' AND entity_id IN (%s)", ids)
    _in(db, "DELETE FROM job_results WHERE segment_id IN (%s)", ids)
    _in(
        db,
        "DELETE FROM phrase_pairs WHERE alignment_id IN (SELECT id FROM alignments WHERE segment_id IN (%s))",
        ids,
    )
    _in(db, "DELETE FROM alignments WHERE segment_id IN (%s)", ids, counts, "alignments")
    _in(db, "DELETE FROM fit_changes WHERE segment_id IN (%s)", ids, counts, "fit changes")
    _in(db, "DELETE FROM proposals WHERE entity='segment' AND entity_id IN (%s)", ids, counts, "proposals")
    if forget_tm:
        _in(db, "DELETE FROM tm_units WHERE segment_id IN (%s)", ids, counts, "tm_units")
    else:
        _in(db, "UPDATE tm_units SET segment_id=NULL WHERE segment_id IN (%s)", ids)
    _in(db, "DELETE FROM events WHERE entity='segment' AND entity_id IN (%s)", ids, counts, "events")
    _in(db, "DELETE FROM segments WHERE id IN (%s)", ids, counts, "segments")


def purge_document(db, document_id, *, forget_tm, counts):
    seg_ids = [r[0] for r in db.execute("SELECT id FROM segments WHERE document_id=?", (document_id,))]
    purge_segments(db, seg_ids, forget_tm=forget_tm, counts=counts)
    job_ids = [r[0] for r in db.execute("SELECT id FROM jobs WHERE document_id=?", (document_id,))]
    _in(db, "DELETE FROM job_results WHERE job_id IN (%s)", job_ids)
    _in(db, "DELETE FROM jobs WHERE id IN (%s)", job_ids, counts, "runs")
    _add(counts, "versions", _delete(db, "DELETE FROM document_versions WHERE document_id=?", (document_id,)))
    _add(counts, "fit changes", _delete(db, "DELETE FROM fit_changes WHERE document_id=?", (document_id,)))
    _add(counts, "fit runs", _delete(db, "DELETE FROM fit_runs WHERE document_id=?", (document_id,)))
    _add(
        counts,
        "events",
        _delete(db, "DELETE FROM events WHERE entity='document' AND entity_id=?", (document_id,)),
    )
    _add(counts, "documents", _delete(db, "DELETE FROM documents WHERE id=?", (document_id,)))


def purge_concepts(db, concept_ids, counts):
    ids = sorted(set(concept_ids))
    _in(db, "DELETE FROM term_forms WHERE concept_id IN (%s)", ids)
    _in(db, "DELETE FROM term_changes WHERE concept_id IN (%s)", ids)
    _in(db, "DELETE FROM events WHERE entity='concept' AND entity_id IN (%s)", ids, counts, "events")
    _in(db, "DELETE FROM concepts WHERE id IN (%s)", ids, counts, "terms")


def purge_glossary(db, glossary_id, counts):
    concept_ids = [r[0] for r in db.execute("SELECT id FROM concepts WHERE glossary_id=?", (glossary_id,))]
    purge_concepts(db, concept_ids, counts)
    _delete(db, "DELETE FROM project_glossaries WHERE glossary_id=?", (glossary_id,))
    _add(
        counts,
        "events",
        _delete(db, "DELETE FROM events WHERE entity='glossary' AND entity_id=?", (glossary_id,)),
    )
    _add(counts, "glossaries", _delete(db, "DELETE FROM glossaries WHERE id=?", (glossary_id,)))


def owned_glossaries(db, project_id):
    """Glossaries only this project uses: linked to it, to no other project, and not one of the
    shared libraries."""
    linked = db.all(
        "glossaries",
        "SELECT g.* FROM glossaries g JOIN project_glossaries pg ON pg.glossary_id=g.id"
        " WHERE pg.project_id=? ORDER BY g.id",
        (project_id,),
    )
    owned = []
    for g in linked:
        if g["name"].startswith(SHARED_GLOSSARY_PREFIXES):
            continue
        others = db.scalar(
            "SELECT count(*) FROM project_glossaries WHERE glossary_id=? AND project_id!=?",
            (g["id"], project_id),
        )
        if not others:
            owned.append(g)
    return owned


def purge_project(db, project_id, *, delete_glossaries, counts):
    """Delete a project and everything that belongs to it."""
    for (doc_id,) in db.execute(
        "SELECT id FROM documents WHERE project_id=? ORDER BY id", (project_id,)
    ).fetchall():
        purge_document(db, doc_id, forget_tm=True, counts=counts)
    job_ids = [r[0] for r in db.execute("SELECT id FROM jobs WHERE project_id=?", (project_id,))]
    _in(db, "DELETE FROM job_results WHERE job_id IN (%s)", job_ids)
    _in(db, "DELETE FROM jobs WHERE id IN (%s)", job_ids, counts, "runs")
    _add(counts, "tm_units", _delete(db, "DELETE FROM tm_units WHERE project_id=?", (project_id,)))
    _add(counts, "proposals", _delete(db, "DELETE FROM proposals WHERE project_id=?", (project_id,)))
    _add(counts, "candidates", _delete(db, "DELETE FROM term_candidates WHERE project_id=?", (project_id,)))
    _add(counts, "rules", _delete(db, "DELETE FROM pattern_rules WHERE project_id=?", (project_id,)))
    _add(counts, "profiles", _delete(db, "DELETE FROM character_profiles WHERE project_id=?", (project_id,)))
    snap_ids = [
        r[0] for r in db.execute("SELECT id FROM glossary_snapshots WHERE project_id=?", (project_id,))
    ]
    _in(db, "DELETE FROM snapshot_entries WHERE snapshot_id IN (%s)", snap_ids)
    _in(db, "DELETE FROM glossary_snapshots WHERE id IN (%s)", snap_ids)
    if delete_glossaries:
        for g in owned_glossaries(db, project_id):
            purge_glossary(db, g["id"], counts)
    _delete(db, "DELETE FROM project_glossaries WHERE project_id=?", (project_id,))
    _add(counts, "events", _delete(db, "DELETE FROM events WHERE project_id=?", (project_id,)))
    _delete(db, "DELETE FROM projects WHERE id=?", (project_id,))
