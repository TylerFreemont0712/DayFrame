"""Word alignment and the phrase table (D-138).

Align mode shows a line's source and target units with links between them. Links are proposed
on request (glossary hits, placeholders and numbers, saved phrase pairs, co-occurrence across the
project's approved lines); when the owner saves an alignment, its links become phrase pairs. The
phrase table is those pairs counted, so it is derived data and follows every saved alignment:
deleting or re-saving one changes it at once. It feeds the alternatives Chips mode offers and the
local AI's brief.
"""

from __future__ import annotations

from ..errors import ValidationError
from ..learn import align as A
from .common import project_config, resolve_project, segment_project
from .db import utcnow
from .translations import translation_of

# Approved line pairs read for co-occurrence; the newest are the ones that matter.
COOC_LINES = 3000
COOC = {}  # (database, project, source language) -> (watermark, Cooccurrence)


def _other(lang):
    return "en" if lang == "ja" else "ja"


class AlignmentMixin:
    def alignment(self, segment_id, target=None, *, fresh=False):
        """A line's units and links. A saved alignment is returned when the target is the one it
        was saved for (unless ``fresh``); otherwise links are proposed. ``target`` defaults to the
        stored translation (Align mode passes the text being typed)."""
        with self.db.read() as db:
            seg, project = segment_project(db, segment_id)
            t = translation_of(db, segment_id)
            saved = db.one("alignments", "SELECT * FROM alignments WHERE segment_id=?", (segment_id,))
        source, lang = seg["source_raw"], seg["source_lang"]
        target = (t["target"] if t else "") if target is None else target
        profiles = project_config(project).placeholders.profiles()
        result = {
            "segment_id": segment_id,
            "source": source,
            "target": target,
            "source_lang": lang,
            "target_lang": _other(lang),
            "source_units": [u.to_dict() for u in A.units(source, lang, profiles)],
            "target_units": [u.to_dict() for u in A.units(target, _other(lang), profiles)] if target else [],
            "saved": False,
            "stale": False,
            "has_saved": saved is not None,
        }
        if not target.strip():
            result["links"] = []
            return result
        if saved is not None and saved["target"] == target and not fresh:
            links = [A.Link.from_list(item) for item in saved["links"] or []]
            result.update(saved=True, links=[k.to_list() for k in A.check_links(source, target, links)])
            return result
        result["stale"] = saved is not None and saved["target"] != target
        links = A.propose(
            source, lang, target, _other(lang),
            terms=self.alignment_terms(project["id"], source, lang),
            phrases=self.phrase_lookup(project["id"], lang),
            stats=self.cooccurrence(project["id"], lang),
            profiles=profiles,
        )  # fmt: skip
        result["links"] = [k.to_list() for k in links]
        return result

    def alignment_terms(self, project_id, source, lang):
        """Glossary hits as (start, end, target forms with the preferred one first, forms not to use)."""
        matcher = self.matcher(project_id)
        if matcher is None:
            return []
        tgt = _other(lang)
        terms = []
        for hit in matcher.find(source, lang):
            concept = matcher.concepts[hit.concept_id]
            preferred = concept.target_text(tgt)
            forms = [preferred] if preferred else []
            forms += [f.text for f in concept.forms if f.lang == tgt and f.usage == "allowed"]
            avoid = [f.text for f in concept.forms if f.lang == tgt and f.usage == "forbidden"]
            if forms or avoid:
                terms.append((hit.start, hit.end, forms, avoid))
        return terms

    def save_alignment(self, segment_id, target, links):
        """Keep the owner's links for this target; their phrase pairs join the phrase table."""
        with self.db.write() as db:
            seg, project = segment_project(db, segment_id)
            source = seg["source_raw"]
            if not (target or "").strip():
                raise ValidationError("align a line that has a translation")
            parsed = []
            for item in links:
                try:
                    parsed.append(A.Link.from_list(item))
                except (TypeError, ValueError, IndexError) as exc:
                    raise ValidationError("a link is four character positions and how it was found") from exc
            kept = A.check_links(source, target, parsed)
            if len(kept) != len(parsed):
                raise ValidationError("links must fit the line and must not overlap")
            stored = [[*k.to_list()[:4], "owner" if k.how == "dice" else k.how] for k in kept]
            now = utcnow()
            current = db.one("alignments", "SELECT id FROM alignments WHERE segment_id=?", (segment_id,))
            values = {"target": target, "links": stored, "actor": self.actor, "updated_at": now}
            if current is None:
                ident = db.insert(
                    "alignments", {"segment_id": segment_id, "project_id": project["id"], **values}
                )
            else:
                ident = current["id"]
                db.update("alignments", ident, values)
                db.execute("DELETE FROM phrase_pairs WHERE alignment_id=?", (ident,))
            for s, t in A.phrase_pairs(source, target, kept):
                db.insert(
                    "phrase_pairs",
                    {
                        "alignment_id": ident, "project_id": project["id"], "source_lang": seg["source_lang"],
                        "source": s, "source_norm": A.norm(s), "target": t,
                    },
                )  # fmt: skip
            db.emit(
                self.actor, "alignment.saved", "segment", entity_id=segment_id, project_id=project["id"],
                payload={"links": len(stored)},
            )  # fmt: skip
        return self.alignment(segment_id, target)

    def clear_alignment(self, segment_id):
        with self.db.write() as db:
            seg, project = segment_project(db, segment_id)
            found = db.one("alignments", "SELECT id FROM alignments WHERE segment_id=?", (segment_id,))
            if found is None:
                return False
            db.execute("DELETE FROM phrase_pairs WHERE alignment_id=?", (found["id"],))
            db.execute("DELETE FROM alignments WHERE id=?", (found["id"],))
            db.emit(
                self.actor, "alignment.cleared", "segment", entity_id=segment_id, project_id=project["id"]
            )
        return True

    # ------------------------------------------------------------------ the phrase table
    def phrase_table(self, project, *, lang=None, search=None, limit=300):
        """Saved phrase pairs counted: source, target, how often, and when last saved."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            sql = (
                "SELECT p.source_lang, min(p.source) AS source, p.target, count(p.id) AS count,"
                " max(a.updated_at) AS last_seen FROM phrase_pairs p JOIN alignments a ON a.id=p.alignment_id"
                " WHERE p.project_id=?"
            )
            params = [pid]
            if lang:
                sql += " AND p.source_lang=?"
                params.append(lang)
            if search:
                sql += " AND (p.source LIKE ? OR p.target LIKE ?)"
                params += ["%" + search + "%"] * 2
            sql += (
                " GROUP BY p.source_lang, p.source_norm, p.target ORDER BY count DESC, last_seen DESC LIMIT ?"
            )
            params.append(max(1, min(int(limit), 5000)))
            return [dict(r) for r in db.execute(sql, params).fetchall()]

    def phrase_lookup(self, project_id, lang):
        """{normalized source phrase: [(target, count), ...]} for one source language."""
        with self.db.read() as db:
            rows = db.execute(
                "SELECT source_norm, target, count(id) FROM phrase_pairs WHERE project_id=? AND source_lang=?"
                " GROUP BY source_norm, target ORDER BY count(id) DESC",
                (project_id, lang),
            ).fetchall()
        found = {}
        for key, target, count in rows:
            found.setdefault(key, []).append((target, int(count)))
        return found

    def phrases_in(self, project_id, source, lang, limit=8):
        """Saved phrase pairs whose source phrase occurs in ``source``, most used first."""
        text = A.norm(source)
        found = [
            {"source": key, "target": target, "count": count}
            for key, targets in self.phrase_lookup(project_id, lang).items()
            if key and key in text
            for target, count in targets[:2]
        ]
        return sorted(found, key=lambda p: (-p["count"], -len(p["source"])))[:limit]

    def cooccurrence(self, project_id, lang):
        """Content-word counts over the project's approved lines, cached until one changes."""
        with self.db.read() as db:
            mark = db.execute(
                "SELECT count(t.id), max(t.updated_at) FROM translations t JOIN segments s ON s.id=t.segment_id"
                " JOIN documents d ON d.id=s.document_id WHERE d.project_id=? AND s.source_lang=?"
                " AND t.status='approved'",
                (project_id, lang),
            ).fetchone()
            key = (str(self.db.path), project_id, lang)
            cached = COOC.get(key)
            if cached is not None and cached[0] == tuple(mark):
                return cached[1]
            rows = db.execute(
                "SELECT s.source_raw, t.target FROM translations t JOIN segments s ON s.id=t.segment_id"
                " JOIN documents d ON d.id=s.document_id WHERE d.project_id=? AND s.source_lang=?"
                " AND t.status='approved' ORDER BY t.updated_at DESC LIMIT ?",
                (project_id, lang, COOC_LINES),
            ).fetchall()
        stats = A.cooccurrence(((r[0], r[1]) for r in rows), lang, _other(lang))
        COOC[key] = (tuple(mark), stats)
        return stats

    def alternatives(self, segment_id, start, end):
        """What else the source span ``start``–``end`` has been translated as: the glossary's
        preferred, allowed and forbidden forms and the phrase table's targets with counts."""
        with self.db.read() as db:
            seg, project = segment_project(db, segment_id)
        source, lang = seg["source_raw"], seg["source_lang"]
        tgt = _other(lang)
        found, seen = [], set()

        def add(text, why, usage="phrase", count=0):
            if text and (text.casefold(), usage) not in seen:
                seen.add((text.casefold(), usage))
                found.append({"text": text, "why": why, "usage": usage, "count": count})

        matcher = self.matcher(project["id"])
        if matcher is not None:
            for hit in matcher.find(source, lang):
                if hit.start < end and hit.end > start:
                    concept = matcher.concepts[hit.concept_id]
                    preferred = concept.target_text(tgt)
                    add(preferred, "glossary, preferred", "preferred")
                    for form in concept.forms:
                        if form.lang == tgt and form.usage in ("allowed", "forbidden"):
                            add(form.text, "glossary, " + form.usage, form.usage)
        key = A.norm(source[start:end])
        for target, count in self.phrase_lookup(project["id"], lang).get(key, []):
            add(target, "phrase table ×%d" % count, "phrase", count)
        return found
