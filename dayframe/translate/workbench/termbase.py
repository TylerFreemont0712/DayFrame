"""Termbase: glossaries, concepts and their forms, snapshots, import and export.

A concept is one meaning with its Japanese and English forms: one preferred form per language,
any number of allowed ones and forbidden ones the QA flags. Glossaries stack per project; a
more specific scope wins. The pipeline and QA read a snapshot: the approved concepts a project
sees, frozen and content-hashed, so a run can say exactly which termbase it used.
"""

from __future__ import annotations

import csv
import io
import re
import threading
from collections import OrderedDict
from pathlib import Path

from ..config import canonical_json, sha256_text
from ..errors import ConflictError, NotFoundError, ValidationError
from ..formats.tables import get_cell, read_table_file, resolve_column
from ..termbase.matcher import ConceptEntry, TermMatcher
from ..text.normalize import NORMALIZER_VERSION, match_form
from ..text.unicode_ranges import contains_japanese
from ..values import CONCEPT_STATUSES, FORM_USAGES, MATCH_MODES, SCOPE_LEVELS
from .common import chunks, escape_like, marks, project_config, resolve_project
from .db import utcnow
from .purge import purge_concepts, purge_glossary, report

SCOPE_NAMES = {v: k for k, v in SCOPE_LEVELS.items()}
CATEGORIES = (
    "general", "character", "item", "skill", "location", "enemy", "ui", "system", "platform",
    "lore", "faction", "status", "quest", "organization", "business", "finance", "legal",
    "technical",
)  # fmt: skip
CATEGORY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
# Header aliases for glossary import auto-mapping.
FIELD_ALIASES = {
    "ja": ("ja", "jp", "japanese", "日本語", "原文", "source_ja", "term_ja"),
    "en": ("en", "english", "英語", "訳語", "target_en", "term_en"),
    "ja_reading": ("ja_reading", "reading", "読み", "よみ", "kana"),
    "ja_allowed": ("ja_allowed", "ja_variants", "ja_alt"),
    "en_allowed": ("en_allowed", "en_variants", "en_alt", "variants", "alternatives"),
    "ja_forbidden": ("ja_forbidden",),
    "en_forbidden": ("en_forbidden", "forbidden", "do_not_use"),
    "category": ("category", "type", "kind", "カテゴリ", "分類", "種別"),
    "pos": ("pos", "part_of_speech", "品詞"),
    "dnt": ("dnt", "do_not_translate", "翻訳不要"),
    "notes": ("notes", "note", "comment", "comments", "備考", "メモ"),
    "max_length": ("max_length", "limit", "max", "文字数制限"),
    "priority": ("priority",),
}
LIST_SPLIT = re.compile(r"\s*[;|｜；]\s*")
TRUE = {"1", "true", "yes", "y", "x", "✓", "○", "はい"}
EXPORT_HEADERS = [
    "concept_id", "category", "ja", "ja_reading", "en", "ja_allowed", "en_allowed", "ja_forbidden",
    "en_forbidden", "dnt", "pos", "max_length", "priority", "status", "notes",
]  # fmt: skip


# ------------------------------------------------------------------ forms
def form_input(value):
    """A checked form dict: lang, text, usage, match_mode, case_sensitive, reading,
    romanization, notes."""
    if not isinstance(value, dict):
        raise ValidationError("a term form must be an object")
    unknown = set(value) - {
        "lang",
        "text",
        "usage",
        "match_mode",
        "case_sensitive",
        "reading",
        "romanization",
        "notes",
    }
    if unknown:
        raise ValidationError("unknown term form field %r" % sorted(unknown)[0])
    lang = value.get("lang")
    if lang not in ("ja", "en"):
        raise ValidationError("a term form's language must be ja or en")
    text = str(value.get("text") or "").strip()
    if not text or len(text) > 500:
        raise ValidationError("term text must be 1–500 characters")
    usage = value.get("usage") or "preferred"
    if usage not in FORM_USAGES:
        raise ValidationError("unknown usage %r" % usage)
    mode = value.get("match_mode") or "exact"
    if mode not in MATCH_MODES:
        raise ValidationError("unknown match mode %r" % mode)
    return {
        "lang": lang,
        "text": text,
        "usage": usage,
        "match_mode": mode,
        "case_sensitive": bool(value.get("case_sensitive", False)),
        "reading": (value.get("reading") or None),
        "romanization": (value.get("romanization") or None),
        "notes": (value.get("notes") or None),
    }


