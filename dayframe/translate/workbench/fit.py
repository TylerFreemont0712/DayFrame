"""Fit runs and the changes they make (D-139).

A fit run measures a PowerPoint, Word or Excel document with its translations written in and
changes what does not fit. Its layout changes (spacing and margins, boxes, font sizes) are
stored here as pending; its shorter wordings are translation proposals on their lines, linked
from a change. Nothing reaches the export until the owner accepts it: an accepted layout change
is written into every export from then on, in the order the changes were made, and accepting a
wording accepts its proposal, which approves the line as the owner. A new run supersedes the
changes still waiting from an earlier one. AI authors can make runs but cannot accept or undo.
"""

from __future__ import annotations

from ..errors import ValidationError
from ..fit import layout as L
from ..fit.model import Limits
from ..formats.registry import render_document
from .common import resolve_project
from .db import utcnow
from .translations import translation_of

FIT_FORMATS = ("pptx", "docx", "xlsx")
STATUSES = ("pending", "accepted", "undone", "superseded")


def _restore_drafts(db, proposal_id):
    """A shortened wording replaced the AI's waiting draft of the line (a newer proposal from
    the same author supersedes the older one); when the shortened one is dropped, the draft
    waits again."""
    db.execute(
        "UPDATE proposals SET status='pending', reason=NULL, reviewer=NULL, reviewed_at=NULL"
        " WHERE status='superseded' AND reason=?",
        ("superseded by proposal %d" % proposal_id,),
    )


def _limits_key(project_id):
    return "fit.limits.%d" % int(project_id)


