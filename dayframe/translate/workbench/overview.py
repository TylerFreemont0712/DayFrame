"""Every project and document at a glance, with progress and a work status.

One grouped query per table, however many documents there are. A document's work status is
derived from its lines: not_started (no target yet), in_progress (some), in_review (all have a
target, not all approved), complete (all approved), empty (nothing translatable) or archived.
"""

from __future__ import annotations

from .common import chunks, marks, resolve_project
from .documents import paired_with

# Flags that mean a line still needs someone's attention.
NEEDS_WORK_FLAGS = (
    "needs_translation",
    "needs_review",
    "blocked",
    "source_changed",
    "stale",
    "partial",
    "mixed_language",
)
STATUS_LABELS = {
    "not_started": "Not started",
    "in_progress": "In progress",
    "in_review": "In review",
    "complete": "Complete",
    "empty": "Empty",
    "archived": "Archived",
}
STATUS_ORDER = {"in_progress": 0, "not_started": 1, "in_review": 2, "complete": 3, "empty": 4, "archived": 5}


def work_status(lines, translated, approved, *, archived=False):
    if archived:
        return "archived"
    if lines <= 0:
        return "empty"
    if approved >= lines:
        return "complete"
    if translated <= 0:
        return "not_started"
    if translated >= lines:
        return "in_review"
    return "in_progress"


def percent(part, whole):
    return 100 * part // whole if whole else 0


class OverviewMixin:
    def document_rows(self, project=None, *, include_archived=False):
        """Every document (of one project, or all) with progress and work status."""
        with self.db.read() as db:
            sql = "SELECT d.*, p.name AS project FROM documents d JOIN projects p ON p.id=d.project_id"
            where, params = [], []
            if project is not None:
                where.append("d.project_id=?")
                params.append(resolve_project(db, project)["id"])
            if not include_archived:
                where.append("d.archived=0 AND p.archived=0")
            if where:
                sql += " WHERE " + " AND ".join(where)
            docs = db.all("documents", sql + " ORDER BY d.project_id, d.id", params)
            ids = [d["id"] for d in docs]
            counts, needs, updated = {}, {}, {}
            for chunk in chunks(ids):
                for doc_id, total, translated, ok in db.execute(
                    "SELECT s.document_id, count(s.id), count(t.id), sum(CASE WHEN t.status='approved' THEN 1 ELSE 0 END)"
                    " FROM segments s LEFT JOIN translations t ON t.segment_id=s.id"
                    " WHERE s.document_id IN (%s) AND s.archived=0 GROUP BY s.document_id" % marks(chunk),
                    chunk,
                ):
                    counts[int(doc_id)] = (int(total), int(translated), int(ok or 0))
                for doc_id, n in db.execute(
                    "SELECT s.document_id, count(DISTINCT f.segment_id) FROM segments s"
                    " JOIN segment_flags f ON f.segment_id=s.id WHERE s.document_id IN (%s) AND s.archived=0"
                    " AND f.flag IN (%s) GROUP BY s.document_id" % (marks(chunk), marks(NEEDS_WORK_FLAGS)),
                    (*chunk, *NEEDS_WORK_FLAGS),
                ):
                    needs[int(doc_id)] = int(n)
                for doc_id, at in db.execute(
                    "SELECT document_id, max(created_at) FROM document_versions WHERE document_id IN (%s)"
                    " GROUP BY document_id" % marks(chunk),
                    chunk,
                ):
                    if at is not None:
                        updated[int(doc_id)] = at
        rows = []
        for d in docs:
            total, translated, ok = counts.get(d["id"], (0, 0, 0))
            status = work_status(total, translated, ok, archived=bool(d["archived"]))
            rows.append(
                {
                    "id": d["id"], "project_id": d["project_id"], "project": d["project"], "name": d["name"],
                    "format": d["format"], "version": d["current_version"] or 0, "lines": total,
                    "translated": translated, "approved": ok, "needs_work": needs.get(d["id"], 0), "status": status,
                    "status_label": STATUS_LABELS[status], "archived": bool(d["archived"]),
                    "created_at": d["created_at"], "updated_at": max(updated.get(d["id"], ""), d["created_at"]),
                    "due_date": d["due_date"], "note": d["note"], "source_path": d["source_path"],
                    "paired_with": paired_with(d["profile"]), "percent_translated": percent(translated, total),
                    "percent_approved": percent(ok, total),
                }
            )  # fmt: skip
        return rows

    def project_rows(self, *, include_archived=False):
        """Every project with totals over its unarchived documents, pending proposals and the
        time of its latest activity."""
        docs = self.document_rows(include_archived=include_archived)
        with self.db.read() as db:
            sql = "SELECT * FROM projects"
            if not include_archived:
                sql += " WHERE archived=0"
            projects = db.all("projects", sql + " ORDER BY id")
            pending = dict(
                db.execute(
                    "SELECT project_id, count(id) FROM proposals WHERE status='pending' AND project_id IS NOT NULL"
                    " GROUP BY project_id"
                ).fetchall()
            )
            activity = dict(
                db.execute(
                    "SELECT project_id, max(at) FROM events WHERE project_id IS NOT NULL GROUP BY project_id"
                ).fetchall()
            )
        rows = []
        for p in projects:
            mine = [d for d in docs if d["project_id"] == p["id"] and not d["archived"]]
            lines = sum(d["lines"] for d in mine)
            translated = sum(d["translated"] for d in mine)
            ok = sum(d["approved"] for d in mine)
            status = work_status(lines, translated, ok, archived=bool(p["archived"]))
            rows.append(
                {
                    "id": p["id"], "name": p["name"], "slug": p["slug"], "direction": p["direction"],
                    "client": p["client"], "description": p["description"], "color": p["color"],
                    "due_date": p["due_date"], "archived": bool(p["archived"]), "documents": len(mine), "lines": lines,
                    "translated": translated, "approved": ok, "needs_work": sum(d["needs_work"] for d in mine),
                    "proposals": int(pending.get(p["id"], 0)), "status": status, "status_label": STATUS_LABELS[status],
                    "created_at": p["created_at"], "last_activity": activity.get(p["id"]),
                    "percent_approved": percent(ok, lines),
                }
            )  # fmt: skip
        return rows

    def recent_events(self, project=None, *, limit=100):
        with self.db.read() as db:
            if project is None:
                return db.all("events", "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
            pid = resolve_project(db, project)["id"]
            return db.all(
                "events", "SELECT * FROM events WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, limit)
            )
