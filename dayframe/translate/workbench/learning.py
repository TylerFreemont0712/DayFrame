"""The learning loop: term candidates, edit mining, pattern mining and progress metrics.

Every output is a candidate or a ``system:learner`` proposal: past results never change
silently, and a rejected suggestion is not proposed again.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from ..errors import ValidationError
from ..learn.candidates import SegmentText, extract_candidates
from ..learn.mining import ApprovedPair, EditRecord, mine_patterns, mine_substitutions
from ..pipeline.confidence import is_ai_origin
from ..termbase.matcher import ALL_USAGES
from ..text.normalize import match_form
from .common import project_config, resolve_project
from .db import utcnow
from .pipeline import MACHINE_ORIGINS
from .termbase import concept_label

LEARNER = "system:learner"
CANDIDATE_STATUSES = ("new", "accepted", "rejected")


def _form_dict(f):
    return {
        "lang": f["lang"],
        "text": f["text"],
        "usage": f["usage"],
        "match_mode": f["match_mode"],
        "case_sensitive": bool(f["case_sensitive"]),
        "reading": f["reading"],
        "romanization": f["romanization"],
        "notes": f["notes"],
    }


class LearningMixin:
    # ------------------------------------------------------------------ term candidates
    def extract_term_candidates(self, project, *, min_frequency=2, limit=300, use_tokenizer=True):
        """Scan the project's sources for term candidates and store them for review."""
        with self.db.read() as db:
            proj = resolve_project(db, project)
            rows = db.execute(
                "SELECT s.id, s.document_id, s.string_key, s.source_raw, s.source_lang, t.target, t.status"
                " FROM segments s JOIN documents d ON d.id=s.document_id LEFT JOIN translations t ON t.segment_id=s.id"
                " WHERE d.project_id=? AND s.archived=0 AND d.archived=0 ORDER BY s.id",
                (proj["id"],),
            ).fetchall()
        pid = proj["id"]
        opts = project_config(proj).normalization.options()
        matcher = self.matcher(pid)
        by_lang = defaultdict(list)
        for sid, doc_id, key, source, lang, target, status in rows:
            covered = tuple(sorted((h.start, h.end) for h in matcher.find(source, lang, usages=ALL_USAGES)))
            by_lang[lang].append(
                SegmentText(
                    int(sid),
                    int(doc_id),
                    key,
                    source,
                    target if status == "approved" else None,
                    covered=covered,
                )
            )
        totals = {"found": 0, "new": 0, "updated": 0}
        with self.db.write() as db:
            for lang in sorted(by_lang):
                known = {
                    match_form(f.text, f.lang, opts)
                    for c in matcher.concepts.values()
                    for f in c.forms
                    if f.lang == lang
                }
                found = extract_candidates(
                    by_lang[lang], lang, known=known, opts=opts, min_frequency=min_frequency,
                    use_tokenizer=use_tokenizer, limit=limit,
                )  # fmt: skip
                totals["found"] += len(found)
                existing = {
                    c["match_form"]: c
                    for c in db.all(
                        "term_candidates",
                        "SELECT * FROM term_candidates WHERE project_id=? AND lang=?",
                        (pid, lang),
                    )
                }
                now = utcnow()
                for cand in found:
                    row = existing.get(cand.match_form)
                    evidence = {"segments": sorted(set(cand.segments))[:50], **cand.target_evidence}
                    if row is None:
                        db.insert(
                            "term_candidates",
                            {
                                "project_id": pid, "lang": lang, "text": cand.text[:500],
                                "match_form": cand.match_form[:500], "score": cand.score, "frequency": cand.frequency,
                                "features": cand.feature_dict(), "kwic": cand.kwic,
                                "proposed_target": cand.proposed_target, "evidence": evidence, "status": "new",
                                "created_at": now, "updated_at": now,
                            },
                        )  # fmt: skip
                        totals["new"] += 1
                    elif (row["score"], row["frequency"], row["proposed_target"]) != (
                        cand.score,
                        cand.frequency,
                        cand.proposed_target,
                    ):
                        db.update(
                            "term_candidates",
                            row["id"],
                            {
                                "score": cand.score, "frequency": cand.frequency, "features": cand.feature_dict(),
                                "kwic": cand.kwic, "proposed_target": cand.proposed_target, "evidence": evidence,
                                "updated_at": now,
                            },
                        )  # fmt: skip
                        totals["updated"] += 1
            db.emit(self.actor, "learn.candidates", "project", entity_id=pid, project_id=pid, payload=totals)
        return totals

    def term_candidates(self, project, *, status="new", lang=None, offset=0, limit=100):
        if status is not None and status not in CANDIDATE_STATUSES:
            raise ValidationError("status must be one of %s" % ", ".join(CANDIDATE_STATUSES))
        with self.db.read() as db:
            sql, params = (
                "SELECT * FROM term_candidates WHERE project_id=?",
                [resolve_project(db, project)["id"]],
            )
            if status is not None:
                sql += " AND status=?"
                params.append(status)
            if lang is not None:
                sql += " AND lang=?"
                params.append(lang)
            sql += " ORDER BY score DESC, match_form LIMIT %d OFFSET %d" % (
                max(1, min(limit, 2000)),
                max(0, offset),
            )
            return db.all("term_candidates", sql, params)

    def accept_candidate(self, candidate_id, *, target=None, category="general", glossary=None, notes=None):
        """The owner accepts: the term goes into the glossary. Anyone else (the local AI, the
        learner) makes a term proposal instead."""
        with self.db.read() as db:
            c = db.get("term_candidates", candidate_id, "term candidate")
        if c["status"] != "new":
            raise ValidationError("candidate %d is already %s" % (candidate_id, c["status"]))
        translation = (target or c["proposed_target"] or "").strip()
        if not translation:
            raise ValidationError("give a translation (none could be proposed)")
        ja, en = (c["text"], translation) if c["lang"] == "ja" else (translation, c["text"])
        result = {}
        with self.db.write() as db:
            if self.actor.startswith("human:"):
                g = (
                    self.get_glossary(glossary)
                    if glossary is not None
                    else self.default_glossary(c["project_id"])
                )
                result["concept"] = self.add_concept(
                    g["id"], [{"lang": "ja", "text": ja}, {"lang": "en", "text": en}], category=category, notes=notes,
                    reason="term candidate %d" % candidate_id,
                )  # fmt: skip
            else:
                result["proposal"] = self.propose_term(
                    c["project_id"], ja=ja, en=en, category=category, notes=notes,
                    evidence=[kw.get("key", "") for kw in (c["kwic"] or [])][:10], glossary=glossary,
                )  # fmt: skip
            db.update("term_candidates", candidate_id, {"status": "accepted", "updated_at": utcnow()})
            db.emit(
                self.actor, "learn.candidate_accepted", "term_candidate", entity_id=candidate_id,
                project_id=c["project_id"], payload={"text": c["text"], "target": translation},
            )  # fmt: skip
            result["candidate"] = db.get("term_candidates", candidate_id)
        return result

    def reject_candidate(self, candidate_id):
        with self.db.write() as db:
            c = db.get("term_candidates", candidate_id, "term candidate")
            if c["status"] != "rejected":
                db.update("term_candidates", candidate_id, {"status": "rejected", "updated_at": utcnow()})
                db.emit(
                    self.actor, "learn.candidate_rejected", "term_candidate", entity_id=candidate_id,
                    project_id=c["project_id"], payload={"text": c["text"]},
                )  # fmt: skip
            return db.get("term_candidates", candidate_id)

    # ------------------------------------------------------------------ miners
    def _seen_payloads(self, project_id, kind):
        """Payloads of learner proposals that are pending, rejected or accepted: these are not
        proposed again."""
        with self.db.read() as db:
            return [
                p["payload"]
                for p in db.all(
                    "proposals",
                    "SELECT payload FROM proposals WHERE project_id=? AND kind=? AND author=? AND status!='superseded'",
                    (project_id, kind, LEARNER),
                )
            ]

    def mine_edits(self, project, *, min_count=2):
        """Repeated corrections of the owner become forbidden-form or house-style proposals."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            rows = db.execute(
                "SELECT e.id, e.segment_id, e.before_origin, e.diff, s.source_lang FROM edit_events e"
                " JOIN segments s ON s.id=e.segment_id JOIN documents d ON d.id=s.document_id"
                " WHERE d.project_id=? ORDER BY e.id",
                (pid,),
            ).fetchall()
        from .db import loads

        by_target_lang = defaultdict(list)
        for eid, sid, origin, diff, src_lang in rows:
            by_target_lang["en" if src_lang == "ja" else "ja"].append(
                EditRecord(int(eid), int(sid), origin, loads(diff) or [])
            )
        matcher = self.matcher(pid)
        learner = self.acting_as(LEARNER)
        seen_subs = {(p.get("find"), p.get("replace")) for p in self._seen_payloads(pid, "substitution")}
        seen_changes = {
            (p.get("concept_id"), p.get("forbidden")) for p in self._seen_payloads(pid, "term_change")
        }
        created = []
        for lang in sorted(by_target_lang):
            for sub in mine_substitutions(by_target_lang[lang], min_count=min_count):
                concept_id = None
                for cid in sorted(matcher.concepts):
                    preferred = matcher.concepts[cid].target_text(lang)
                    if preferred and preferred.casefold() == sub.replace.casefold():
                        concept_id = cid
                        break
                if concept_id is not None:
                    concept = self.get_concept(concept_id)
                    if (
                        any(
                            f["lang"] == lang and f["text"].casefold() == sub.find.casefold()
                            for f in concept["forms"]
                        )
                        or (concept_id, sub.find) in seen_changes
                    ):
                        continue
                    forms = [_form_dict(f) for f in concept["forms"]]
                    forms.append({"lang": lang, "text": sub.find, "usage": "forbidden"})
                    p = learner.propose_term_change(
                        concept_id, base_revision=concept["revision"], forms=forms,
                        reason="changed to %r in %d lines" % (sub.replace, sub.count), project=pid,
                    )  # fmt: skip
                    with self.db.write() as db:
                        payload = {
                            **p["payload"],
                            "concept_id": concept_id,
                            "forbidden": sub.find,
                            "evidence": sub.to_dict(),
                        }
                        db.update("proposals", p["id"], {"payload": payload})
                    created.append(
                        {
                            "proposal_id": p["id"],
                            "kind": "term_change",
                            "label": concept_label(concept),
                            **sub.to_dict(),
                        }
                    )
                elif (sub.find, sub.replace) not in seen_subs:
                    p = learner.propose_substitution(
                        pid, find=sub.find, replace=sub.replace, lang=lang, evidence=sub.to_dict()
                    )
                    created.append({"proposal_id": p["id"], "kind": "substitution", **sub.to_dict()})
        return {"edits": len(rows), "proposals": created}

    def mine_rule_patterns(self, project, *, min_support=3):
        """Approved pairs that differ only in terms or numbers become rule proposals."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            rows = db.execute(
                "SELECT s.id, s.source_raw, s.source_lang, t.target FROM segments s"
                " JOIN translations t ON t.segment_id=s.id JOIN documents d ON d.id=s.document_id"
                " WHERE d.project_id=? AND s.archived=0 AND t.status='approved' ORDER BY s.id",
                (pid,),
            ).fetchall()
        matcher = self.matcher(pid)
        rules = self.rule_specs(pid)
        learner = self.acting_as(LEARNER)
        seen = {p.get("source_regex") for p in self._seen_payloads(pid, "pattern_rule")}
        created = []
        for src in ("ja", "en"):
            pairs = [
                ApprovedPair(int(sid), source, target) for sid, source, lang, target in rows if lang == src
            ]
            if len(pairs) < min_support:
                continue
            tgt = "en" if src == "ja" else "ja"
            for cand in mine_patterns(pairs, matcher, src, tgt, min_support=min_support, existing=rules):
                if cand.source_regex in seen:
                    continue
                name = "mined %d: %s" % (len(created) + 1, cand.target_template[:40])
                p = learner.propose_pattern_rule(
                    pid, name=name, direction="%s>%s" % (src, tgt), source_regex=cand.source_regex,
                    target_template=cand.target_template, slots=cand.slots,
                    examples=[e["source"] for e in cand.examples[:10]],
                )  # fmt: skip
                created.append({"proposal_id": p["id"], **cand.to_dict()})
        return {"approved_pairs": len(rows), "proposals": created}

    def learn(self, project):
        """Run every miner."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
        result = {
            "candidates": self.extract_term_candidates(pid),
            "edits": self.mine_edits(pid),
            "patterns": self.mine_rule_patterns(pid),
        }
        with self.db.write() as db:
            db.emit(
                self.actor, "learn.run", "project", entity_id=pid, project_id=pid,
                payload={
                    "candidates": result["candidates"], "edit_proposals": len(result["edits"]["proposals"]),
                    "pattern_proposals": len(result["patterns"]["proposals"]),
                },
            )  # fmt: skip
        return result

    # ------------------------------------------------------------------ metrics
    def trend(self, project, *, weeks=8):
        """Week by week, newest last: lines approved, how many of them the owner had to correct
        first, and the share approved as they were (filled, drafted or proposed). The learning
        loop is working when that share goes up."""
        import datetime as dt

        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            seg_ids = (
                "SELECT s.id FROM segments s JOIN documents d ON d.id=s.document_id WHERE d.project_id=?"
            )
            approvals = db.execute(
                "SELECT r.created_at, r.translation_id FROM translation_revisions r JOIN translations t"
                " ON t.id=r.translation_id WHERE r.status='approved' AND t.segment_id IN (%s)" % seg_ids,
                (pid,),
            ).fetchall()
            edits = db.execute(
                "SELECT at, translation_id FROM edit_events WHERE segment_id IN (%s)" % seg_ids, (pid,)
            ).fetchall()
        today = dt.date.today()
        start = today - dt.timedelta(days=today.weekday() + 7 * (weeks - 1))

        def week(stamp):
            day = dt.date.fromisoformat(str(stamp)[:10])
            return None if day < start else (day - start).days // 7

        corrected = defaultdict(set)
        for at, tid in edits:
            index = week(at)
            if index is not None:
                corrected[index].add(tid)
        rows = [
            {"week": (start + dt.timedelta(days=7 * i)).isoformat(), "approved": 0, "corrected": 0}
            for i in range(weeks)
        ]
        for at, tid in approvals:
            index = week(at)
            if index is None:
                continue
            rows[index]["approved"] += 1
            if tid in corrected[index]:
                rows[index]["corrected"] += 1
        for r in rows:
            r["as_they_were"] = (
                round((r["approved"] - r["corrected"]) / r["approved"], 4) if r["approved"] else None
            )
        return rows

    def learned(self, project, *, limit=50):
        """What the learning loop proposed and the owner accepted, newest first."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            return db.all(
                "proposals",
                "SELECT * FROM proposals WHERE project_id=? AND author=? AND status='accepted'"
                " ORDER BY reviewed_at DESC, id DESC LIMIT ?",
                (pid, LEARNER, int(limit)),
            )

    def progress(self, project):
        """ "Getting better" metrics and the trust report per author."""
        from rapidfuzz.distance import Levenshtein

        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            seg_ids = (
                "SELECT s.id FROM segments s JOIN documents d ON d.id=s.document_id WHERE d.project_id=?"
            )
            produced = dict(
                db.execute(
                    "SELECT r.origin, count(r.id) FROM translation_revisions r JOIN translations t"
                    " ON t.id=r.translation_id WHERE t.segment_id IN (%s) GROUP BY r.origin" % seg_ids,
                    (pid,),
                ).fetchall()
            )
            edits = db.execute(
                'SELECT before_origin, "before", "after" FROM edit_events WHERE segment_id IN (%s)' % seg_ids,
                (pid,),
            ).fetchall()
            reviews = db.execute(
                "SELECT author, kind, status FROM proposals WHERE project_id=?", (pid,)
            ).fetchall()
            accepted_edited = Counter(
                str(a)
                for (a,) in db.execute(
                    "SELECT p.author FROM proposals p JOIN edit_events e ON e.segment_id=p.entity_id"
                    " AND e.before_origin=substr(p.author, 1, 40) WHERE p.project_id=? AND p.status='accepted'"
                    " AND p.kind='translation'",
                    (pid,),
                ).fetchall()
            )
            candidates = dict(
                db.execute(
                    "SELECT status, count(id) FROM term_candidates WHERE project_id=? GROUP BY status", (pid,)
                ).fetchall()
            )
        stats = self.stats(pid)
        machine = sum(v for k, v in stats["by_origin"].items() if k in MACHINE_ORIGINS)
        ai = sum(v for k, v in stats["by_origin"].items() if is_ai_origin(k))
        by_origin = defaultdict(list)
        for origin, before, after in edits:
            by_origin[str(origin)].append(Levenshtein.normalized_distance(before, after))
        edit_stats = {}
        for origin in sorted(by_origin):
            values = by_origin[origin]
            # A draft accepted after an edit leaves no revision of its own, only the edit.
            made = int(produced.get(origin, 0)) + accepted_edited.get(origin, 0) or len(values)
            edit_stats[origin] = {
                "edits": len(values),
                "edit_rate": round(len(values) / max(made, 1), 4),
                "avg_edit_distance": round(sum(values) / len(values), 4),
            }
        authors = defaultdict(Counter)
        for author, _kind, status in reviews:
            authors[str(author)][str(status)] += 1
        trust = {}
        for author in sorted(authors):
            c = authors[author]
            reviewed = c["accepted"] + c["rejected"]
            edited = accepted_edited.get(author, 0)
            trust[author] = {
                **{k: c[k] for k in ("pending", "accepted", "rejected", "superseded")},
                "accepted_after_edit": edited,
                "acceptance_rate": round(c["accepted"] / reviewed, 4) if reviewed else None,
                "first_pass_rate": round((c["accepted"] - edited) / reviewed, 4) if reviewed else None,
            }
        total = stats["total"]
        return {
            "segments": total,
            "translated": stats["translated"],
            "approved": stats["approved"],
            "auto_filled_share": round(machine / total, 4) if total else 0.0,
            "ai_share": round(ai / total, 4) if total else 0.0,
            "by_origin": stats["by_origin"],
            "edits_by_origin": edit_stats,
            "trust": trust,
            "glossary_concepts": len(self.matcher(pid).concepts),
            "tm_units": self.tm_count(pid),
            "term_candidates": {k: int(v) for k, v in sorted(candidates.items())},
        }
