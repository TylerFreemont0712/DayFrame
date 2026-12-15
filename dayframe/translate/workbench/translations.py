"""Current translations with optimistic locking and a revision history that is never rewritten.

* creating a translation needs ``base_revision`` 0 (or None);
* changing one needs ``base_revision`` equal to the current revision, else ConflictError;
* every change writes a ``translation_revisions`` row and an event;
* a change that alters nothing is a no-op (no new revision);
* approving feeds the TM; leaving ``approved`` retires the line's TM unit;
* a human change to a machine or AI suggestion is kept as an ``edit_events`` row, which the
  learning loop mines.

``write_translation`` is the one code path for all of this. It runs inside the caller's write
transaction, so imports, the pipeline and accepting proposals share these rules.
"""

from __future__ import annotations

import re

from ..errors import ConflictError, NotFoundError, ValidationError
from ..values import TRANSLATION_STATUSES
from .common import marks, resolve_project, segment_project, token_diff
from .db import utcnow
from .tmstore import learn_from_segment, unlearn_segment

ORIGIN_MAX = 40
# Flags an approval resolves.
CLEARED_ON_APPROVAL = (
    "source_changed",
    "stale",
    "needs_review",
    "needs_translation",
    "blocked",
    "mixed_language",
    "partial",
)


def _validate(status, origin, confidence):
    if status not in TRANSLATION_STATUSES:
        raise ValidationError(
            "invalid status %r; expected one of %s" % (status, ", ".join(TRANSLATION_STATUSES))
        )
    if not origin or len(origin) > ORIGIN_MAX:
        raise ValidationError("origin must be 1–%d characters" % ORIGIN_MAX)
    if confidence is not None and not 0 <= confidence <= 100:
        raise ValidationError("confidence must be between 0 and 100")


def translation_of(db, segment_id):
    return db.one("translations", "SELECT * FROM translations WHERE segment_id=?", (segment_id,))


def write_translation(
    db,
    *,
    actor,
    seg,
    project,
    target,
    base_revision,
    origin,
    status,
    confidence=None,
    breakdown=None,
    reason=None,
    keep_tm=False,
):
    """Create or change a line's translation inside the caller's transaction; returns the row.

    ``keep_tm`` leaves the line's TM unit active when the status leaves ``approved`` (a
    re-import that changed the source keeps the old pair as a fuzzy reference)."""
    _validate(status, origin, confidence)
    t = translation_of(db, seg["id"])
    before = None
    now = utcnow()
    if t is None:
        if base_revision not in (None, 0):
            raise ConflictError(
                "line %d has no translation yet (revision %s given)" % (seg["id"], base_revision),
                current_revision=0,
            )
        ident = db.insert(
            "translations",
            {
                "segment_id": seg["id"],
                "target": target,
                "origin": origin,
                "status": status,
                "confidence": confidence,
                "revision": 1,
                "updated_by": actor,
                "updated_at": now,
                "source_hash": seg["source_hash"],
                "breakdown": breakdown,
            },
        )
        revision = 1
        kind = "translation.created"
    else:
        if base_revision != t["revision"]:
            raise ConflictError(
                "line %d changed (revision %d, the editor had %s)"
                % (seg["id"], t["revision"], base_revision),
                current_revision=t["revision"],
            )
        same = (t["target"], t["origin"], t["status"], t["confidence"], t["source_hash"]) == (
            target,
            origin,
            status,
            confidence,
            seg["source_hash"],
        )
        if same:
            if breakdown is not None and breakdown != t["breakdown"]:
                db.update("translations", t["id"], {"breakdown": breakdown})
                t["breakdown"] = breakdown
            return t
        before = (t["target"], t["origin"], t["status"])
        ident, revision = t["id"], t["revision"] + 1
        values = {
            "target": target,
            "origin": origin,
            "status": status,
            "confidence": confidence,
            "updated_by": actor,
            "updated_at": now,
            "source_hash": seg["source_hash"],
            "revision": revision,
        }
        if breakdown is not None:
            values["breakdown"] = breakdown
        db.update("translations", ident, values)
        kind = "translation.updated"
    db.insert(
        "translation_revisions",
        {
            "translation_id": ident,
            "revision": revision,
            "target": target,
            "origin": origin,
            "status": status,
            "actor": actor,
            "reason": reason,
            "created_at": now,
        },
    )
    db.emit(
        actor,
        kind,
        "segment",
        entity_id=seg["id"],
        project_id=project["id"],
        payload={
            "translation_id": ident,
            "revision": revision,
            "origin": origin,
            "status": status,
            "document_id": seg["document_id"],
        },
    )
    if (
        before is not None
        and before[0] != target
        and actor.startswith("human:")
        and origin == "human"
        and before[1] != "human"
    ):
        db.insert(
            "edit_events",
            {
                "translation_id": ident,
                "segment_id": seg["id"],
                "before": before[0],
                "after": target,
                "before_origin": before[1],
                "diff": token_diff(before[0], target),
                "actor": actor,
                "at": now,
            },
        )
    if status == "approved" and (before is None or before[2] != "approved" or before[0] != target):
        learn_from_segment(db, seg=seg, project=project, target=target, origin=origin, actor=actor)
        db.execute(
            "DELETE FROM segment_flags WHERE segment_id=? AND flag IN (%s)" % marks(CLEARED_ON_APPROVAL),
            (seg["id"], *CLEARED_ON_APPROVAL),
        )
    elif before is not None and before[2] == "approved" and status != "approved" and not keep_tm:
        unlearn_segment(db, seg=seg, project_id=project["id"], actor=actor)
    return translation_of(db, seg["id"])


