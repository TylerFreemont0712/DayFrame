"""The starter library and reference corpora: shared knowledge every project can draw on.

Starter library (two kits, ``game`` and ``business``):

* glossary packs become one studio-level glossary each ("Starter: …"), linked to the project,
  below zero priority so the owner's own glossaries win a tie;
* memory packs become shared units (origin ``starter``) every project sees; without a context
  they fill as ``tm_exact_ctx`` (light review) rather than as an exact match;
* rule packs become pattern rules in the project, named "Starter: …", below the project's own.

Installing is idempotent and never brings back anything removed.

Reference corpora: openly licensed parallel text (TMX, or TSV/CSV with ``ja`` and ``en``
columns) becomes shared memory units with origin ``corpus:<name>``. They rank below the
owner's own units and carry the ``reference_tm`` confidence penalty. The Ministry of Justice's
Standard Legal Terms Dictionary becomes a glossary named ``Reference: …``. Retiring a corpus
retires its units and archives its glossary; nothing is deleted.
"""

from __future__ import annotations

import csv
import io
import re
from functools import cache
from pathlib import Path

from .. import starter
from ..config import ProjectConfig, sha256_text
from ..errors import NotFoundError, ValidationError
from ..pipeline.pattern import validate_rule
from ..text.normalize import match_form
from ..text.unicode_ranges import contains_japanese
from ..tm.index import REFERENCE_PREFIX
from ..values import SCOPE_LEVELS
from .common import resolve_project
from .db import utcnow
from .termbase import check_forms, form_input, insert_concepts, load_concepts
from .tmstore import add_units

STARTER_GLOSSARY = "Starter: common game terms"
DEFAULT_KITS = ("game",)
STARTER_GLOSSARY_PRIORITY = -10
STARTER_SCOPE = "studio"
TM_ORIGIN = "starter"
RULE_PREFIX = "Starter: "
RULE_PRIORITY_OFFSET = -100  # the project's own rules (priority 0 by default) run first
SETTING_KEY = "starter.installed"
# English forms made only of words match by lemma ("potions", "poisoned").
LEMMA_SAFE = re.compile(r"^[A-Za-z]+(?:[ '\-][A-Za-z]+)*$")

ORIGIN_PREFIX = REFERENCE_PREFIX
GLOSSARY_PREFIX = "Reference: "
GLOSSARY_PRIORITY = -20  # below everything else, the starter glossary included
CORPUS_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,30}$")
SPACES = re.compile(r"[ \t\r\n　]+")


# ------------------------------------------------------------------ starter helpers
def _term_forms(term):
    forms, seen = [], set()
    for lang, texts in (("ja", term.ja), ("en", term.en)):
        for i, text in enumerate(texts):
            key = (lang, match_form(text, lang))
            if key in seen:
                continue
            seen.add(key)
            lemma = lang == "en" and LEMMA_SAFE.match(text) is not None
            forms.append(
                form_input(
                    {
                        "lang": lang,
                        "text": text,
                        "usage": "preferred" if i == 0 else "allowed",
                        "match_mode": "lemma" if lemma else "exact",
                    }
                )
            )
    return forms


def glossary_name(info):
    return info.glossary or "Starter: %s" % info.title.lower()


@cache
def _pack_phrase_keys(pack_id):
    """(ja hash, en hash) per phrase, as ``add_unit`` computes them for shared units."""
    opts = ProjectConfig().normalization.options()
    return tuple(
        (sha256_text(match_form(p.ja, "ja", opts)), sha256_text(match_form(p.en, "en", opts)))
        for p in starter.phrases(pack_id)
    )


def _ja_keys(db, glossary_id, preferred_only=True):
    keys = set()
    for c in load_concepts(db, "glossary_id=?", (glossary_id,)):
        for f in c["forms"]:
            if f["lang"] == "ja" and (f["usage"] == "preferred" or not preferred_only):
                keys.add(match_form(f["text"], "ja"))
    return keys


def _phrase_keys(db):
    return {
        (r[0], r[1])
        for r in db.execute(
            "SELECT ja_hash, en_hash FROM tm_units WHERE origin=? AND project_id IS NULL", (TM_ORIGIN,)
        )
    }


def _rule_names(db, project_id):
    return {r[0] for r in db.execute("SELECT name FROM pattern_rules WHERE project_id=?", (project_id,))}


