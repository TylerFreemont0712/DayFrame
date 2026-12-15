"""Pattern rules: regex templates that translate whole formulaic lines (dates, counts, item
gains), with slots filled from the glossary. Saved with optimistic locking; a tester runs an
unsaved rule against samples or the project's own lines."""

from __future__ import annotations

from ..errors import ConflictError, ValidationError
from ..pipeline.pattern import RuleSpec, apply_rules, validate_rule
from .common import project_config, resolve_project
from .db import utcnow

EDITABLE = ("name", "source_regex", "target_template", "slots", "priority", "notes", "active")


def rule_spec(rule):
    return RuleSpec(
        rule["id"],
        rule["name"],
        rule["direction"],
        rule["source_regex"],
        rule["target_template"],
        dict(rule["slots"] or {}),
        rule["priority"],
    )


class RulesMixin:
    def create_rule(
        self,
        project,
        *,
        name,
        direction,
        source_regex,
        target_template,
        slots=None,
        priority=0,
        notes=None,
        active=True,
    ):
        if direction not in ("ja>en", "en>ja"):
            raise ValidationError("direction must be ja>en or en>ja")
        if not (name or "").strip():
            raise ValidationError("a rule needs a name")
        validate_rule(source_regex, target_template, slots or {})
        with self.db.write() as db:
            proj = resolve_project(db, project)
            now = utcnow()
            ident = db.insert(
                "pattern_rules",
                {
                    "project_id": proj["id"],
                    "name": name.strip(),
                    "direction": direction,
                    "source_regex": source_regex,
                    "target_template": target_template,
                    "slots": dict(slots or {}),
                    "priority": priority,
                    "active": active,
                    "notes": notes,
                    "revision": 1,
                    "created_by": self.actor,
                    "updated_by": self.actor,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            db.emit(
                self.actor, "rule.created", "rule", entity_id=ident, project_id=proj["id"],
                payload={"name": name.strip()},
            )  # fmt: skip
            return db.get("pattern_rules", ident)

    def update_rule(self, rule_id, *, base_revision, **changes):
        unknown = set(changes) - set(EDITABLE)
        if unknown:
            raise ValidationError("unknown rule field %r" % sorted(unknown)[0])
        with self.db.write() as db:
            rule = db.get("pattern_rules", rule_id, "rule")
            if rule["revision"] != base_revision:
                raise ConflictError(
                    "rule %d changed (revision %d)" % (rule_id, rule["revision"]),
                    current_revision=rule["revision"],
                )
            values = {k: v for k, v in changes.items() if v is not None}
            if "name" in values:
                values["name"] = values["name"].strip()
                if not values["name"]:
                    raise ValidationError("a rule needs a name")
            if "notes" in values:
                values["notes"] = values["notes"] or None
            after = {**rule, **values}
            validate_rule(after["source_regex"], after["target_template"], after["slots"] or {})
            if all(after[k] == rule[k] for k in EDITABLE):
                return rule
            values.update(revision=rule["revision"] + 1, updated_by=self.actor, updated_at=utcnow())
            db.update("pattern_rules", rule_id, values)
            db.emit(
                self.actor, "rule.updated", "rule", entity_id=rule_id, project_id=rule["project_id"],
                payload={"revision": values["revision"]},
            )  # fmt: skip
            return db.get("pattern_rules", rule_id)

    def delete_rule(self, rule_id):
        """Remove a rule. Jobs keep a copy of the rules they ran with, so replays still work."""
        with self.db.write() as db:
            rule = db.get("pattern_rules", rule_id, "rule")
            db.execute("DELETE FROM pattern_rules WHERE id=?", (rule_id,))
            db.emit(
                self.actor, "rule.deleted", "rule", entity_id=rule_id, project_id=rule["project_id"],
                payload={"name": rule["name"]},
            )  # fmt: skip

    def get_rule(self, rule_id):
        with self.db.read() as db:
            return db.get("pattern_rules", rule_id, "rule")

    def list_rules(self, project, *, active_only=False):
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            sql = "SELECT * FROM pattern_rules WHERE project_id=?"
            if active_only:
                sql += " AND active=1"
            return db.all("pattern_rules", sql + " ORDER BY priority DESC, id", (pid,))

    def rule_specs(self, project):
        return [rule_spec(r) for r in self.list_rules(project, active_only=True)]

    def test_rule(
        self, project, *, direction, source_regex, target_template, slots=None, samples=None, limit=50
    ):
        """Run an unsaved rule against sample texts or the project's lines."""
        validate_rule(source_regex, target_template, slots or {})
        spec = RuleSpec(0, "test", direction, source_regex, target_template, dict(slots or {}))
        src, tgt = direction.split(">")
        with self.db.read() as db:
            proj = resolve_project(db, project)
            profiles = project_config(proj).placeholders.profiles()
            if samples is not None:
                texts = [(None, t) for t in samples]
            else:
                texts = [
                    (int(r[0]), str(r[1]))
                    for r in db.execute(
                        "SELECT s.id, s.source_raw FROM segments s JOIN documents d ON d.id=s.document_id"
                        " WHERE d.project_id=? AND s.archived=0 AND s.source_lang=? ORDER BY s.id",
                        (proj["id"], src),
                    )
                ]
        matcher = self.matcher(proj["id"])
        out = []
        for segment_id, text in texts:
            hit = apply_rules([spec], text, matcher, src, tgt, profiles)
            if hit is not None or samples is not None:
                out.append(
                    {
                        "segment_id": segment_id,
                        "source": text,
                        "target": hit.target if hit else None,
                        "slots": hit.slots if hit else None,
                    }
                )
            if len(out) >= limit:
                break
        return out