def check_forms(forms):
    """Raise ValidationError unless ``forms`` make a valid concept."""
    if not forms:
        raise ValidationError("a term needs at least one form")
    if not any(f["usage"] != "forbidden" for f in forms):
        raise ValidationError("a term needs at least one preferred or allowed form")
    for lang in ("ja", "en"):
        if sum(1 for f in forms if f["lang"] == lang and f["usage"] == "preferred") > 1:
            raise ValidationError("only one preferred %s form is allowed per term" % lang)
    seen = set()
    for f in forms:
        if f["match_mode"] == "regex":
            try:
                re.compile(f["text"])
            except re.error as exc:
                raise ValidationError("invalid regex form %r: %s" % (f["text"], exc)) from None
        key = (f["lang"], match_form(f["text"], f["lang"]))
        if key in seen:
            raise ValidationError("duplicate %s form %r" % (f["lang"], f["text"]))
        seen.add(key)


def _reading_for(text):
    if not contains_japanese(text):
        return None
    from ..text.tokenize_ja import reading_of

    try:
        return reading_of(text)
    except Exception:  # noqa: BLE001 - the tokenizer is optional for readings
        return None


def _form_rows(forms):
    out = []
    for i, f in enumerate(forms):
        reading = f.get("reading")
        if reading is None and f["lang"] == "ja" and f["match_mode"] != "regex":
            reading = _reading_for(f["text"])
        out.append(
            {
                "ordinal": i,
                "lang": f["lang"],
                "text": f["text"],
                "match_form": match_form(f["text"], f["lang"]) if f["match_mode"] != "regex" else f["text"],
                "reading": reading,
                "romanization": f.get("romanization"),
                "usage": f["usage"],
                "match_mode": f["match_mode"],
                "case_sensitive": bool(f.get("case_sensitive")),
                "notes": f.get("notes"),
            }
        )
    return out


def _signature(forms):
    return [
        (
            f["lang"],
            f["text"],
            f["usage"],
            f["match_mode"],
            bool(f["case_sensitive"]),
            f["reading"],
            f["romanization"],
            f["notes"],
        )
        for f in forms
    ]


def preferred(concept, lang):
    for usage in ("preferred", "allowed"):
        for f in concept["forms"]:
            if f["lang"] == lang and f["usage"] == usage:
                return f
    return None


def concept_label(concept):
    return " / ".join(
        f["text"] for f in (preferred(concept, "ja"), preferred(concept, "en")) if f is not None
    )


def concept_json(concept):
    """Audit form of a concept (term_changes before/after)."""
    return {
        "glossary_id": concept["glossary_id"],
        "category": concept["category"],
        "pos": concept["pos"],
        "dnt": bool(concept["dnt"]),
        "max_length": concept["max_length"],
        "length_unit": concept["length_unit"],
        "notes": concept["notes"],
        "priority": concept["priority"],
        "status": concept["status"],
        "forms": [
            {
                "lang": f["lang"],
                "text": f["text"],
                "usage": f["usage"],
                "match_mode": f["match_mode"],
                "case_sensitive": bool(f["case_sensitive"]),
                "reading": f["reading"],
                "romanization": f["romanization"],
                "notes": f["notes"],
            }
            for f in concept["forms"]
        ],
    }


def load_concepts(db, where="1", params=(), tail=""):
    """Concept rows with their forms (in ordinal order) under "forms"."""
    concepts = db.all("concepts", "SELECT * FROM concepts WHERE %s %s" % (where, tail), params)
    ids = [c["id"] for c in concepts]
    forms = {}
    for chunk in chunks(ids, 900):
        for f in db.all(
            "term_forms",
            "SELECT * FROM term_forms WHERE concept_id IN (%s) ORDER BY ordinal, id" % marks(chunk),
            chunk,
        ):
            forms.setdefault(f["concept_id"], []).append(f)
    for c in concepts:
        c["forms"] = forms.get(c["id"], [])
    return concepts


def load_concept(db, concept_id):
    found = load_concepts(db, "id=?", (concept_id,))
    if not found:
        raise NotFoundError("term not found: %s" % concept_id)
    return found[0]


def _write_forms(db, concept_id, forms):
    db.execute("DELETE FROM term_forms WHERE concept_id=?", (concept_id,))
    for f in _form_rows(forms):
        db.insert("term_forms", {**f, "concept_id": concept_id})


def insert_concepts(db, glossary_id, items, *, actor, reason=None):
    """Add concepts and their first history rows inside the caller's transaction. Each item is a
    dict with "forms" (already checked) and optional category, pos, dnt, notes, max_length,
    length_unit, priority and status. The caller emits the event. Returns the new ids."""
    now = utcnow()
    ids = []
    for item in items:
        ident = db.insert(
            "concepts",
            {
                "glossary_id": glossary_id,
                "category": item.get("category") or "general",
                "pos": item.get("pos"),
                "dnt": bool(item.get("dnt")),
                "max_length": item.get("max_length"),
                "length_unit": item.get("length_unit"),
                "notes": item.get("notes"),
                "priority": item.get("priority") or 0,
                "status": item.get("status") or "approved",
                "revision": 1,
                "created_by": actor,
                "updated_by": actor,
                "created_at": now,
                "updated_at": now,
            },
        )
        for f in _form_rows(item["forms"]):
            db.insert("term_forms", {**f, "concept_id": ident})
        concept = load_concept(db, ident)
        db.insert(
            "term_changes",
            {
                "concept_id": ident,
                "revision": 1,
                "before": None,
                "after": concept_json(concept),
                "actor": actor,
                "reason": reason,
                "at": now,
            },
        )
        ids.append(ident)
    return ids