def _link(db, actor, project_id, glossary_id):
    """Link a glossary to a project unless a link exists. Returns whether it is (now) enabled."""
    link = db.one(
        "project_glossaries",
        "SELECT * FROM project_glossaries WHERE project_id=? AND glossary_id=?",
        (project_id, glossary_id),
    )
    if link is None:
        db.insert(
            "project_glossaries", {"project_id": project_id, "glossary_id": glossary_id, "enabled": True}
        )
        db.emit(
            actor,
            "glossary.linked",
            "glossary",
            entity_id=glossary_id,
            project_id=project_id,
            payload={"enabled": True},
        )
        return True
    return bool(link["enabled"])


# ------------------------------------------------------------------ corpus readers
def clean(text):
    """Trim a corpus sentence: the law texts indent with full-width spaces."""
    return SPACES.sub(" ", text).strip()


def check_corpus_name(name):
    name = (name or "").strip().lower()
    if not CORPUS_NAME.match(name):
        raise ValidationError(
            "a corpus name is 1–31 characters: lower-case letters, digits, '.', '_' or '-' (got %r)" % name
        )
    return name


def _usable(ja, en, max_chars):
    if not ja or not en or ja == en:
        return False
    if not contains_japanese(ja) or contains_japanese(en):
        return False
    return max_chars is None or len(ja) <= max_chars


def read_tmx(data, *, max_chars=None):
    """(pairs, rows read) of a TMX file (any ``xml:lang`` starting with ja / en)."""
    from lxml import etree

    pairs, rows = [], 0
    lang_attr = "{http://www.w3.org/XML/1998/namespace}lang"
    try:
        for _event, tu in etree.iterparse(
            io.BytesIO(data),
            events=("end",),
            tag="tu",
            resolve_entities=False,
            no_network=True,
            huge_tree=True,
        ):
            sides = {}
            for tuv in tu.iter("tuv"):
                lang = (tuv.get(lang_attr) or tuv.get("lang") or "").lower()[:2]
                seg = tuv.find("seg")
                if lang in ("ja", "en") and seg is not None and lang not in sides:
                    sides[lang] = clean("".join(seg.itertext()))
            rows += 1
            ja, en = sides.get("ja", ""), sides.get("en", "")
            if _usable(ja, en, max_chars):
                pairs.append((ja, en))
            tu.clear()
    except etree.XMLSyntaxError as exc:
        raise ValidationError("cannot read the TMX file: %s" % exc) from None
    return pairs, rows


def read_table(data, *, delimiter, max_chars=None):
    """Pairs from a TSV/CSV: columns named ``ja``/``en`` (or 日本語/英語), else the first two."""
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace")), delimiter=delimiter)
    header = next(reader, None)
    if header is None:
        return [], 0
    names = [h.strip().casefold() for h in header]
    ja_col = next((names.index(n) for n in ("ja", "japanese", "日本語", "jpn") if n in names), None)
    en_col = next((names.index(n) for n in ("en", "english", "英語", "eng") if n in names), None)
    first = []
    if ja_col is None or en_col is None:
        ja_col, en_col = 0, 1
        first = [header]  # no header row: the first row is data
    pairs, rows = [], 0
    for row in [*first, *reader]:
        if len(row) <= max(ja_col, en_col):
            continue
        rows += 1
        ja, en = clean(row[ja_col]), clean(row[en_col])
        if _usable(ja, en, max_chars):
            pairs.append((ja, en))
    return pairs, rows


def read_jlt_dictionary(data):
    """The Standard Legal Terms Dictionary CSV: one entry per headword, translation candidates
    in their numbered order. Returns ([{ja, reading, en, notes}], rows skipped)."""
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"))))
    if not rows or rows[0][:4] != ["用語", "読み", "訳語候補番号", "訳語候補"]:
        raise ValidationError(
            "this is not the Standard Legal Terms Dictionary CSV (expected the columns 用語, 読み, 訳語候補番号, 訳語候補)"
        )
    grouped = {}
    for row in rows[1:]:
        if len(row) >= 4 and row[0].strip() and row[3].strip():
            grouped.setdefault(row[0].strip(), []).append(row)
    entries, skipped = [], 0
    for head, items in grouped.items():
        if len(head) < 2 or any(c in head for c in "…○◯Ｘ＿_"):
            skipped += len(items)
            continue  # one-character words match everywhere; "…以上" is a pattern
        items.sort(key=lambda r: int(r[2]) if r[2].strip().isdigit() else 0)
        forms, notes = [], []
        for r in items:
            for alt in (clean(a) for a in r[3].split("/")):
                if alt and len(alt) <= 80 and "…" not in alt and alt not in forms:
                    forms.append(alt)
            use = r[4].strip() if len(r) > 4 else ""
            if use:
                notes.append("%s: %s" % (clean(r[3]), use))
            for extra in (r[8] if len(r) > 8 else "", r[9] if len(r) > 9 else ""):
                if extra.strip():
                    notes.append(extra.strip())
        if not forms:
            skipped += len(items)
            continue
        entries.append(
            {
                "ja": head,
                "reading": items[0][1].strip() or None,
                "en": tuple(forms),
                "notes": "\n".join(notes) or None,
            }
        )
    return entries, skipped


