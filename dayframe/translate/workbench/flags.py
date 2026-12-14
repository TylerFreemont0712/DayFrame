"""Flags (what needs work) and the line listings for the editor grid and the work queue.

Derived flags, set by ``system:flagger``, are recomputed by ``refresh_flags``. Flags set by
anyone else (``source_changed`` from the importer, ``stale`` from term changes, flags the owner
sets by hand) stay until cleared or resolved by an approval. Listings are sorted the same way
every time: flag priority, then document order, then id.
"""

from __future__ import annotations

from ..context.cues import ambiguity_cues
from ..errors import ValidationError
from ..pipeline.chain import ChainEnv, ChainSegment, evaluate, has_source_text
from ..pipeline.confidence import BANDS
from ..values import FLAG_KINDS
from .common import chunks, escape_like, marks, project_config, resolve_project
from .db import utcnow

FLAGGER = "system:flagger"
DERIVED = ("needs_translation", "mixed_language", "needs_review", "blocked", "needs_context", "query_open")
FLAG_PRIORITY = {
    "blocked": 0, "source_changed": 1, "stale": 2, "needs_translation": 3, "mixed_language": 4,
    "partial": 5, "needs_context": 6, "query_open": 7, "needs_review": 8,
}  # fmt: skip
FLAG_NAMES = {
    "blocked": "Blocked",
    "source_changed": "Source changed",
    "stale": "Stale",
    "needs_translation": "Needs translation",
    "mixed_language": "Mixed language",
    "partial": "Partly translated",
    "needs_context": "Needs context",
    "query_open": "Open question",
    "needs_review": "Needs review",
}


def chain_segment(seg):
    return ChainSegment(
        seg["id"],
        seg["string_key"],
        seg["source_raw"],
        seg["source_lang"],
        seg["source_match"],
        seg["context_class"],
        seg["speaker"],
        seg["max_length"],
        seg["length_unit"],
    )


def compute_flags(seg, t, env, *, open_queries, pending_proposals):
    """Derived flags for one line: flag -> (reason, detail)."""
    flags = {}
    cseg = chain_segment(seg)
    translatable = has_source_text(seg["source_raw"], seg["source_lang"], env.profiles)
    has_target = t is not None and bool(t["target"].strip())
    if translatable and not has_target:
        flags["needs_translation"] = ("no target yet", {})
    if t is not None and has_target:
        _conf, issues = evaluate(cseg, t["target"], t["origin"], env, approved=t["status"] == "approved")
        blockers = [i for i in issues if i.severity == "blocker"]
        if blockers or t["status"] == "blocked":
            flags["blocked"] = (
                blockers[0].message if blockers else "status blocked",
                {"issues": [i.to_dict() for i in blockers]},
            )
        leftover = [i for i in issues if i.check == "leftover_source"]
        if leftover:
            flags["mixed_language"] = (leftover[0].message, {})
        if t["status"] in ("draft", "needs_review"):
            flags["needs_review"] = ("%s (%s)" % (t["status"], t["origin"]), {"origin": t["origin"]})
    if pending_proposals and "needs_review" not in flags:
        flags["needs_review"] = (
            "%d pending proposal%s" % (pending_proposals, "" if pending_proposals == 1 else "s"),
            {},
        )
    if open_queries:
        flags["query_open"] = ("%d open question%s" % (open_queries, "" if open_queries == 1 else "s"), {})
    resolved = bool((seg["context_json"] or {}).get("resolved"))
    if (
        env.config.context.flag_ambiguity
        and not resolved
        and translatable
        and (t is None or t["status"] != "approved")
    ):
        strong = [
            c
            for c in ambiguity_cues(
                seg["source_raw"],
                seg["source_lang"],
                context_class=seg["context_class"],
                speaker=seg["speaker"],
            )
            if c.strong
        ]
        if strong:
            flags["needs_context"] = (strong[0].suggestion, {"cues": [c.to_dict() for c in strong]})
    return flags


def _counts(db, sql, ids):
    out = {}
    for chunk in chunks(ids, 900):
        for sid, n in db.execute(sql % marks(chunk), chunk):
            if sid is not None:
                out[int(sid)] = int(n)
    return out