def parse_scope(scope):
    if isinstance(scope, int):
        level = scope
    elif str(scope).isdigit():
        level = int(scope)
    elif scope in SCOPE_LEVELS:
        level = SCOPE_LEVELS[scope]
    else:
        raise ValidationError("unknown scope %r; expected one of %s" % (scope, ", ".join(SCOPE_LEVELS)))
    if level not in SCOPE_NAMES:
        raise ValidationError("scope level must be 0–4, got %d" % level)
    return level


def resolve_glossary(db, ref):
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        found = db.get("glossaries", int(ref))
    else:
        found = db.one("glossaries", "SELECT * FROM glossaries WHERE name=?", (ref,))
    if found is None:
        raise NotFoundError("glossary not found: %r" % (ref,))
    return found


def glossary_info(db, g):
    g = dict(g)
    g["concept_count"] = int(
        db.scalar("SELECT count(*) FROM concepts WHERE glossary_id=? AND status!='deprecated'", (g["id"],))
        or 0
    )
    g["scope"] = SCOPE_NAMES.get(g["scope_level"], str(g["scope_level"]))
    return g


def snapshot_entries_for(db, project_id):
    """The approved concepts a project sees, as frozen JSON entries, sorted by concept id."""
    glossaries = {
        g["id"]: g
        for g in db.all(
            "glossaries",
            "SELECT g.* FROM glossaries g JOIN project_glossaries pg ON pg.glossary_id=g.id"
            " WHERE pg.project_id=? AND pg.enabled=1 AND g.archived=0",
            (project_id,),
        )
    }
    if not glossaries:
        return []
    ids = sorted(glossaries)
    entries = []
    for c in load_concepts(db, "glossary_id IN (%s) AND status='approved'" % marks(ids), ids, "ORDER BY id"):
        g = glossaries[c["glossary_id"]]
        entries.append(
            {
                "concept_id": c["id"],
                "glossary_id": g["id"],
                "scope_level": g["scope_level"],
                "glossary_priority": g["priority"],
                "category": c["category"],
                "dnt": bool(c["dnt"]),
                "priority": c["priority"],
                "notes": c["notes"],
                "max_length": c["max_length"],
                "length_unit": c["length_unit"],
                "forms": [
                    {
                        "id": f["id"],
                        "lang": f["lang"],
                        "text": f["text"],
                        "usage": f["usage"],
                        "match_mode": f["match_mode"],
                        "case_sensitive": bool(f["case_sensitive"]),
                        "reading": f["reading"],
                    }
                    for f in c["forms"]
                ],
            }
        )
    return entries


def snapshot_hash(entries):
    return sha256_text(canonical_json({"normalizer": NORMALIZER_VERSION, "entries": list(entries)}))


class MatcherCache:
    def __init__(self, size=8):
        self._size = size
        self._lock = threading.Lock()
        self._items = OrderedDict()

    def get(self, key):
        with self._lock:
            found = self._items.get(key)
            if found is not None:
                self._items.move_to_end(key)
            return found

    def put(self, key, matcher):
        with self._lock:
            self._items[key] = matcher
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)


MATCHERS = MatcherCache()


def auto_mapping(headers):
    folded = [(h or "").strip().casefold() for h in headers]
    mapping = {}
    for field, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            if alias.casefold() in folded:
                mapping[field] = folded.index(alias.casefold())
                break
    return mapping


def parse_mapping(spec, headers):
    """``"A=ja,B=en,C=category"`` or ``{"ja": "A"}`` -> field -> 0-based column."""
    if not spec:
        if headers is None:
            raise ValidationError("no column mapping and no header row to detect one from")
        mapping = auto_mapping(headers)
    else:
        if isinstance(spec, str):
            items = {}
            for part in spec.split(","):
                if not part.strip():
                    continue
                if "=" not in part:
                    raise ValidationError("bad mapping item %r; expected COLUMN=field" % part)
                col_ref, field_name = (x.strip() for x in part.split("=", 1))
                items[field_name] = col_ref
        else:
            items = dict(spec)
        mapping = {}
        for field, col in items.items():
            if field not in FIELD_ALIASES:
                raise ValidationError("unknown glossary field %r" % field)
            mapping[field] = resolve_column(col, headers)
    if "ja" not in mapping and "en" not in mapping:
        raise ValidationError("the mapping needs at least a ja or an en column")
    return mapping


