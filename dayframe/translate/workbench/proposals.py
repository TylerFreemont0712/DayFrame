"""Proposals: how the local AI, the learning loop and reviewers contribute.

Everything that is not the owner's own edit enters as a proposal: an AI draft, a suggested
term, rule, house-style substitution or context. A proposal never changes project data until
the owner accepts it; accepting applies the change in one transaction (revision, event, memory
learning and flag clearing included) and supersedes rival proposals for the same item.

Language-model actors (``ai:…``, and ``claude:…`` in migrated data) can propose but never
accept or reject.
"""

from __future__ import annotations

from ..config import CONTEXT_CLASSES, StyleSubstitution
from ..errors import ConflictError, NotFoundError, ValidationError
from ..pipeline.confidence import is_ai_origin
from ..pipeline.pattern import RuleSpec, apply_rules, validate_rule
from ..values import PROPOSAL_KINDS
from .common import project_config, resolve_project, segment_project, token_diff
from .db import utcnow
from .termbase import check_fields, check_forms, form_input
from .translations import translation_of, write_translation

MAX_TARGET = 20_000
MAX_NOTE = 4_000
SYSTEM = "system:proposals"


def check_note(value, name="notes"):
    if value is None or not str(value).strip():
        return None
    if len(value) > MAX_NOTE:
        raise ValidationError("%s is longer than %d characters" % (name, MAX_NOTE))
    return value.strip()