class FlagsMixin:
    def flag_environment(self, project_id):
        """The QA environment: settings and the glossary (no TM needed)."""
        with self.db.read() as db:
            config = project_config(resolve_project(db, project_id))
        return ChainEnv.build(config, self.matcher(project_id), {})

    def refresh_flags(self, project, *, document_id=None, segment_ids=None):
        with self.db.read() as db:
            project_id = resolve_project(db, project)["id"]
        env = self.flag_environment(project_id)
        totals = dict.fromkeys(DERIVED, 0)
        with self.db.write() as db:
            sql = (
                "SELECT s.*, t.id AS t_id, t.target AS t_target, t.origin AS t_origin, t.status AS t_status"
                " FROM segments s JOIN documents d ON d.id=s.document_id"
                " LEFT JOIN translations t ON t.segment_id=s.id WHERE d.project_id=? AND s.archived=0"
            )
            params = [project_id]
            if document_id is not None:
                sql += " AND s.document_id=?"
                params.append(document_id)
            rows = db.all("segments", sql + " ORDER BY s.id", params)
            if segment_ids is not None:
                wanted_ids = set(segment_ids)
                rows = [r for r in rows if r["id"] in wanted_ids]
            ids = [r["id"] for r in rows]
            queries = _counts(
                db,
                "SELECT segment_id, count(id) FROM queries WHERE status='open' AND segment_id IN (%s) GROUP BY segment_id",
                ids,
            )
            proposals = _counts(
                db,
                "SELECT entity_id, count(id) FROM proposals WHERE entity='segment' AND status='pending'"
                " AND kind='translation' AND entity_id IN (%s) GROUP BY entity_id",
                ids,
            )
            existing = {}
            for chunk in chunks(ids, 900):
                for f in db.all(
                    "segment_flags",
                    "SELECT * FROM segment_flags WHERE set_by=? AND segment_id IN (%s)" % marks(chunk),
                    (FLAGGER, *chunk),
                ):
                    existing.setdefault(f["segment_id"], {})[f["flag"]] = f
            changed = 0
            for r in rows:
                t = None
                if r["t_id"] is not None:
                    t = {"target": r["t_target"], "origin": r["t_origin"], "status": r["t_status"]}
                wanted = compute_flags(
                    r,
                    t,
                    env,
                    open_queries=queries.get(r["id"], 0),
                    pending_proposals=proposals.get(r["id"], 0),
                )
                have = existing.get(r["id"], {})
                for flag in DERIVED:
                    if flag in wanted:
                        totals[flag] += 1
                for flag, f in have.items():
                    if flag not in wanted:
                        db.execute("DELETE FROM segment_flags WHERE id=?", (f["id"],))
                        changed += 1
                    elif (f["reason"], f["detail"]) != wanted[flag]:
                        reason, detail = wanted[flag]
                        db.update("segment_flags", f["id"], {"reason": reason, "detail": detail})
                for flag, (reason, detail) in wanted.items():
                    if flag in have:
                        continue
                    manual = db.scalar(
                        "SELECT id FROM segment_flags WHERE segment_id=? AND flag=?", (r["id"], flag)
                    )
                    if manual is None:
                        db.insert(
                            "segment_flags",
                            {
                                "segment_id": r["id"],
                                "flag": flag,
                                "reason": reason,
                                "detail": detail,
                                "set_by": FLAGGER,
                                "at": utcnow(),
                            },
                        )
                        changed += 1
            if changed:
                db.emit(
                    self.actor,
                    "flags.refreshed",
                    "project",
                    entity_id=project_id,
                    project_id=project_id,
                    payload={"segments": len(rows), "changed": changed, "document_id": document_id},
                )
        return totals

    def set_flag(self, segment_id, flag, reason=None):
        if flag not in FLAG_KINDS:
            raise ValidationError("unknown flag %r" % flag)
        with self.db.write() as db:
            seg = db.get("segments", segment_id, "line")
            doc = db.get("documents", seg["document_id"])
            found = db.scalar(
                "SELECT id FROM segment_flags WHERE segment_id=? AND flag=?", (segment_id, flag)
            )
            if found is None:
                db.insert(
                    "segment_flags",
                    {
                        "segment_id": segment_id,
                        "flag": flag,
                        "reason": reason,
                        "detail": {},
                        "set_by": self.actor,
                        "at": utcnow(),
                    },
                )
            else:
                db.update("segment_flags", found, {"reason": reason, "set_by": self.actor})
            db.emit(
                self.actor, "flag.set", "segment", entity_id=segment_id, project_id=doc["project_id"],
                payload={"flag": flag, "reason": reason},
            )  # fmt: skip

    def clear_flag(self, segment_id, flag):
        with self.db.write() as db:
            seg = db.get("segments", segment_id, "line")
            doc = db.get("documents", seg["document_id"])
            removed = db.execute(
                "DELETE FROM segment_flags WHERE segment_id=? AND flag=?", (segment_id, flag)
            ).rowcount
            if removed:
                db.emit(
                    self.actor, "flag.cleared", "segment", entity_id=segment_id, project_id=doc["project_id"],
                    payload={"flag": flag},
                )  # fmt: skip
            return bool(removed)

    def flags_for(self, segment_id):
        with self.db.read() as db:
            rows = db.all("segment_flags", "SELECT * FROM segment_flags WHERE segment_id=?", (segment_id,))
        return sorted(rows, key=lambda f: (FLAG_PRIORITY.get(f["flag"], 99), f["flag"]))

    # ------------------------------------------------------------------ listings
    def _where(self, project_id, document_id, flags, statuses, context_class, search, segment_ids):
        where = ["d.project_id=?", "s.archived=0", "d.archived=0"]
        params = [project_id]
        if document_id is not None:
            where.append("s.document_id=?")
            params.append(document_id)
        if segment_ids is not None:
            ids = sorted(set(segment_ids)) or [-1]
            where.append("s.id IN (%s)" % marks(ids))
            params.extend(ids)
        if flags:
            wanted = sorted(set(flags))
            where.append("s.id IN (SELECT segment_id FROM segment_flags WHERE flag IN (%s))" % marks(wanted))
            params.extend(wanted)
        if statuses:
            wanted = sorted(set(statuses))
            named = [s for s in wanted if s != "untranslated"]
            options = []
            if named:
                options.append("t.status IN (%s)" % marks(named))
                params.extend(named)
            if "untranslated" in wanted:
                options.append("t.id IS NULL")
            where.append("(%s)" % " OR ".join(options))
        if context_class:
            where.append("s.context_class=?")
            params.append(context_class)
        if search:
            pattern = "%" + escape_like(search) + "%"
            where.append(
                "(s.source_raw LIKE ? ESCAPE '\\' OR t.target LIKE ? ESCAPE '\\' OR s.string_key LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern] * 3)
        return " AND ".join(where), params

    def rows(
        self,
        project,
        *,
        document_id=None,
        flags=None,
        statuses=None,
        context_class=None,
        search=None,
        segment_ids=None,
        order="document",
        offset=0,
        limit=200,
    ):
        """Lines with their translation and flags, for the editor grid."""
        limit = max(1, min(limit, 5000))
        with self.db.read() as db:
            project_id = resolve_project(db, project)["id"]
            where, params = self._where(
                project_id, document_id, flags, statuses, context_class, search, segment_ids
            )
            sql = (
                "SELECT s.id, s.document_id, d.name AS document, s.string_key AS key, s.ordinal, s.source_raw AS source,"
                " s.source_lang, t.target, t.status, t.origin, t.confidence, coalesce(t.revision, 0) AS revision,"
                " s.context_class, s.speaker, s.max_length, s.length_unit, s.locator"
                " FROM segments s JOIN documents d ON d.id=s.document_id"
                " LEFT JOIN translations t ON t.segment_id=s.id"
            )
            if order == "priority":
                case = "CASE flag %s ELSE 99 END" % " ".join(
                    "WHEN '%s' THEN %d" % (f, p) for f, p in FLAG_PRIORITY.items()
                )
                sub = "SELECT segment_id, min(%s) AS p FROM segment_flags" % case
                sub_params = []
                if flags:
                    wanted = sorted(set(flags))
                    sub += " WHERE flag IN (%s)" % marks(wanted)
                    sub_params = wanted
                sub += " GROUP BY segment_id"
                sql += " LEFT JOIN (%s) pf ON pf.segment_id=s.id WHERE %s" % (sub, where)
                sql += " ORDER BY coalesce(pf.p, 99), s.document_id, s.ordinal, s.id"
                params = sub_params + params
            else:
                sql += " WHERE %s ORDER BY s.document_id, s.ordinal, s.id" % where
            sql += " LIMIT ? OFFSET ?"
            result = db.all("segments", sql, (*params, limit, max(0, offset)))
            ids = [r["id"] for r in result]
            flag_map = {}
            for chunk in chunks(ids, 900):
                for sid, flag in db.execute(
                    "SELECT segment_id, flag FROM segment_flags WHERE segment_id IN (%s)" % marks(chunk),
                    chunk,
                ):
                    flag_map.setdefault(sid, []).append(flag)
        for r in result:
            r["flags"] = tuple(sorted(flag_map.get(r["id"], []), key=lambda f: (FLAG_PRIORITY.get(f, 99), f)))
        if ids and order != "priority":
            # LIMIT/OFFSET kept the SQL order; nothing more to do.
            pass
        return result

    def count_rows(
        self, project, *, document_id=None, flags=None, statuses=None, context_class=None, search=None
    ):
        with self.db.read() as db:
            project_id = resolve_project(db, project)["id"]
            where, params = self._where(project_id, document_id, flags, statuses, context_class, search, None)
            return int(
                db.scalar(
                    "SELECT count(*) FROM segments s JOIN documents d ON d.id=s.document_id"
                    " LEFT JOIN translations t ON t.segment_id=s.id WHERE " + where,
                    params,
                )
                or 0
            )

    def queue(self, project, *, flags=None, document_id=None, context_class=None, offset=0, limit=50):
        """Lines that need work, most urgent first."""
        wanted = list(flags) if flags else [f for f in FLAG_PRIORITY if f != "needs_review"]
        return self.rows(
            project,
            flags=wanted,
            document_id=document_id,
            context_class=context_class,
            order="priority",
            offset=offset,
            limit=limit,
        )

    def stats(self, project, *, document_id=None):
        """Progress and flag counts for the dashboard and jobs."""
        with self.db.read() as db:
            project_id = resolve_project(db, project)["id"]
            base = (
                "SELECT s.id FROM segments s JOIN documents d ON d.id=s.document_id"
                " WHERE d.project_id=? AND s.archived=0 AND d.archived=0"
            )
            params = [project_id]
            if document_id is not None:
                base += " AND s.document_id=?"
                params.append(document_id)
            total = int(db.scalar("SELECT count(*) FROM (%s)" % base, params) or 0)
            by_status = dict(
                db.execute(
                    "SELECT status, count(id) FROM translations WHERE segment_id IN (%s) GROUP BY status"
                    % base,
                    params,
                ).fetchall()
            )
            by_origin = dict(
                db.execute(
                    "SELECT origin, count(id) FROM translations WHERE segment_id IN (%s) GROUP BY origin"
                    % base,
                    params,
                ).fetchall()
            )
            by_flag = dict(
                db.execute(
                    "SELECT flag, count(id) FROM segment_flags WHERE segment_id IN (%s) GROUP BY flag" % base,
                    params,
                ).fetchall()
            )
            band = "CASE %s ELSE '%s' END" % (
                " ".join("WHEN confidence >= %d THEN '%s'" % (floor, name) for floor, name in BANDS[:-1]),
                BANDS[-1][1],
            )
            by_band = dict(
                db.execute(
                    "SELECT %s, count(id) FROM translations WHERE segment_id IN (%s) AND status != 'approved'"
                    " AND confidence IS NOT NULL GROUP BY 1" % (band, base),
                    params,
                ).fetchall()
            )
        translated = sum(int(v) for v in by_status.values())
        return {
            "total": total,
            "translated": translated,
            "untranslated": total - translated,
            "approved": int(by_status.get("approved", 0)),
            "by_status": {k: int(v) for k, v in sorted(by_status.items())},
            "by_origin": {k: int(v) for k, v in sorted(by_origin.items())},
            "flags": {k: int(by_flag.get(k, 0)) for k in FLAG_PRIORITY},
            "by_band": {name: int(by_band.get(name, 0)) for _floor, name in BANDS},
        }