def _guess_format(path):
    suffix = path.suffix.lower()
    if suffix == ".tmx":
        return "tmx"
    if suffix == ".tsv":
        return "tsv"
    if suffix == ".csv":
        head = path.read_bytes()[:200].decode("utf-8-sig", errors="replace")
        return "jlt-dict" if head.startswith("用語,読み,訳語候補番号") else "csv"
    raise ValidationError("cannot tell the corpus format of %s" % path.name)


def corpus_files(path, fmt=None):
    """The files to read (a folder: every corpus file in it, sorted)."""
    path = Path(path)
    if path.is_dir():
        found = sorted(
            p for p in path.iterdir() if p.is_file() and p.suffix.lower() in (".tmx", ".tsv", ".csv")
        )
        if not found:
            raise ValidationError("no .tmx, .tsv or .csv files in %s" % path)
        return [(p, fmt or _guess_format(p)) for p in found]
    if not path.is_file():
        raise NotFoundError("file not found: %s" % path)
    return [(path, fmt or _guess_format(path))]


class LibraryMixin:
    # ------------------------------------------------------------------ starter library
    def starter_packs(self, project=None):
        """Every starter pack, with how much of it this database (and project) has."""
        with self.db.read() as db:
            proj = resolve_project(db, project) if project is not None else None
            glossaries = {}
            for info in starter.packs_of("glossary"):
                g = db.one("glossaries", "SELECT * FROM glossaries WHERE name=?", (glossary_name(info),))
                keys = _ja_keys(db, g["id"]) if g is not None else set()
                linked = None
                if proj is not None:
                    link = None
                    if g is not None:
                        link = db.one(
                            "project_glossaries",
                            "SELECT * FROM project_glossaries WHERE project_id=? AND glossary_id=?",
                            (proj["id"], g["id"]),
                        )
                    linked = bool(link is not None and link["enabled"] and not g["archived"])
                glossaries[info.id] = (keys, linked)
            phrase_keys = _phrase_keys(db)
            rule_names = _rule_names(db, proj["id"]) if proj is not None else set()
        out = []
        for info in starter.PACKS:
            linked = None
            if info.kind == "glossary":
                keys, linked = glossaries[info.id]
                present = sum(1 for t in starter.terms(info.id) if match_form(t.ja[0], "ja") in keys)
            elif info.kind == "tm":
                present = sum(1 for k in _pack_phrase_keys(info.id) if k in phrase_keys)
            else:
                present = sum(1 for r in starter.rules(info.id) if RULE_PREFIX + r.name in rule_names)
            entries = starter.entry_count(info.id)
            out.append(
                {
                    "id": info.id, "title": info.title, "kind": info.kind, "description": info.description,
                    "entries": entries, "present": present, "linked": linked, "kit": info.kit,
                    "installed": present >= entries and linked is not False,
                }
            )  # fmt: skip
        return out

    def install_starter(self, project=None, packs=None, *, kits=None):
        """Install ``packs``, or every pack of ``kits`` (default: the game kit). Without a project
        the rule packs are left out (they belong to a project)."""
        if packs is None:
            try:
                in_kits = starter.kit_packs(list(kits) if kits is not None else list(DEFAULT_KITS))
            except KeyError as exc:
                raise ValidationError("unknown starter kit %r" % exc.args[0]) from None
            chosen = [p for p in in_kits if project is not None or starter.pack(p).kind != "rules"]
        else:
            unknown = sorted(set(packs) - set(starter.PACK_IDS))
            if unknown:
                raise ValidationError("unknown starter pack(s): %s" % ", ".join(unknown))
            chosen = [p for p in starter.PACK_IDS if p in set(packs)]
        if not chosen:
            raise ValidationError("choose at least one starter pack")
        if project is None and any(starter.pack(p).kind == "rules" for p in chosen):
            raise ValidationError("pattern rules belong to a project: choose one")
        actor = self.actor
        notes, links = [], []
        totals = dict.fromkeys(
            (
                "terms_added",
                "terms_skipped",
                "phrases_added",
                "phrases_skipped",
                "rules_added",
                "rules_skipped",
            ),
            0,
        )
        glossary_id = None
        with self.db.write() as db:
            proj = resolve_project(db, project) if project is not None else None
            for pack_id in chosen:
                info = starter.pack(pack_id)
                if info.kind == "glossary":
                    gid, added, skipped, linked = self._install_terms(db, proj, notes, info)
                    glossary_id = gid if glossary_id is None else glossary_id
                    totals["terms_added"] += added
                    totals["terms_skipped"] += skipped
                    links.append(linked)
                elif info.kind == "tm":
                    known = _phrase_keys(db)
                    phrases = starter.phrases(pack_id)
                    pairs = [
                        (p.ja, p.en)
                        for p, key in zip(phrases, _pack_phrase_keys(pack_id), strict=True)
                        if key not in known
                    ]
                    added = add_units(
                        db,
                        project=None,
                        pairs=pairs,
                        context="",
                        origin=TM_ORIGIN,
                        orig_direction="ja>en",
                        actor=actor,
                    )
                    totals["phrases_added"] += added
                    totals["phrases_skipped"] += len(phrases) - added
                elif proj is not None:
                    added, skipped = self._install_rules(db, proj, pack_id)
                    totals["rules_added"] += added
                    totals["rules_skipped"] += skipped
            report = {
                "project_id": proj["id"] if proj else None,
                "packs": list(chosen),
                "glossary_id": glossary_id,
                "linked": bool(links) and all(links),
                **totals,
                "notes": notes,
            }
            report["added"] = totals["terms_added"] + totals["phrases_added"] + totals["rules_added"]
            value = db.setting(SETTING_KEY, {})
            value = dict(value) if isinstance(value, dict) else {}
            installed = dict(value.get("packs") or {})
            for pack_id in chosen:
                installed[pack_id] = starter.STARTER_VERSION
            value["packs"] = dict(sorted(installed.items()))
            db.set_setting(SETTING_KEY, value)
            db.emit(actor, "starter.installed", "workspace", project_id=report["project_id"], payload=report)
        return report

    def _install_terms(self, db, proj, notes, info):
        name = glossary_name(info)
        g = db.one("glossaries", "SELECT * FROM glossaries WHERE name=?", (name,))
        if g is None:
            gid = db.insert(
                "glossaries",
                {
                    "name": name,
                    "scope_level": SCOPE_LEVELS[STARTER_SCOPE],
                    "priority": STARTER_GLOSSARY_PRIORITY,
                    "description": "%s from the starter library. Your own glossaries win over it."
                    % info.title,
                    "archived": False,
                    "created_at": utcnow(),
                },
            )
            db.emit(
                self.actor, "glossary.created", "glossary", entity_id=gid, project_id=proj["id"] if proj else None,
                payload={"name": name, "scope_level": SCOPE_LEVELS[STARTER_SCOPE], "origin": "starter"},
            )  # fmt: skip
            g = db.get("glossaries", gid)
        terms = starter.terms(info.id)
        if g["archived"]:
            notes.append("The glossary %r is archived; left it as it is." % name)
            return g["id"], 0, len(terms), False
        existing = _ja_keys(db, g["id"])
        fresh = []
        for term in terms:
            key = match_form(term.ja[0], "ja")
            if key in existing:
                continue
            forms = _term_forms(term)
            check_forms(forms)
            fresh.append({"forms": forms, "category": term.category, "notes": term.notes})
            existing.add(key)
        insert_concepts(
            db, g["id"], fresh, actor=self.actor, reason="starter library v%d" % starter.STARTER_VERSION
        )
        added, skipped = len(fresh), len(terms) - len(fresh)
        if added:
            db.emit(
                self.actor, "termbase.imported", "glossary", entity_id=g["id"],
                payload={"created": added, "updated": 0, "skipped": skipped, "errors": 0, "origin": "starter"},
            )  # fmt: skip
        linked = False
        if proj is not None:
            linked = _link(db, self.actor, proj["id"], g["id"])
            if not linked:
                notes.append("The glossary %r is switched off for this project; left it off." % name)
        return g["id"], added, skipped, linked

    def _install_rules(self, db, proj, pack_id):
        names = _rule_names(db, proj["id"])
        added = skipped = 0
        for rule in starter.rules(pack_id):
            name = RULE_PREFIX + rule.name
            if name in names:
                skipped += 1
                continue
            slots = rule.slot_map()
            validate_rule(rule.source_regex, rule.target_template, slots)
            now = utcnow()
            ident = db.insert(
                "pattern_rules",
                {
                    "project_id": proj["id"], "name": name, "direction": rule.direction,
                    "source_regex": rule.source_regex, "target_template": rule.target_template, "slots": slots,
                    "priority": rule.priority + RULE_PRIORITY_OFFSET, "active": True, "notes": rule.notes,
                    "revision": 1, "created_by": self.actor, "updated_by": self.actor, "created_at": now, "updated_at": now,
                },
            )  # fmt: skip
            db.emit(
                self.actor, "rule.created", "rule", entity_id=ident, project_id=proj["id"],
                payload={"name": name, "origin": "starter"},
            )  # fmt: skip
            names.add(name)
            added += 1
        return added, skipped

    # ------------------------------------------------------------------ reference corpora
    def import_corpus(self, path, *, name, fmt=None, project=None, max_chars=None, limit=None, title=None):
        """Load a corpus file (or a folder of them). Re-importing adds only what is new."""
        name = check_corpus_name(name)
        files = corpus_files(path, fmt)
        kinds = {k for _p, k in files}
        if len(kinds) > 1:
            raise ValidationError("mixed corpus formats in one import: %s" % ", ".join(sorted(kinds)))
        kind = kinds.pop()
        if kind == "jlt-dict":
            return self._import_dictionary(files, name, project, title)
        pairs, rows = [], 0
        for file_path, file_kind in files:
            data = file_path.read_bytes()
            if file_kind == "tmx":
                got, read = read_tmx(data, max_chars=max_chars)
            else:
                got, read = read_table(
                    data, delimiter="\t" if file_kind == "tsv" else ",", max_chars=max_chars
                )
            pairs.extend(got)
            rows += read
        if limit is not None:
            pairs = pairs[:limit]
        with self.db.write() as db:
            proj = resolve_project(db, project) if project is not None else None
            added = add_units(
                db, project=proj, pairs=pairs, context="", origin=ORIGIN_PREFIX + name, orig_direction="ja>en",
                actor=self.actor,
            )  # fmt: skip
            db.emit(
                self.actor, "corpus.imported", "corpus", project_id=proj["id"] if proj else None,
                payload={"name": name, "format": kind, "files": [p.name for p, _ in files], "read": rows, "added": added},
            )  # fmt: skip
        return {
            "name": name, "format": kind, "files": [p.name for p, _ in files], "read": rows, "added": added,
            "skipped": rows - added, "glossary": None, "warnings": [],
        }  # fmt: skip

    def _import_dictionary(self, files, name, project, title):
        entries, skipped = [], 0
        for file_path, _kind in files:
            got, bad = read_jlt_dictionary(file_path.read_bytes())
            entries.extend(got)
            skipped += bad
        gname = GLOSSARY_PREFIX + (title or "Japanese legal terms (Ministry of Justice)")
        warnings = []
        with self.db.write() as db:
            proj = resolve_project(db, project) if project is not None else None
            g = db.one("glossaries", "SELECT * FROM glossaries WHERE name=?", (gname,))
            if g is None:
                gid = db.insert(
                    "glossaries",
                    {
                        "name": gname,
                        "scope_level": SCOPE_LEVELS["platform"],
                        "priority": GLOSSARY_PRIORITY,
                        "description": "Reference terms from the corpus %r. Link it to a project to use it; "
                        "your glossaries win." % name,
                        "archived": False,
                        "created_at": utcnow(),
                    },
                )
                db.emit(
                    self.actor, "glossary.created", "glossary", entity_id=gid,
                    payload={"name": gname, "scope_level": SCOPE_LEVELS["platform"], "origin": ORIGIN_PREFIX + name},
                )  # fmt: skip
                g = db.get("glossaries", gid)
            elif g["archived"]:
                raise ValidationError("the glossary %r is archived" % gname)
            existing = _ja_keys(db, g["id"], preferred_only=False)
            fresh = []
            for entry in entries:
                key = match_form(entry["ja"], "ja")
                if key in existing:
                    skipped += 1
                    continue
                forms = [form_input({"lang": "ja", "text": entry["ja"], "reading": entry["reading"]})]
                seen = {("ja", key)}
                for i, en in enumerate(entry["en"]):
                    en_key = ("en", match_form(en, "en"))
                    if en_key in seen:
                        continue
                    seen.add(en_key)
                    forms.append(
                        form_input(
                            {
                                "lang": "en",
                                "text": en,
                                "usage": "preferred" if i == 0 else "allowed",
                                "match_mode": "lemma" if LEMMA_SAFE.match(en) else "exact",
                            }
                        )
                    )
                try:
                    check_forms(forms)
                except ValidationError as exc:
                    warnings.append("%s: %s" % (entry["ja"], exc))
                    skipped += 1
                    continue
                fresh.append({"forms": forms, "category": "legal", "notes": entry["notes"]})
                existing.add(key)
            insert_concepts(db, g["id"], fresh, actor=self.actor, reason="corpus %s" % name)
            db.emit(
                self.actor, "termbase.imported", "glossary", entity_id=g["id"],
                payload={"created": len(fresh), "updated": 0, "skipped": skipped, "errors": 0, "origin": ORIGIN_PREFIX + name},
            )  # fmt: skip
            if proj is not None:
                _link(db, self.actor, proj["id"], g["id"])
        return {
            "name": name, "format": "jlt-dict", "files": [p.name for p, _ in files], "read": len(entries) + skipped,
            "added": len(fresh), "skipped": skipped, "glossary": gname, "warnings": warnings[:50],
        }  # fmt: skip

    def list_corpora(self):
        with self.db.read() as db:
            active = dict(
                db.execute(
                    "SELECT origin, count(id) FROM tm_units WHERE origin LIKE ? AND retired_seq IS NULL GROUP BY origin",
                    (ORIGIN_PREFIX + "%",),
                ).fetchall()
            )
            retired = dict(
                db.execute(
                    "SELECT origin, count(id) FROM tm_units WHERE origin LIKE ? AND retired_seq IS NOT NULL GROUP BY origin",
                    (ORIGIN_PREFIX + "%",),
                ).fetchall()
            )
            out = [
                {
                    "name": origin[len(ORIGIN_PREFIX) :],
                    "kind": "tm",
                    "active": int(active.get(origin, 0)),
                    "retired": int(retired.get(origin, 0)),
                    "detail": "translation memory",
                }
                for origin in sorted(set(active) | set(retired))
            ]
            for g in db.all(
                "glossaries",
                "SELECT * FROM glossaries WHERE name LIKE ? ORDER BY name",
                (GLOSSARY_PREFIX + "%",),
            ):
                count = int(db.scalar("SELECT count(id) FROM concepts WHERE glossary_id=?", (g["id"],)) or 0)
                out.append(
                    {
                        "name": g["name"],
                        "kind": "glossary",
                        "active": 0 if g["archived"] else count,
                        "retired": count if g["archived"] else 0,
                        "detail": "archived" if g["archived"] else "glossary",
                    }
                )
        return out

    def retire_corpus(self, name):
        """Retire a corpus's memory units (or archive a reference glossary, by its full name)."""
        with self.db.write() as db:
            if name.startswith(GLOSSARY_PREFIX):
                g = db.one("glossaries", "SELECT * FROM glossaries WHERE name=?", (name,))
                if g is None:
                    raise NotFoundError("no reference glossary named %r" % name)
                db.update("glossaries", g["id"], {"archived": True})
                db.emit(
                    self.actor,
                    "glossary.archived",
                    "glossary",
                    entity_id=g["id"],
                    payload={"name": name, "archived": True},
                )
                count = int(db.scalar("SELECT count(id) FROM concepts WHERE glossary_id=?", (g["id"],)) or 0)
                return {"name": name, "kind": "glossary", "active": 0, "retired": count, "detail": "archived"}
            origin = ORIGIN_PREFIX + check_corpus_name(name)
            n = int(
                db.scalar("SELECT count(id) FROM tm_units WHERE origin=? AND retired_seq IS NULL", (origin,))
                or 0
            )
            if not n:
                raise NotFoundError("no active corpus named %r" % name)
            event = db.emit(self.actor, "corpus.retired", "corpus", payload={"name": name, "units": n})
            db.execute(
                "UPDATE tm_units SET retired_seq=? WHERE origin=? AND retired_seq IS NULL", (event, origin)
            )
            total = int(db.scalar("SELECT count(id) FROM tm_units WHERE origin=?", (origin,)) or 0)
            return {"name": name, "kind": "tm", "active": 0, "retired": total, "detail": "retired"}