class ProposalsMixin:
    # ------------------------------------------------------------------ helpers
    def _create_proposal(
        self, db, *, project_id, kind, entity, entity_id, payload, base_revision=None, source_hash=None, qa=None,
        confidence=None, self_confidence=None,
    ):  # fmt: skip
        assert kind in PROPOSAL_KINDS
        if self_confidence is not None and not 0 <= self_confidence <= 100:
            raise ValidationError("self-confidence must be between 0 and 100")
        if project_id is not None and is_ai_origin(self.actor):
            if not project_config(db.get("projects", project_id)).claude.enabled:
                raise ValidationError("AI contributions are turned off for this project")
        now = utcnow()
        ident = db.insert(
            "proposals",
            {
                "project_id": project_id,
                "kind": kind,
                "entity": entity,
                "entity_id": entity_id,
                "payload": payload,
                "author": self.actor,
                "base_revision": base_revision,
                "source_hash": source_hash,
                "qa": qa or {},
                "confidence": confidence,
                "self_confidence": self_confidence,
                "status": "pending",
                "created_at": now,
            },
        )
        if entity_id is not None:
            # A newer proposal from the same author for the same item replaces the older one.
            db.execute(
                "UPDATE proposals SET status='superseded', reason=?, reviewer=?, reviewed_at=? WHERE kind=?"
                " AND entity=? AND entity_id=? AND author=? AND status='pending' AND id!=?",
                (
                    "superseded by proposal %d" % ident,
                    SYSTEM,
                    now,
                    kind,
                    entity,
                    entity_id,
                    self.actor,
                    ident,
                ),
            )
        db.emit(
            self.actor, "proposal.created", "proposal", entity_id=ident, project_id=project_id,
            payload={"kind": kind, "entity": entity, "entity_id": entity_id},
        )  # fmt: skip
        return db.get("proposals", ident)

    def _refresh_segments(self, project_id, segment_ids):
        if project_id is not None and segment_ids:
            self.refresh_flags(project_id, segment_ids=list(segment_ids))

    # ------------------------------------------------------------------ submissions
    def submit_translation(
        self, segment_id, target, *, base_revision, notes=None, self_confidence=None, refresh=True
    ):
        """Propose a target. It is QA-checked and scored now; blockers are refused."""
        if not (target or "").strip():
            raise ValidationError("the target is empty")
        if len(target) > MAX_TARGET:
            raise ValidationError("the target is longer than %d characters" % MAX_TARGET)
        notes = check_note(notes)
        check = self.check(segment_id, target, origin=self.actor)
        if check["blocked"]:
            problems = "; ".join(i.message for i in check["issues"] if i.severity == "blocker")
            raise ValidationError("the target fails blocking QA checks: %s" % problems)
        with self.db.write() as db:
            seg, project = segment_project(db, segment_id)
            t = translation_of(db, segment_id)
            current = t["revision"] if t else 0
            if base_revision != current:
                raise ConflictError(
                    "line %d changed (revision %d, the draft was based on %d)"
                    % (segment_id, current, base_revision),
                    current_revision=current,
                )
            conf = check["confidence"]
            proposal = self._create_proposal(
                db, project_id=project["id"], kind="translation", entity="segment", entity_id=segment_id,
                payload={"target": target, "notes": notes}, base_revision=base_revision,
                source_hash=seg["source_hash"],
                qa={
                    "issues": [i.to_dict() for i in check["issues"]],
                    "penalties": [list(x) for x in conf.penalties], "band": conf.band,
                },
                confidence=conf.score, self_confidence=self_confidence,
            )  # fmt: skip
        if refresh:
            self._refresh_segments(project["id"], [segment_id])
        return proposal

    def submit_translations(self, items):
        """Batch submit; each item stands alone (one bad item does not stop the rest)."""
        results = []
        touched = {}
        for item in items:
            sid = item.get("segment_id")
            try:
                if not isinstance(sid, int):
                    raise ValidationError("segment_id must be an integer")
                if not isinstance(item.get("target"), str):
                    raise ValidationError("target must be text")
                base = item.get("base_revision")
                if not isinstance(base, int):
                    raise ValidationError("base_revision must be an integer")
                proposal = self.submit_translation(
                    sid, item["target"], base_revision=base, notes=item.get("notes"),
                    self_confidence=item.get("self_confidence"), refresh=False,
                )  # fmt: skip
                touched.setdefault(proposal["project_id"], []).append(sid)
                results.append({"segment_id": sid, "ok": True, "proposal": proposal})
            except (ValidationError, ConflictError, NotFoundError) as exc:
                results.append(
                    {
                        "segment_id": sid,
                        "ok": False,
                        "error": {"type": type(exc).__name__, "message": str(exc)},
                    }
                )
        for project_id, ids in touched.items():
            self._refresh_segments(project_id, ids)
        return results

    def propose_term(
        self, project, *, ja, en, category="general", notes=None, evidence=None, glossary=None, en_allowed=(),
        en_forbidden=(), reading=None,
    ):  # fmt: skip
        """Propose a new term (into the project's own glossary unless one is given)."""
        forms = [
            {"lang": "ja", "text": ja, "usage": "preferred", "reading": reading or None},
            {"lang": "en", "text": en, "usage": "preferred"},
        ]
        forms += [{"lang": "en", "text": x, "usage": "allowed"} for x in en_allowed]
        forms += [{"lang": "en", "text": x, "usage": "forbidden"} for x in en_forbidden]
        check_forms([form_input(f) for f in forms])
        check_fields(category, "approved", None)
        g = self.get_glossary(glossary) if glossary is not None else self.default_glossary(project)
        existing = self.find_terms(project, ja, "ja")
        duplicate = [h["concept_id"] for h in existing if h["start"] == 0 and h["end"] == len(ja)]
        with self.db.write() as db:
            pid = resolve_project(db, project)["id"]
            return self._create_proposal(
                db, project_id=pid, kind="term", entity="glossary", entity_id=g["id"],
                payload={
                    "forms": forms, "category": category, "notes": check_note(notes),
                    "evidence": list(evidence or [])[:20], "duplicate_of": duplicate,
                },
            )  # fmt: skip

    def propose_term_change(
        self, concept_id, *, base_revision, forms=None, category=None, notes=None, reason=None, project=None
    ):
        current = self.get_concept(concept_id)
        if current["revision"] != base_revision:
            raise ConflictError(
                "term %d changed (revision %d)" % (concept_id, current["revision"]),
                current_revision=current["revision"],
            )
        if forms is not None:
            check_forms([form_input(f) for f in forms])
        if forms is None and category is None and notes is None:
            raise ValidationError("propose at least one change (forms, category or notes)")
        with self.db.write() as db:
            pid = resolve_project(db, project)["id"] if project is not None else None
            return self._create_proposal(
                db, project_id=pid, kind="term_change", entity="concept", entity_id=concept_id,
                base_revision=base_revision,
                payload={
                    "forms": list(forms) if forms is not None else None, "category": category, "notes": notes,
                    "reason": check_note(reason, "reason"), "before": current,
                },
            )  # fmt: skip

    def propose_pattern_rule(
        self, project, *, name, direction, source_regex, target_template, slots=None, examples=(), priority=0
    ):
        if direction not in ("ja>en", "en>ja"):
            raise ValidationError("direction must be ja>en or en>ja")
        if not (name or "").strip():
            raise ValidationError("the rule needs a name")
        validate_rule(source_regex, target_template, slots or {})
        with self.db.read() as db:
            proj = resolve_project(db, project)
        profiles = project_config(proj).placeholders.profiles()
        matcher = self.matcher(proj["id"])
        spec = RuleSpec(0, name, direction, source_regex, target_template, dict(slots or {}))
        src, tgt = direction.split(">")
        tried = []
        for example in list(examples)[:20]:
            hit = apply_rules([spec], example, matcher, src, tgt, profiles)
            tried.append({"source": example, "target": hit.target if hit else None})
        with self.db.write() as db:
            return self._create_proposal(
                db, project_id=proj["id"], kind="pattern_rule", entity="project", entity_id=None,
                payload={
                    "name": name.strip(), "direction": direction, "source_regex": source_regex,
                    "target_template": target_template, "slots": dict(slots or {}), "priority": priority,
                    "examples": tried,
                },
            )  # fmt: skip

    def propose_substitution(self, project, *, find, replace, lang="en", evidence=None):
        """Propose a house-style replacement (accepted, it becomes a QA style check)."""
        try:
            StyleSubstitution(find=find, replace=replace, lang=lang).check()
        except Exception as exc:  # noqa: BLE001 - any invalid value is the caller's mistake
            raise ValidationError("invalid substitution: %s" % exc) from None
        with self.db.write() as db:
            pid = resolve_project(db, project)["id"]
            return self._create_proposal(
                db, project_id=pid, kind="substitution", entity="project", entity_id=pid,
                payload={"find": find, "replace": replace, "lang": lang, "evidence": evidence or {}},
            )  # fmt: skip

    def propose_context(self, segment_id, *, context_class=None, speaker=None, note=None):
        if context_class is not None and context_class not in CONTEXT_CLASSES:
            raise ValidationError("unknown context class %r" % context_class)
        if context_class is None and speaker is None and note is None:
            raise ValidationError("propose a class, a speaker or a note")
        with self.db.write() as db:
            seg, project = segment_project(db, segment_id)
            return self._create_proposal(
                db, project_id=project["id"], kind="context", entity="segment", entity_id=segment_id,
                payload={
                    "context_class": context_class, "speaker": speaker, "note": check_note(note, "note"),
                    "before": {"context_class": seg["context_class"], "speaker": seg["speaker"]},
                },
            )  # fmt: skip

    # ------------------------------------------------------------------ reading
    def get_proposal(self, proposal_id):
        with self.db.read() as db:
            return db.get("proposals", proposal_id, "proposal")

    def list_proposals(
        self, project=None, *, status="pending", kind=None, author=None, segment_id=None, min_confidence=None,
        document_id=None, offset=0, limit=200,
    ):  # fmt: skip
        limit = max(1, min(limit, 5000))
        with self.db.read() as db:
            where, params = [], []
            if project is not None:
                where.append("p.project_id=?")
                params.append(resolve_project(db, project)["id"])
            if status is not None:
                where.append("p.status=?")
                params.append(status)
            if kind is not None:
                where.append("p.kind=?")
                params.append(kind)
            if author is not None:
                if author.endswith(":"):
                    where.append("p.author LIKE ?")
                    params.append(author + "%")
                else:
                    where.append("p.author=?")
                    params.append(author)
            if segment_id is not None:
                where.append("p.entity='segment' AND p.entity_id=?")
                params.append(segment_id)
            if document_id is not None:
                where.append(
                    "p.entity='segment' AND p.entity_id IN (SELECT id FROM segments WHERE document_id=?)"
                )
                params.append(document_id)
            if min_confidence is not None:
                where.append("p.confidence>=?")
                params.append(min_confidence)
            sql = "SELECT p.* FROM proposals p"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY p.id LIMIT %d OFFSET %d" % (limit, max(0, offset))
            return db.all("proposals", sql, params)

    def count_pending(self, project=None):
        with self.db.read() as db:
            sql, params = "SELECT kind, count(id) FROM proposals WHERE status='pending'", []
            if project is not None:
                sql += " AND project_id=?"
                params.append(resolve_project(db, project)["id"])
            rows = db.execute(sql + " GROUP BY kind", params).fetchall()
        return {str(k): int(n) for k, n in sorted(rows)}

    # ------------------------------------------------------------------ review
    def _review_allowed(self):
        if is_ai_origin(self.actor):
            raise ValidationError("only the owner can accept or reject proposals")

    def accept(self, proposal_id, *, edited=None, note=None):
        """Apply a proposal in one transaction. ``edited`` replaces a translation's text (the
        edit is recorded so the learning loop can mine it)."""
        self._review_allowed()
        segment_ids = []
        with self.db.write() as db:
            p = db.get("proposals", proposal_id, "proposal")
            if p["status"] != "pending":
                raise ValidationError("proposal %d is already %s" % (proposal_id, p["status"]))
            if p["kind"] == "translation":
                self._accept_translation(db, p, edited)
                segment_ids.append(int(p["entity_id"] or 0))
            elif edited is not None:
                raise ValidationError("only translation proposals can be edited on accept")
            elif p["kind"] == "term":
                pl = p["payload"]
                self.add_concept(
                    int(p["entity_id"] or 0), pl["forms"], category=pl.get("category") or "general",
                    notes=pl.get("notes"), reason="proposal %d by %s" % (p["id"], p["author"]),
                )  # fmt: skip
            elif p["kind"] == "term_change":
                pl = p["payload"]
                self.update_concept(
                    int(p["entity_id"] or 0), base_revision=int(p["base_revision"] or 0), forms=pl.get("forms"),
                    category=pl.get("category"), notes=pl.get("notes"),
                    reason="proposal %d by %s" % (p["id"], p["author"]),
                )  # fmt: skip
            elif p["kind"] == "pattern_rule":
                pl = p["payload"]
                self.create_rule(
                    p["project_id"], name=pl["name"], direction=pl["direction"], source_regex=pl["source_regex"],
                    target_template=pl["target_template"], slots=pl.get("slots") or {},
                    priority=int(pl.get("priority") or 0), notes="from proposal %d by %s" % (p["id"], p["author"]),
                )  # fmt: skip
            elif p["kind"] == "context":
                pl = p["payload"]
                self.set_context(
                    int(p["entity_id"] or 0), context_class=pl.get("context_class"), speaker=pl.get("speaker"),
                    note=pl.get("note"),
                )  # fmt: skip
                segment_ids.append(int(p["entity_id"] or 0))
            elif p["kind"] == "substitution":
                self._accept_substitution(p)
            else:
                raise ValidationError("proposals of kind %r cannot be accepted" % p["kind"])
            db.update(
                "proposals",
                proposal_id,
                {
                    "status": "accepted",
                    "reviewer": self.actor,
                    "reviewed_at": utcnow(),
                    "reason": check_note(note, "note"),
                },
            )
            db.emit(
                self.actor, "proposal.accepted", "proposal", entity_id=proposal_id, project_id=p["project_id"],
                payload={"kind": p["kind"], "edited": edited is not None},
            )  # fmt: skip
            accepted = db.get("proposals", proposal_id)
        self._refresh_segments(accepted["project_id"], segment_ids)
        return accepted

    def _accept_translation(self, db, p, edited):
        seg, project = segment_project(db, int(p["entity_id"] or 0))
        if seg["source_hash"] != p["source_hash"]:
            raise ConflictError(
                "the source of line %d changed after proposal %d was made" % (seg["id"], p["id"])
            )
        t = translation_of(db, seg["id"])
        current = t["revision"] if t else 0
        if current != p["base_revision"]:
            raise ConflictError(
                "line %d changed after proposal %d was made (revision %d, the proposal was based on %s)"
                % (seg["id"], p["id"], current, p["base_revision"]),
                current_revision=current,
            )
        proposed = str(p["payload"]["target"])
        final = edited if edited is not None else proposed
        if not final.strip():
            raise ValidationError("the target is empty")
        changed = final != proposed
        origin = "human" if changed else p["author"][:40]
        check = self.check(seg["id"], final, origin=origin, approved=True)
        if check["blocked"]:
            problems = "; ".join(i.message for i in check["issues"] if i.severity == "blocker")
            raise ValidationError("cannot approve: %s" % problems)
        row = write_translation(
            db, actor=self.actor, seg=seg, project=project, target=final, base_revision=current, origin=origin,
            status="approved", confidence=check["confidence"].score,
            breakdown={**check["breakdown"], "proposal_id": p["id"]}, reason="proposal %d" % p["id"],
        )  # fmt: skip
        if changed:
            db.insert(
                "edit_events",
                {
                    "translation_id": row["id"],
                    "segment_id": seg["id"],
                    "before": proposed,
                    "after": final,
                    "before_origin": p["author"][:40],
                    "diff": token_diff(proposed, final),
                    "actor": self.actor,
                    "at": utcnow(),
                },
            )
        db.execute(
            "UPDATE proposals SET status='superseded', reason=?, reviewer=?, reviewed_at=? WHERE kind='translation'"
            " AND entity='segment' AND entity_id=? AND status='pending' AND id!=?",
            ("proposal %d was accepted" % p["id"], self.actor, utcnow(), seg["id"], p["id"]),
        )

    def _accept_substitution(self, p):
        info = self.get_project(p["project_id"])
        config = info["config"]
        sub = StyleSubstitution(
            find=p["payload"]["find"], replace=p["payload"]["replace"], lang=p["payload"].get("lang", "en")
        )
        if sub in config.qa.substitutions:
            return
        qa = config.qa.replace(substitutions=(*config.qa.substitutions, sub))
        self.update_config(p["project_id"], config.replace(qa=qa), base_hash=info["config_hash"])

    def reject(self, proposal_id, *, reason=None):
        """Reject with a reason (rejections teach the learning loop)."""
        self._review_allowed()
        with self.db.write() as db:
            p = db.get("proposals", proposal_id, "proposal")
            if p["status"] != "pending":
                raise ValidationError("proposal %d is already %s" % (proposal_id, p["status"]))
            reason = check_note(reason, "reason")
            db.update(
                "proposals",
                proposal_id,
                {"status": "rejected", "reviewer": self.actor, "reviewed_at": utcnow(), "reason": reason},
            )
            db.emit(
                self.actor, "proposal.rejected", "proposal", entity_id=proposal_id, project_id=p["project_id"],
                payload={"kind": p["kind"], "reason": reason},
            )  # fmt: skip
            rejected = db.get("proposals", proposal_id)
        if rejected["kind"] == "translation" and rejected["entity_id"] is not None:
            self._refresh_segments(rejected["project_id"], [rejected["entity_id"]])
        return rejected

    def accept_many(
        self, project, *, kind="translation", author=None, min_confidence=None, qa_clean=True, context_class=None,
        proposal_ids=None, limit=500,
    ):  # fmt: skip
        """Accept a filtered set (say, AI drafts that are QA-clean with confidence 80+). Each
        proposal is its own transaction; conflicts are reported, not forced."""
        self._review_allowed()
        candidates = self.list_proposals(
            project, status="pending", kind=kind, author=author, min_confidence=min_confidence, limit=limit
        )
        if proposal_ids is not None:
            wanted = set(proposal_ids)
            candidates = [c for c in candidates if c["id"] in wanted]
        if context_class is not None:
            ids = sorted(
                {
                    c["entity_id"]
                    for c in candidates
                    if c["entity"] == "segment" and c["entity_id"] is not None
                }
            )
            classes = {}
            if ids:
                with self.db.read() as db:
                    classes = dict(
                        db.execute(
                            "SELECT id, context_class FROM segments WHERE id IN (%s)"
                            % ",".join("?" * len(ids)),
                            ids,
                        ).fetchall()
                    )
            candidates = [c for c in candidates if classes.get(c["entity_id"]) == context_class]
        accepted, skipped = [], []
        for c in candidates:
            if qa_clean and (c["qa"] or {}).get("issues"):
                skipped.append({"proposal_id": c["id"], "reason": "has QA issues"})
                continue
            try:
                self.accept(c["id"])
                accepted.append(c["id"])
            except (ConflictError, ValidationError, NotFoundError) as exc:
                skipped.append({"proposal_id": c["id"], "reason": str(exc)})
        return {"accepted": accepted, "skipped": skipped}
