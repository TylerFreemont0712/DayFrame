"""Fill runs: the deterministic chain over a project's lines, with dry-run checks and replay.

A run pins every input (glossary snapshot, TM watermark, rule set, project settings) and stores
each line's source with its result, so ``replay_run`` can show the output is reproducible.
Runs live in the ``jobs`` table (LocForge's name); DayFrame's own jobs are tickets.
"""

from __future__ import annotations

from collections import Counter

from ..config import ProjectConfig, canonical_json, sha256_text
from ..context.classify import context_key
from ..errors import ConflictError
from ..pipeline.chain import ChainEnv, ChainSegment, evaluate, hybrid_text, other_lang, translate
from ..pipeline.pattern import RuleSpec
from .common import project_config, resolve_project, segment_project
from .db import utcnow
from .flags import chain_segment
from .tmstore import current_watermark
from .translations import write_translation

MACHINE_ORIGINS = frozenset(
    {"passthrough", "tm_exact", "glossary_full", "pattern", "tm_exact_ctx", "tm_repaired", "tm_fuzzy"}
)


def segment_json(seg):
    return {
        "key": seg.key,
        "source_lang": seg.source_lang,
        "source_match": seg.source_match,
        "context_class": seg.context_class,
        "speaker": seg.speaker,
        "max_length": seg.max_length,
        "length_unit": seg.length_unit,
    }


def result_digest(results):
    # Segment ids are unique, so sorting never compares the (possibly None) targets.
    return sha256_text(canonical_json([list(r) for r in sorted(results)]))


def status_for(result, config):
    if result.confidence.blocked:
        return "blocked"
    floor = config.pipeline.auto_approve_min
    if floor is not None and result.confidence.score >= floor:
        return "approved"
    return "needs_review"


def check_breakdown(origin, confidence, issues):
    return {
        "origin": origin,
        "confidence": confidence.to_dict(),
        "qa": [i.to_dict() for i in issues],
        "detail": {},
    }