def _cell(row, mapping, field):
    if field not in mapping:
        return None
    value = get_cell(row, mapping[field])
    return value.strip() if value and value.strip() else None


def row_forms(row, mapping):
    def many(field):
        value = _cell(row, mapping, field)
        return [v for v in LIST_SPLIT.split(value) if v] if value else []

    forms = []
    for lang in ("ja", "en"):
        for i, text in enumerate(many(lang)):
            forms.append(
                form_input(
                    {
                        "lang": lang,
                        "text": text,
                        "usage": "preferred" if i == 0 else "allowed",
                        "reading": _cell(row, mapping, "ja_reading") if lang == "ja" and i == 0 else None,
                    }
                )
            )
        for text in many(lang + "_allowed"):
            forms.append(form_input({"lang": lang, "text": text, "usage": "allowed"}))
        for text in many(lang + "_forbidden"):
            forms.append(form_input({"lang": lang, "text": text, "usage": "forbidden"}))
    seen, unique = set(), []
    for f in forms:  # keep the first (strongest) usage of each form
        key = (f["lang"], match_form(f["text"], f["lang"]))
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def identity(forms):
    for lang in ("ja", "en"):
        for f in forms:
            if f["lang"] == lang and f["usage"] == "preferred":
                return (lang, match_form(f["text"], lang))
    return None


def check_fields(category, status, max_length):
    if not CATEGORY.match(category or ""):
        raise ValidationError("invalid category %r" % category)
    if status not in CONCEPT_STATUSES:
        raise ValidationError("invalid status %r" % status)
    if max_length is not None and max_length < 0:
        raise ValidationError("the length limit must not be negative")