class TranslationsMixin:
    def translation(self, segment_id):
        with self.db.read():
            return translation_of(self.db, segment_id)

    def set_target(
        self,
        segment_id,
        target,
        *,
        base_revision,
        origin="human",
        status="draft",
        confidence=None,
        reason=None,
        breakdown=None,
    ):
        with self.db.write() as db:
            seg, project = segment_project(db, segment_id)
            return write_translation(
                db,
                actor=self.actor,
                seg=seg,
                project=project,
                target=target,
                base_revision=base_revision,
                origin=origin,
                status=status,
                confidence=confidence,
                breakdown=breakdown,
                reason=reason,
            )

    def set_status(self, segment_id, status, *, base_revision, reason=None):
        with self.db.write():
            current = self.translation(segment_id)
            if current is None:
                raise NotFoundError("line %d has no translation" % segment_id)
            return self.set_target(
                segment_id,
                current["target"],
                base_revision=base_revision,
                origin=current["origin"],
                status=status,
                confidence=current["confidence"],
                reason=reason,
            )

    def approve(self, segment_id, *, base_revision, target=None):
        """Approve the current (or an edited) target. An edit makes the origin ``human``."""
        with self.db.write():
            current = self.translation(segment_id)
            if current is None and target is None:
                raise NotFoundError("line %d has no translation to approve" % segment_id)
            if target is None:
                return self.set_target(
                    segment_id,
                    current["target"],
                    base_revision=base_revision,
                    origin=current["origin"],
                    status="approved",
                    confidence=current["confidence"],
                    reason="approved",
                    breakdown=current["breakdown"],
                )
            origin = "human" if current is None or target != current["target"] else current["origin"]
            return self.set_target(
                segment_id,
                target,
                base_revision=base_revision,
                origin=origin,
                status="approved",
                reason="approved",
            )

    def history(self, segment_id):
        with self.db.read() as db:
            t = translation_of(db, segment_id)
            if t is None:
                return []
            return db.all(
                "translation_revisions",
                "SELECT * FROM translation_revisions WHERE translation_id=? ORDER BY revision",
                (t["id"],),
            )

    def restore_revision(self, segment_id, revision, *, base_revision):
        """Make an old revision current again, as a new revision (history is never rewritten)."""
        old = next((r for r in self.history(segment_id) if r["revision"] == revision), None)
        if old is None:
            raise NotFoundError("line %d has no revision %d" % (segment_id, revision))
        return self.set_target(
            segment_id,
            old["target"],
            base_revision=base_revision,
            origin=old["origin"],
            status="draft",
            reason="restored from revision %d" % revision,
        )

    # ------------------------------------------------------------------ replace across a project
    def _replace_pattern(self, find, regex, case_sensitive):
        if not find:
            raise ValidationError("Find must not be empty.")
        try:
            return re.compile(find if regex else re.escape(find), 0 if case_sensitive else re.IGNORECASE)
        except re.error as exc:
            raise ValidationError("invalid regular expression: %s" % exc) from None

    def replace_preview(self, project, find, replace, *, regex=False, case_sensitive=True, limit=2000):
        """Every target a project-wide replace would change, with the revision to pass to
        ``bulk_replace``. Nothing is written."""
        pattern = self._replace_pattern(find, regex, case_sensitive)
        limit = max(1, min(limit, 10_000))
        out = []
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            rows = db.execute(
                "SELECT s.id, s.string_key, s.source_raw, t.target, t.revision, t.status FROM segments s"
                " JOIN translations t ON t.segment_id=s.id JOIN documents d ON d.id=s.document_id"
                " WHERE d.project_id=? AND s.archived=0 AND d.archived=0 ORDER BY s.document_id, s.ordinal, s.id",
                (pid,),
            ).fetchall()
        for sid, key, source, target, revision, status in rows:
            if not pattern.search(target):
                continue
            try:
                new = pattern.sub(replace, target)
            except (re.error, IndexError) as exc:
                raise ValidationError("invalid replacement: %s" % exc) from None
            if new == target:
                continue
            out.append(
                {
                    "segment_id": sid,
                    "key": key,
                    "source": source,
                    "before": target,
                    "after": new,
                    "revision": revision,
                    "status": status,
                    "count": len(pattern.findall(target)),
                }
            )
            if len(out) >= limit:
                break
        return out

    def bulk_replace(
        self, project, find, replace, *, segment_ids, expected_revisions, regex=False, case_sensitive=True
    ):
        """Replace across a project after the preview: only the listed lines change, and only
        while they are still at the revision the preview showed."""
        pattern = self._replace_pattern(find, regex, case_sensitive)
        changed = []
        with self.db.write() as db:
            proj = resolve_project(db, project)
            for sid in sorted(set(segment_ids)):
                seg, seg_project = segment_project(db, sid)
                if seg_project["id"] != proj["id"]:
                    raise ValidationError("line %d is not in project %r" % (sid, proj["name"]))
                t = translation_of(db, sid)
                if t is None:
                    continue
                new = pattern.sub(replace, t["target"])
                if new == t["target"]:
                    continue
                changed.append(
                    write_translation(
                        db,
                        actor=self.actor,
                        seg=seg,
                        project=proj,
                        target=new,
                        base_revision=expected_revisions.get(sid),
                        origin="human",
                        status="draft",
                        reason="replace %r → %r" % (find, replace),
                    )
                )
        return changed