class PipelineMixin:
    def environment(
        self,
        project,
        *,
        snapshot_id=None,
        watermark=None,
        rules=None,
        config=None,
        langs=("ja", "en"),
        with_tm=True,
    ):
        with self.db.read() as db:
            proj = resolve_project(db, project)
        cfg = config or project_config(proj)
        matcher = self.matcher(proj["id"], snapshot_id)
        tm = {}
        if with_tm:
            for lang in langs:
                tm[lang] = self.tm_index(proj["id"], lang, watermark=watermark)
        specs = list(rules) if rules is not None else self.rule_specs(proj["id"])
        return ChainEnv.build(cfg, matcher, tm, specs)

    def run_fill(
        self,
        project,
        *,
        document_id=None,
        segment_ids=None,
        apply=True,
        overwrite="empty",
        refresh_flags=True,
        stop=None,
    ):
        """Fill every line that needs it with the deterministic chain. ``overwrite`` "machine"
        also redoes unapproved machine lines. ``stop`` is an optional callable checked between
        lines; a stopped run applies what it finished."""
        with self.db.read() as db:
            proj = resolve_project(db, project)
        project_id = proj["id"]
        config = project_config(proj)
        snapshot = self.snapshot(project_id)
        rules = self.rule_specs(project_id)
        with self.db.read() as db:
            watermark = current_watermark(db)
            sql = (
                "SELECT s.*, t.id AS t_id, t.target AS t_target, t.origin AS t_origin, t.status AS t_status,"
                " t.revision AS t_revision FROM segments s JOIN documents d ON d.id=s.document_id"
                " LEFT JOIN translations t ON t.segment_id=s.id WHERE d.project_id=? AND s.archived=0 AND d.archived=0"
            )
            params = [project_id]
            if document_id is not None:
                sql += " AND s.document_id=?"
                params.append(document_id)
            rows = db.all("segments", sql + " ORDER BY s.document_id, s.ordinal, s.id", params)
        wanted = set(segment_ids) if segment_ids is not None else None
        todo = []
        for r in rows:
            if wanted is not None and r["id"] not in wanted:
                continue
            if r["t_id"] is not None and (r["t_target"] or "").strip():
                if overwrite == "empty":
                    continue
                if r["t_origin"] not in MACHINE_ORIGINS or r["t_status"] == "approved":
                    continue
            todo.append((chain_segment(r), r["t_revision"] or 0, r["source_hash"]))
        env = self.environment(
            project_id, snapshot_id=snapshot["id"], watermark=watermark, rules=rules, config=config
        )
        inputs = {
            "config": config.to_dict(),
            "rules": [r.to_dict() for r in rules],
            "segment_ids": [c.id for c, _, _ in todo],
            "apply": apply,
            "overwrite": overwrite,
        }
        with self.db.write() as db:
            job_id = db.insert(
                "jobs",
                {
                    "project_id": project_id,
                    "kind": "translate",
                    "document_id": document_id,
                    "snapshot_id": snapshot["id"],
                    "tm_watermark": watermark,
                    "config_hash": config.config_hash(),
                    "inputs": inputs,
                    "status": "running",
                    "summary": {},
                    "created_by": self.actor,
                    "created_at": utcnow(),
                },
            )
            db.emit(
                self.actor, "job.started", "job", entity_id=job_id, project_id=project_id,
                payload={"segments": len(todo)},
            )  # fmt: skip
        results = []
        stopped = False
        for cseg, revision, source_hash in todo:
            if stop is not None and stop():
                stopped = True
                break
            results.append((translate(cseg, env), revision, source_hash))
        digest = result_digest(
            [(r.segment_id, h, r.origin, r.target, r.confidence.score) for r, _, h in results]
        )
        origins = Counter(r.origin for r, _, _ in results)
        bands = Counter(r.confidence.band for r, _, _ in results if r.target is not None)
        applied = conflicts = 0
        by_id = {c.id: c for c, _, _ in todo}
        with self.db.write() as db:
            for result, revision, source_hash in results:
                cseg = by_id[result.segment_id]
                applied_flag = False
                if apply and result.target is not None:
                    seg, project_row = segment_project(db, result.segment_id)
                    if seg["source_hash"] != source_hash:
                        conflicts += 1
                    else:
                        try:
                            with db.write():
                                write_translation(
                                    db, actor=self.actor, seg=seg, project=project_row, target=result.target,
                                    base_revision=revision, origin=result.origin,
                                    status=status_for(result, config), confidence=result.confidence.score,
                                    breakdown=result.breakdown(), reason="run %d" % job_id,
                                )  # fmt: skip
                            applied_flag = True
                            applied += 1
                        except ConflictError:
                            conflicts += 1
                db.insert(
                    "job_results",
                    {
                        "job_id": job_id,
                        "segment_id": result.segment_id,
                        "source": cseg.source,
                        "source_hash": source_hash,
                        "origin": result.origin,
                        "target": result.target,
                        "confidence": result.confidence.score,
                        "breakdown": {**result.breakdown(), "segment": segment_json(cseg)},
                        "applied": applied_flag,
                    },
                )
            summary = {
                "segments": len(results),
                "applied": applied,
                "conflicts": conflicts,
                "origins": dict(sorted(origins.items())),
                "bands": dict(sorted(bands.items())),
            }
            if stopped:
                summary["stopped"] = True
            db.update(
                "jobs",
                job_id,
                {
                    "status": "stopped" if stopped else "done",
                    "result_hash": digest,
                    "finished_at": utcnow(),
                    "summary": summary,
                },
            )
            db.emit(
                self.actor, "job.finished", "job", entity_id=job_id, project_id=project_id, payload=summary
            )
            info = db.get("jobs", job_id)
        if refresh_flags and results:
            self.refresh_flags(project_id, segment_ids=[r.segment_id for r, _, _ in results])
        return info

    def replay_run(self, job_id):
        """Re-run a fill from its pinned inputs and compare with the stored results."""
        with self.db.read() as db:
            job = db.get("jobs", job_id, "run")
            stored = db.all(
                "job_results", "SELECT * FROM job_results WHERE job_id=? ORDER BY segment_id", (job_id,)
            )
        inputs = dict(job["inputs"])
        config = ProjectConfig.from_dict(inputs["config"])
        rules = [RuleSpec.from_dict(r) for r in inputs.get("rules", [])]
        env = self.environment(
            job["project_id"],
            snapshot_id=job["snapshot_id"],
            watermark=job["tm_watermark"],
            rules=rules,
            config=config,
        )
        differences, replayed = [], []
        for r in stored:
            segj = dict((r["breakdown"] or {}).get("segment") or {})
            cseg = ChainSegment(
                r["segment_id"], segj.get("key", ""), r["source"], segj["source_lang"], segj["source_match"],
                segj.get("context_class"), segj.get("speaker"), segj.get("max_length"), segj.get("length_unit"),
            )  # fmt: skip
            result = translate(cseg, env)
            replayed.append(
                (r["segment_id"], r["source_hash"], result.origin, result.target, result.confidence.score)
            )
            if (result.origin, result.target, result.confidence.score) != (
                r["origin"],
                r["target"],
                r["confidence"],
            ):
                differences.append(
                    {
                        "segment_id": r["segment_id"],
                        "stored": {
                            "origin": r["origin"],
                            "target": r["target"],
                            "confidence": r["confidence"],
                        },
                        "replayed": {
                            "origin": result.origin,
                            "target": result.target,
                            "confidence": result.confidence.score,
                        },
                    }
                )
        digest = result_digest(replayed)
        return {
            "job_id": job_id,
            "identical": not differences and digest == job["result_hash"],
            "result_hash": job["result_hash"],
            "replay_hash": digest,
            "segments": len(stored),
            "differences": differences[:100],
        }

    def get_run(self, job_id):
        with self.db.read() as db:
            return db.get("jobs", job_id, "run")

    def runs(self, project, *, limit=50):
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            return db.all(
                "jobs", "SELECT * FROM jobs WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, limit)
            )

    def run_results(self, job_id, *, offset=0, limit=500):
        with self.db.read() as db:
            return db.all(
                "job_results",
                "SELECT * FROM job_results WHERE job_id=? ORDER BY segment_id LIMIT ? OFFSET ?",
                (job_id, limit, offset),
            )

    # ------------------------------------------------------------------ one line
    def _approved_targets(self, db, project_id, seg):
        rows = db.execute(
            "SELECT t.target FROM translations t JOIN segments s ON s.id=t.segment_id"
            " JOIN documents d ON d.id=s.document_id WHERE d.project_id=? AND s.source_hash=? AND s.id!=?"
            " AND t.status='approved' ORDER BY t.id",
            (project_id, seg["source_hash"], seg["id"]),
        ).fetchall()
        return tuple(sorted({r[0] for r in rows}))

    def check(self, segment_id, target, *, origin="human", approved=False):
        """Dry run: the QA issues and confidence a target would get."""
        with self.db.read() as db:
            seg, project = segment_project(db, segment_id)
            others = self._approved_targets(db, project["id"], seg)
        env = self.environment(project["id"], with_tm=False)
        conf, issues = evaluate(
            chain_segment(seg), target, origin, env, approved=approved, consistency_targets=others
        )
        return {
            "segment_id": segment_id,
            "target": target,
            "origin": origin,
            "confidence": conf,
            "issues": tuple(issues),
            "blocked": conf.blocked,
            "breakdown": check_breakdown(origin, conf, issues),
        }

    def qa_report(self, project, *, document_id=None, segment_ids=None, include_clean=False):
        """QA every translated line, including project-wide consistency."""
        with self.db.read() as db:
            project_id = resolve_project(db, project)["id"]
            sql = (
                "SELECT s.*, t.target AS t_target, t.origin AS t_origin, t.status AS t_status,"
                " t.confidence AS t_confidence FROM segments s JOIN documents d ON d.id=s.document_id"
                " JOIN translations t ON t.segment_id=s.id WHERE d.project_id=? AND s.archived=0 AND d.archived=0"
            )
            params = [project_id]
            if document_id is not None:
                sql += " AND s.document_id=?"
                params.append(document_id)
            rows = db.all("segments", sql + " ORDER BY s.document_id, s.ordinal, s.id", params)
            approved = {}
            for sid, source_hash, target in db.execute(
                "SELECT s.id, s.source_hash, t.target FROM segments s JOIN translations t ON t.segment_id=s.id"
                " JOIN documents d ON d.id=s.document_id WHERE d.project_id=? AND s.archived=0 AND t.status='approved'",
                (project_id,),
            ):
                approved.setdefault(source_hash, {})[int(sid)] = target
        wanted = set(segment_ids) if segment_ids is not None else None
        env = self.environment(project_id, with_tm=False)
        report = []
        for r in rows:
            if wanted is not None and r["id"] not in wanted:
                continue
            if not (r["t_target"] or "").strip():
                continue
            cseg = chain_segment(r)
            others = tuple(sorted({v for k, v in approved.get(r["source_hash"], {}).items() if k != r["id"]}))
            conf, issues = evaluate(
                cseg,
                r["t_target"],
                r["t_origin"],
                env,
                approved=r["t_status"] == "approved",
                consistency_targets=others,
            )
            if issues or include_clean:
                report.append(
                    {
                        "segment_id": r["id"],
                        "key": r["string_key"],
                        "source": r["source_raw"],
                        "target": r["t_target"],
                        "status": r["t_status"],
                        "origin": r["t_origin"],
                        "stored_confidence": r["t_confidence"],
                        "confidence": conf.to_dict(),
                        "issues": [i.to_dict() for i in issues],
                    }
                )
        return report

    def suggest(self, segment_id):
        """What the chain would produce now, plus memory matches and glossary hits."""
        with self.db.read() as db:
            seg, project = segment_project(db, segment_id)
        cseg = chain_segment(seg)
        config = project_config(project)
        env = self.environment(project["id"], langs=(cseg.source_lang,))
        result = translate(cseg, env)
        ckey = context_key(config.context.tm_context_fields, cseg.context_class, cseg.speaker)
        matches = self.tm_lookup(
            project["id"], cseg.source, cseg.source_lang, context_key=ckey, limit=config.tm.max_matches
        )
        hits = []
        if env.matcher is not None:
            tgt = other_lang(cseg.source_lang)
            for h in env.matcher.find(cseg.source, cseg.source_lang):
                concept = env.matcher.concepts[h.concept_id]
                hits.append(
                    {
                        **h.to_dict(),
                        "target": concept.target_text(tgt),
                        "forbidden": [
                            f.text for f in concept.forms if f.lang == tgt and f.usage == "forbidden"
                        ],
                        "allowed": [f.text for f in concept.forms if f.lang == tgt and f.usage == "allowed"],
                        "category": concept.category,
                        "notes": concept.notes,
                    }
                )
        return {
            "segment_id": segment_id,
            "chain": {"origin": result.origin, "target": result.target, **result.breakdown()},
            "tm": [m.to_dict() for m in matches],
            "terms": hits,
            "hybrid": hybrid_text(cseg.source, cseg.source_lang, env.matcher),
        }