class TermbaseMixin:
    # ------------------------------------------------------------------ glossaries
    def create_glossary(self, name, *, scope="game", priority=0, description=None, project=None):
        name = (name or "").strip()
        if not name or len(name) > 200:
            raise ValidationError("glossary name must be 1–200 characters")
        level = parse_scope(scope)
        with self.db.write() as db:
            if db.scalar("SELECT id FROM glossaries WHERE name=?", (name,)) is not None:
                raise ValidationError("glossary %r already exists" % name)
            gid = db.insert(
                "glossaries",
                {
                    "name": name,
                    "scope_level": level,
                    "priority": priority,
                    "description": description,
                    "archived": False,
                    "created_at": utcnow(),
                },
            )
            project_id = None
            if project is not None:
                project_id = resolve_project(db, project)["id"]
                db.insert(
                    "project_glossaries", {"project_id": project_id, "glossary_id": gid, "enabled": True}
                )
            db.emit(
                self.actor, "glossary.created", "glossary", entity_id=gid, project_id=project_id,
                payload={"name": name, "scope_level": level},
            )  # fmt: skip
            return glossary_info(db, db.get("glossaries", gid))

    def link_glossary(self, project, glossary, *, enabled=True):
        with self.db.write() as db:
            proj = resolve_project(db, project)
            g = resolve_glossary(db, glossary)
            link = db.one(
                "project_glossaries",
                "SELECT * FROM project_glossaries WHERE project_id=? AND glossary_id=?",
                (proj["id"], g["id"]),
            )
            if link is None:
                db.insert(
                    "project_glossaries",
                    {"project_id": proj["id"], "glossary_id": g["id"], "enabled": enabled},
                )
            elif link["enabled"] == enabled:
                return
            else:
                db.execute(
                    "UPDATE project_glossaries SET enabled=? WHERE project_id=? AND glossary_id=?",
                    (int(enabled), proj["id"], g["id"]),
                )
            db.emit(
                self.actor, "glossary.linked", "glossary", entity_id=g["id"], project_id=proj["id"],
                payload={"enabled": enabled},
            )  # fmt: skip

    def list_glossaries(self, project=None, *, include_archived=False):
        with self.db.read() as db:
            sql, params = "SELECT g.* FROM glossaries g", []
            where = []
            if project is not None:
                sql += " JOIN project_glossaries pg ON pg.glossary_id=g.id"
                where.append("pg.project_id=? AND pg.enabled=1")
                params.append(resolve_project(db, project)["id"])
            if not include_archived:
                where.append("g.archived=0")
            if where:
                sql += " WHERE " + " AND ".join(where)
            rows = db.all("glossaries", sql + " ORDER BY g.scope_level, g.id", params)
            return [glossary_info(db, g) for g in rows]

    def project_glossary_links(self, project):
        """Every glossary with whether this project uses it."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            links = {
                r[0]: bool(r[1])
                for r in db.execute(
                    "SELECT glossary_id, enabled FROM project_glossaries WHERE project_id=?", (pid,)
                )
            }
            rows = db.all("glossaries", "SELECT * FROM glossaries WHERE archived=0 ORDER BY scope_level, id")
            out = []
            for g in rows:
                info = glossary_info(db, g)
                info["linked"] = links.get(g["id"], False)
                out.append(info)
            return out

    def get_glossary(self, ref):
        with self.db.read() as db:
            return glossary_info(db, resolve_glossary(db, ref))

    def default_glossary(self, project):
        """The project's own game-level glossary, created on first use."""
        with self.db.write() as db:
            proj = resolve_project(db, project)
            name = "%s terms" % proj["name"]
            existing = db.one("glossaries", "SELECT * FROM glossaries WHERE name=?", (name,))
            if existing is None:
                return self.create_glossary(name, scope="game", project=proj["id"])
            linked = db.scalar(
                "SELECT 1 FROM project_glossaries WHERE project_id=? AND glossary_id=?",
                (proj["id"], existing["id"]),
            )
            if not linked:
                self.link_glossary(proj["id"], existing["id"])
            return glossary_info(db, existing)

    # ------------------------------------------------------------------ concepts
    def add_concept(
        self,
        glossary,
        forms,
        *,
        category="general",
        pos=None,
        dnt=False,
        notes=None,
        max_length=None,
        length_unit=None,
        priority=0,
        status="approved",
        reason=None,
    ):
        parsed = [form_input(f) for f in forms]
        check_forms(parsed)
        check_fields(category, status, max_length)
        with self.db.write() as db:
            g = resolve_glossary(db, glossary)
            (ident,) = insert_concepts(
                db,
                g["id"],
                [
                    {
                        "forms": parsed,
                        "category": category,
                        "pos": pos,
                        "dnt": dnt,
                        "notes": notes,
                        "max_length": max_length,
                        "length_unit": length_unit,
                        "priority": priority,
                        "status": status,
                    }
                ],
                actor=self.actor,
                reason=reason,
            )
            concept = load_concept(db, ident)
            db.emit(
                self.actor, "concept.created", "concept", entity_id=ident,
                payload={"glossary_id": g["id"], "label": concept_label(concept)},
            )  # fmt: skip
            return concept

    def update_concept(
        self,
        concept_id,
        *,
        base_revision,
        forms=None,
        category=None,
        pos=None,
        dnt=None,
        notes=None,
        max_length=None,
        length_unit=None,
        priority=None,
        status=None,
        reason=None,
    ):
        parsed = None
        if forms is not None:
            parsed = [form_input(f) for f in forms]
            check_forms(parsed)
        with self.db.write() as db:
            c = load_concept(db, concept_id)
            if c["revision"] != base_revision:
                raise ConflictError(
                    "term %d changed (revision %d, the editor had %s)"
                    % (concept_id, c["revision"], base_revision),
                    current_revision=c["revision"],
                )
            before = concept_json(c)
            check_fields(
                category or c["category"],
                status or c["status"],
                max_length if max_length is not None else c["max_length"],
            )
            values = {}
            if category is not None:
                values["category"] = category
            if pos is not None:
                values["pos"] = pos or None
            if dnt is not None:
                values["dnt"] = bool(dnt)
            if notes is not None:
                values["notes"] = notes or None
            if max_length is not None:
                values["max_length"] = max_length or None
            if length_unit is not None:
                values["length_unit"] = length_unit or None
            if priority is not None:
                values["priority"] = priority
            if status is not None:
                values["status"] = status
            changed_forms = parsed is not None and _signature(_form_rows(parsed)) != _signature(c["forms"])
            after = {**c, **values}
            if changed_forms:
                after["forms"] = _form_rows(parsed)
            if concept_json(after) == before:
                return c
            revision = c["revision"] + 1
            db.update(
                "concepts",
                concept_id,
                {**values, "revision": revision, "updated_by": self.actor, "updated_at": utcnow()},
            )
            if changed_forms:
                _write_forms(db, concept_id, parsed)
            concept = load_concept(db, concept_id)
            db.insert(
                "term_changes",
                {
                    "concept_id": concept_id,
                    "revision": revision,
                    "before": before,
                    "after": concept_json(concept),
                    "actor": self.actor,
                    "reason": reason,
                    "at": utcnow(),
                },
            )
            db.emit(
                self.actor, "concept.updated", "concept", entity_id=concept_id,
                payload={"revision": revision, "label": concept_label(concept)},
            )  # fmt: skip
            return concept

    def set_concept_status(self, concept_id, status, *, base_revision, reason=None):
        return self.update_concept(concept_id, base_revision=base_revision, status=status, reason=reason)

    def delete_concepts(self, concept_ids, *, backup=True):
        """Permanently delete terms with their forms and change history. To stop using a term
        but keep its history, set it to ``deprecated`` instead. The database is backed up first
        unless ``backup`` is false."""
        ids = sorted({int(i) for i in concept_ids})
        if not ids:
            raise ValidationError("no terms given")
        with self.db.read() as db:
            found = load_concepts(db, "id IN (%s)" % marks(ids), ids)
            missing = sorted(set(ids) - {c["id"] for c in found})
            if missing:
                raise NotFoundError("term(s) not found: %s" % missing[:10])
            labels = [concept_label(c) for c in found]
        saved = self.db.backup("pre-delete").name if backup else None
        counts = {}
        with self.db.write() as db:
            purge_concepts(db, ids, counts)
            name = labels[0] if len(labels) == 1 else "%d terms" % len(labels)
            db.emit(
                self.actor, "concept.deleted", "concept", entity_id=ids[0] if len(ids) == 1 else None,
                payload={"ids": ids[:500], "labels": labels[:50], "count": len(ids), "backup": saved},
            )  # fmt: skip
        return report("concepts", ids[0] if len(ids) == 1 else None, name, counts, saved)

    def delete_glossary(self, glossary, *, backup=True):
        """Permanently delete a glossary with all its terms and their history, and unlink it from
        every project. The database is backed up first unless ``backup`` is false."""
        with self.db.read() as db:
            g = resolve_glossary(db, glossary)
        saved = self.db.backup("pre-delete").name if backup else None
        counts = {}
        with self.db.write() as db:
            purge_glossary(db, g["id"], counts)
            db.emit(
                self.actor, "glossary.deleted", "glossary", entity_id=g["id"],
                payload={"name": g["name"], "counts": dict(sorted(counts.items())), "backup": saved},
            )  # fmt: skip
        return report("glossary", g["id"], g["name"], counts, saved)

    def get_concept(self, concept_id):
        with self.db.read() as db:
            return load_concept(db, concept_id)

    def concept_history(self, concept_id):
        with self.db.read() as db:
            return db.all(
                "term_changes", "SELECT * FROM term_changes WHERE concept_id=? ORDER BY id", (concept_id,)
            )

    def search_terms(
        self,
        query="",
        *,
        lang=None,
        glossary=None,
        project=None,
        category=None,
        status=None,
        offset=0,
        limit=100,
    ):
        """Substring search over forms (match form), readings and notes."""
        limit = max(1, min(limit, 5000))
        with self.db.read() as db:
            where, params = [], []
            if glossary is not None:
                where.append("glossary_id=?")
                params.append(resolve_glossary(db, glossary)["id"])
            if project is not None:
                where.append(
                    "glossary_id IN (SELECT glossary_id FROM project_glossaries WHERE project_id=? AND enabled=1)"
                )
                params.append(resolve_project(db, project)["id"])
            if category:
                where.append("category=?")
                params.append(category)
            if status:
                where.append("status=?")
                params.append(status)
            query = (query or "").strip()
            if query:
                needles = sorted({match_form(query, "ja"), match_form(query, "en")})
                options = []
                for needle in needles:
                    pattern = "%" + escape_like(needle) + "%"
                    options.append("match_form LIKE ? ESCAPE '\\'")
                    options.append("reading LIKE ? ESCAPE '\\'")
                    params_forms = [pattern, pattern]
                    params.extend(params_forms)
                form_q = "SELECT concept_id FROM term_forms WHERE (%s)" % " OR ".join(options)
                if lang:
                    form_q += " AND lang=?"
                    params.append(lang)
                where.append("(id IN (%s) OR notes LIKE ? ESCAPE '\\')" % form_q)
                params.append("%" + escape_like(query) + "%")
            return load_concepts(
                db,
                " AND ".join(where) or "1",
                params,
                "ORDER BY id LIMIT %d OFFSET %d" % (limit, max(0, offset)),
            )

    def list_concepts(self, *, glossary=None, project=None, category=None, status=None, offset=0, limit=500):
        return self.search_terms(
            "",
            glossary=glossary,
            project=project,
            category=category,
            status=status,
            offset=offset,
            limit=limit,
        )

    def count_terms(self, *, project=None):
        with self.db.read() as db:
            if project is None:
                return int(db.scalar("SELECT count(*) FROM concepts WHERE status!='deprecated'") or 0)
            pid = resolve_project(db, project)["id"]
            return int(
                db.scalar(
                    "SELECT count(*) FROM concepts WHERE status!='deprecated' AND glossary_id IN"
                    " (SELECT glossary_id FROM project_glossaries WHERE project_id=? AND enabled=1)",
                    (pid,),
                )
                or 0
            )

    # ------------------------------------------------------------------ snapshots and matchers
    def snapshot(self, project):
        """Freeze the approved termbase a project sees; identical content reuses a snapshot."""
        with self.db.write() as db:
            proj = resolve_project(db, project)
            entries = snapshot_entries_for(db, proj["id"])
            digest = snapshot_hash(entries)
            existing = db.one(
                "glossary_snapshots",
                "SELECT * FROM glossary_snapshots WHERE project_id=? AND content_hash=?",
                (proj["id"], digest),
            )
            if existing is not None:
                return {**existing, "reused": True}
            ident = db.insert(
                "glossary_snapshots",
                {
                    "project_id": proj["id"],
                    "content_hash": digest,
                    "entry_count": len(entries),
                    "created_by": self.actor,
                    "created_at": utcnow(),
                },
            )
            db.executemany(
                "INSERT INTO snapshot_entries (snapshot_id, concept_id, entry) VALUES (?,?,?)",
                [(ident, e["concept_id"], canonical_json(e)) for e in entries],
            )
            db.emit(
                self.actor, "snapshot.created", "snapshot", entity_id=ident, project_id=proj["id"],
                payload={"content_hash": digest, "entries": len(entries)},
            )  # fmt: skip
            return {**db.get("glossary_snapshots", ident), "reused": False}

    def snapshot_entries(self, snapshot_id):
        with self.db.read() as db:
            rows = db.all(
                "snapshot_entries",
                "SELECT entry FROM snapshot_entries WHERE snapshot_id=? ORDER BY concept_id",
                (snapshot_id,),
            )
        return [ConceptEntry.from_dict(r["entry"]) for r in rows]

    def get_snapshot(self, snapshot_id):
        with self.db.read() as db:
            return db.get("glossary_snapshots", snapshot_id, "snapshot")

    def diff_snapshots(self, old_id, new_id):
        old = {e.concept_id: e for e in self.snapshot_entries(old_id)}
        new = {e.concept_id: e for e in self.snapshot_entries(new_id)}
        return {
            "added": sorted(set(new) - set(old)),
            "removed": sorted(set(old) - set(new)),
            "changed": sorted(k for k in set(old) & set(new) if old[k] != new[k]),
        }

    def matcher(self, project, snapshot_id=None):
        """A matcher for the project's current (or a given) snapshot, cached in-process."""
        with self.db.read() as db:
            proj = resolve_project(db, project)
            config = project_config(proj)
        snap = self.snapshot(proj["id"]) if snapshot_id is None else self.get_snapshot(snapshot_id)
        key = (
            str(self.db.path),
            snap["id"],
            snap["content_hash"] + canonical_json(config.normalization.to_dict()),
        )
        cached = MATCHERS.get(key)
        if cached is not None:
            return cached
        matcher = TermMatcher(self.snapshot_entries(snap["id"]), config.normalization.options())
        MATCHERS.put(key, matcher)
        return matcher

    def find_terms(self, project, text, lang, usages=("preferred", "allowed")):
        if lang not in ("ja", "en"):
            raise ValidationError("lang must be 'ja' or 'en'")
        matcher = self.matcher(project)
        out = []
        for h in matcher.find(text, lang, usages=usages):
            entry = matcher.concepts[h.concept_id]
            d = h.to_dict()
            ja, en = entry.preferred("ja"), entry.preferred("en")
            d["ja"] = ja.text if ja else None
            d["en"] = en.text if en else None
            out.append(d)
        return out

    # ------------------------------------------------------------------ import and export
    def import_term_rows(
        self,
        glossary,
        rows,
        mapping,
        *,
        on_existing="skip",
        status="approved",
        default_category="general",
        first_row=1,
    ):
        """Import rows already split into cells. Existing concepts are found by their preferred
        JA form, else EN form, inside the target glossary."""
        actor = self.actor
        created = updated = skipped = 0
        errors = []
        with self.db.write() as db:
            g = resolve_glossary(db, glossary)
            index = {}
            for c in load_concepts(db, "glossary_id=?", (g["id"],), "ORDER BY id"):
                key = identity(c["forms"])
                if key and key not in index:
                    index[key] = c
            for offset, row in enumerate(rows):
                row_no = first_row + offset
                if all(c is None or not str(c).strip() for c in row):
                    continue
                try:
                    with db.write():
                        forms = row_forms(row, mapping)
                        if not forms:
                            skipped += 1
                            continue
                        check_forms(forms)
                        category = (_cell(row, mapping, "category") or default_category).lower()
                        category = re.sub(r"[^a-z0-9_]+", "_", category).strip("_") or "general"
                        if not category[0].isalpha():
                            category = "c_" + category
                        dnt = (_cell(row, mapping, "dnt") or "").casefold() in TRUE
                        notes = _cell(row, mapping, "notes")
                        max_len_text = _cell(row, mapping, "max_length")
                        max_length = int(float(max_len_text)) if max_len_text else None
                        prio_text = _cell(row, mapping, "priority")
                        priority = int(float(prio_text)) if prio_text else 0
                        pos = _cell(row, mapping, "pos")
                        check_fields(category, status, max_length)
                        key = identity(forms)
                        existing = index.get(key) if key else None
                        if existing is not None and on_existing != "add":
                            if on_existing == "skip":
                                skipped += 1
                                continue
                            before = concept_json(existing)
                            values = {
                                "category": category,
                                "dnt": dnt,
                                "priority": priority,
                                "notes": notes or existing["notes"],
                                "max_length": max_length or existing["max_length"],
                                "pos": pos or existing["pos"],
                            }
                            after = {**existing, **values, "forms": _form_rows(forms)}
                            if concept_json(after) == before:
                                skipped += 1
                                continue
                            revision = existing["revision"] + 1
                            db.update(
                                "concepts",
                                existing["id"],
                                {**values, "revision": revision, "updated_by": actor, "updated_at": utcnow()},
                            )
                            _write_forms(db, existing["id"], forms)
                            fresh = load_concept(db, existing["id"])
                            db.insert(
                                "term_changes",
                                {
                                    "concept_id": existing["id"],
                                    "revision": revision,
                                    "before": before,
                                    "after": concept_json(fresh),
                                    "actor": actor,
                                    "reason": "import row %d" % row_no,
                                    "at": utcnow(),
                                },
                            )
                            index[key] = fresh
                            updated += 1
                            continue
                        (ident,) = insert_concepts(
                            db,
                            g["id"],
                            [
                                {
                                    "forms": forms,
                                    "category": category,
                                    "pos": pos,
                                    "dnt": dnt,
                                    "notes": notes,
                                    "max_length": max_length,
                                    "priority": priority,
                                    "status": status,
                                }
                            ],
                            actor=actor,
                            reason="import row %d" % row_no,
                        )
                        if key:
                            index[key] = load_concept(db, ident)
                        created += 1
                except (ValidationError, ValueError) as exc:
                    errors.append((row_no, str(exc).splitlines()[0][:300]))
            db.emit(
                actor, "termbase.imported", "glossary", entity_id=g["id"],
                payload={"created": created, "updated": updated, "skipped": skipped, "errors": len(errors)},
            )  # fmt: skip
        return {
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "errors": [{"row": r, "message": m} for r, m in errors],
        }

    def import_terms_file(
        self, glossary, path, *, mapping=None, sheet=None, header=True, on_existing="skip", status="approved"
    ):
        sheets, _encoding = read_table_file(Path(path))
        if not sheets:
            raise ValidationError("the file has no sheets")
        target = sheets[0]
        if sheet is not None:
            target = next((s for s in sheets if s.name == sheet), None)
            if target is None:
                raise ValidationError("sheet %r not found" % sheet)
        rows = target.rows
        headers = rows[0] if header and rows else None
        cols = parse_mapping(mapping, headers)
        body = rows[1:] if header else rows
        return self.import_term_rows(
            glossary, body, cols, on_existing=on_existing, status=status, first_row=2 if header else 1
        )

    def export_term_rows(self, glossary=None, *, project=None):
        concepts = []
        while True:
            page = self.list_concepts(glossary=glossary, project=project, offset=len(concepts), limit=5000)
            concepts.extend(page)
            if len(page) < 5000:
                break
        out = []
        for c in concepts:

            def forms(lang, usage, concept=c):
                return "; ".join(
                    f["text"] for f in concept["forms"] if f["lang"] == lang and f["usage"] == usage
                )

            ja = preferred(c, "ja")
            out.append(
                [
                    str(c["id"]), c["category"], forms("ja", "preferred"), (ja["reading"] or "") if ja else "",
                    forms("en", "preferred"), forms("ja", "allowed"), forms("en", "allowed"),
                    forms("ja", "forbidden"), forms("en", "forbidden"), "1" if c["dnt"] else "",
                    c["pos"] or "", str(c["max_length"] or ""), str(c["priority"]), c["status"], c["notes"] or "",
                ]
            )  # fmt: skip
        return EXPORT_HEADERS, out

    def export_terms_file(self, path, glossary=None, *, project=None):
        target = Path(path)
        headers, rows = self.export_term_rows(glossary, project=project)
        if target.suffix.lower() == ".xlsx":
            import openpyxl

            book = openpyxl.Workbook()
            sheet = book.active
            sheet.title = "termbase"
            sheet.append(headers)
            for r in rows:
                sheet.append(r)
            book.save(target)
        else:
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer, delimiter="\t" if target.suffix.lower() == ".tsv" else ",")
            writer.writerow(headers)
            writer.writerows(rows)
            target.write_bytes(buffer.getvalue().encode("utf-8-sig"))
        return len(rows)


def projects_for_concept(db, concept_id):
    """Ids of projects that use the glossary holding a concept."""
    c = db.get("concepts", concept_id)
    if c is None:
        return []
    return sorted(
        r[0]
        for r in db.execute(
            "SELECT project_id FROM project_glossaries WHERE glossary_id=?", (c["glossary_id"],)
        )
    )