class FitMixin:
    def fit_format(self, document_id):
        """The document's format when it can be fitted, else None."""
        with self.db.read() as db:
            doc = db.get("documents", document_id, "document")
        fmt = str((doc.get("profile") or {}).get("format") or "")
        return fmt if fmt in FIT_FORMATS else None

    def fit_limits(self, project):
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            return Limits.from_dict(db.setting(_limits_key(pid)))

    def set_fit_limits(self, project, values):
        limits = Limits.from_dict({**self.fit_limits(project).to_dict(), **dict(values)})
        if not 0.5 <= limits.font_floor <= 1 or not 0 <= limits.margin_floor <= 1:
            raise ValidationError("the floors are shares between 0.5 (or 0) and 1")
        if not 0.5 <= limits.spacing_floor <= 1 or limits.min_size < 4:
            raise ValidationError("line spacing goes down to at most half, and fonts to at least 4 pt")
        with self.db.write() as db:
            pid = resolve_project(db, project)["id"]
            db.set_setting(_limits_key(pid), limits.to_dict())
        return limits

    # ------------------------------------------------------------------ reading

    def fit_changes(self, document_id, statuses=("pending",)):
        statuses = tuple(statuses)
        with self.db.read() as db:
            return db.all(
                "fit_changes",
                "SELECT * FROM fit_changes WHERE document_id=? AND status IN (%s) ORDER BY id"
                % ",".join("?" * len(statuses)),
                (document_id, *statuses),
            )

    def count_fit_pending(self, project=None):
        """Changes waiting for review, in one project or all of them."""
        with self.db.read() as db:
            sql, params = "SELECT count(id) FROM fit_changes WHERE status='pending'", []
            if project is not None:
                sql += " AND project_id=?"
                params.append(resolve_project(db, project)["id"])
            return db.execute(sql, params).fetchone()[0]

    def fit_drafts(self, document_id):
        """{line id: target} of the newest translation proposal waiting on each of the
        document's lines, so a fit can measure drafts the owner has not reviewed yet."""
        with self.db.read() as db:
            rows = db.execute(
                "SELECT p.entity_id, p.payload FROM proposals p JOIN segments s ON s.id=p.entity_id"
                " WHERE p.kind='translation' AND p.entity='segment' AND p.status='pending' AND s.document_id=?"
                " ORDER BY p.id",
                (document_id,),
            ).fetchall()
        from .db import loads

        found = {}
        for segment_id, payload in rows:
            target = (loads(payload) or {}).get("target")
            if target:
                found[segment_id] = target
        return found

    def fit_segments(self, document_id):
        """The document's lines with where they sit in the file and their translation."""
        with self.db.read() as db:
            rows = db.execute(
                "SELECT s.id, s.string_key, s.locator, s.source_raw, t.target, t.status, t.revision FROM segments s"
                " LEFT JOIN translations t ON t.segment_id=s.id WHERE s.document_id=? AND s.archived=0"
                " ORDER BY s.ordinal, s.id",
                (document_id,),
            ).fetchall()
        from .db import loads

        return [
            {"id": r[0], "key": r[1], "locator": loads(r[2]) or {}, "source": r[3], "target": r[4],
             "status": r[5], "revision": r[6] or 0}
            for r in rows
        ]  # fmt: skip

    def fit_layout(self, document_id, statuses=("accepted",)):
        """The layout changes to write into the document, oldest first."""
        return [
            L.Change.from_dict(row["change"])
            for row in self.fit_changes(document_id, statuses)
            if row["kind"] in L.LAYOUT_KINDS
        ]

    def fit_bytes(self, document_id, *, statuses=("accepted",), texts=None):
        """The document with its translations (``texts`` win over them, by line id) and the
        layout changes of ``statuses`` written in: (bytes, format, profile)."""
        content, profile, _doc, targets = self.export_targets(document_id, overrides=texts or {})
        fmt = str(profile.get("format") or "")
        out = render_document(content, profile, targets)
        if fmt in FIT_FORMATS:
            out = L.apply(fmt, out, self.fit_layout(document_id, statuses), profile)
        return out, fmt, profile

    def fit_run(self, document_id):
        """The document's latest run, or None."""
        with self.db.read() as db:
            return db.one(
                "fit_runs",
                "SELECT * FROM fit_runs WHERE document_id=? ORDER BY id DESC LIMIT 1",
                (document_id,),
            )

    # ------------------------------------------------------------------ a run

    def start_fit_run(self, document_id, limits=None):
        """Open a run; changes still waiting from an earlier run are superseded, with their
        wording proposals."""
        if self.fit_format(document_id) is None:
            raise ValidationError("only PowerPoint, Word and Excel documents can be fitted")
        with self.db.write() as db:
            doc = db.get("documents", document_id, "document")
            limits = limits or Limits.from_dict(db.setting(_limits_key(doc["project_id"])))
            now = utcnow()
            waiting = db.all(
                "fit_changes",
                "SELECT * FROM fit_changes WHERE document_id=? AND status='pending'",
                (document_id,),
            )
            for row in waiting:
                db.update("fit_changes", row["id"], {"status": "superseded"})
                if row["proposal_id"]:
                    db.execute(
                        "UPDATE proposals SET status='superseded' WHERE id=? AND status='pending'",
                        (row["proposal_id"],),
                    )
                    _restore_drafts(db, row["proposal_id"])
            run_id = db.insert(
                "fit_runs",
                {
                    "project_id": doc["project_id"], "document_id": document_id, "actor": self.actor,
                    "status": "running", "limits": limits.to_dict(), "summary": {}, "created_at": now,
                },
            )  # fmt: skip
            db.emit(
                self.actor, "fit.started", "document", entity_id=document_id, project_id=doc["project_id"],
                payload={"run": run_id, "superseded": len(waiting)},
            )  # fmt: skip
            return db.get("fit_runs", run_id)

    def add_fit_changes(self, run_id, changes, places=None):
        """Store a run's changes as pending. A wording change is proposed on its line first; one
        the line's checks refuse, or whose line changed meanwhile, is left out and returned in
        ``refused`` with the reason."""
        places = places or {}
        with self.db.read() as db:
            run = db.get("fit_runs", run_id, "fit run")
        added, refused = [], []
        for change in changes:
            proposal_id = None
            if change.kind == "wording":
                try:
                    with self.db.read() as db:
                        current = translation_of(db, change.segment_id)
                    proposal = self.submit_translation(
                        change.segment_id, change.values["target"],
                        base_revision=current["revision"] if current else 0, notes=change.note or None, refresh=False,
                    )  # fmt: skip
                    proposal_id = proposal["id"]
                except (ValidationError, ValueError) as exc:
                    refused.append((change, str(exc)))
                    continue
            with self.db.write() as db:
                ident = db.insert(
                    "fit_changes",
                    {
                        "run_id": run_id, "project_id": run["project_id"], "document_id": run["document_id"],
                        "container": change.container, "kind": change.kind,
                        "place": places.get(change.container) or {}, "change": change.to_dict(),
                        "segment_id": change.segment_id, "proposal_id": proposal_id, "status": "pending",
                        "actor": self.actor, "created_at": utcnow(),
                    },
                )  # fmt: skip
                added.append(db.get("fit_changes", ident))
        return {"added": added, "refused": refused}

    def finish_fit_run(self, run_id, status, summary):
        if status not in ("done", "stopped", "failed"):
            raise ValidationError("a run ends done, stopped or failed")
        with self.db.write() as db:
            run = db.get("fit_runs", run_id, "fit run")
            db.update("fit_runs", run_id, {"status": status, "summary": summary, "finished_at": utcnow()})
            db.emit(
                self.actor, "fit.finished", "document", entity_id=run["document_id"], project_id=run["project_id"],
                payload={"run": run_id, "status": status, "left": len(summary.get("left") or ())},
            )  # fmt: skip
            return db.get("fit_runs", run_id)

    # ------------------------------------------------------------------ review

    def accept_fit(self, change_ids):
        """Accept changes. A wording change accepts its proposal (unless the owner already
        dealt with it in Proposals: accepted counts, rejected leaves the change undone)."""
        self._review_allowed()
        done = []
        for change_id in change_ids:
            with self.db.read() as db:
                row = db.get("fit_changes", change_id, "fit change")
            if row["status"] != "pending":
                continue
            status = "accepted"
            if row["proposal_id"]:
                with self.db.read() as db:
                    proposal = db.get("proposals", row["proposal_id"], "proposal")
                if proposal["status"] == "pending":
                    self.accept(row["proposal_id"])
                elif proposal["status"] != "accepted":
                    status = "undone"
            self._review_fit(row, status)
            done.append(change_id)
        return done

    def undo_fit(self, change_ids):
        """Undo changes: a pending one is dropped (its wording proposal rejected), an accepted
        layout change leaves the export. An accepted wording is the line's translation now; its
        earlier text is in the line's history."""
        self._review_allowed()
        done = []
        for change_id in change_ids:
            with self.db.read() as db:
                row = db.get("fit_changes", change_id, "fit change")
            if row["status"] not in ("pending", "accepted"):
                continue
            if row["kind"] == "wording" and row["status"] == "accepted":
                raise ValidationError(
                    "an accepted wording is the line's translation; restore it from its history"
                )
            if row["proposal_id"]:
                with self.db.read() as db:
                    proposal = db.get("proposals", row["proposal_id"], "proposal")
                if proposal["status"] == "pending":
                    self.reject(row["proposal_id"], reason="Undone in the fit review")
                    with self.db.write() as db:
                        _restore_drafts(db, row["proposal_id"])
            self._review_fit(row, "undone")
            done.append(change_id)
        return done

    def _review_fit(self, row, status):
        with self.db.write() as db:
            db.update(
                "fit_changes", row["id"], {"status": status, "reviewer": self.actor, "reviewed_at": utcnow()}
            )
            db.emit(
                self.actor, "fit." + status, "document", entity_id=row["document_id"], project_id=row["project_id"],
                payload={"change": row["id"], "kind": row["kind"], "container": row["container"]},
            )  # fmt: skip
