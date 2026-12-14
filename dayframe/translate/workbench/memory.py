"""Translation memory: lookups, search, concordance, manual units, retire/delete and TMX.

Units are bilingual (ja_text, en_text), so either side can be the source. Approved lines feed
the memory (translations.py); reference corpora are global units whose origin starts with
``corpus:``. Indexes are cached per database, project, language and TM version.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

from ..config import sha256_text
from ..errors import NotFoundError, ValidationError
from ..text.normalize import match_form
from .common import chunks, escape_like, marks, project_config, resolve_project
from .tmstore import CACHE, add_unit, current_watermark, load_index, mark_tm_changed, tm_version


class MemoryMixin:
    def tm_index(self, project, source_lang, *, watermark=None):
        """The TM as seen from ``source_lang`` (current state, cached, or at a watermark)."""
        with self.db.read() as db:
            proj = resolve_project(db, project)
            corpora = project_config(proj).tm.use_corpora
            if watermark is not None:
                return load_index(db, proj["id"], source_lang, watermark, include_corpora=corpora)
            version = tm_version(db)
            key = (str(self.db.path), proj["id"], source_lang, version, corpora)
            cached = CACHE.get(key)
            if cached is not None:
                return cached
            index = load_index(db, proj["id"], source_lang, current_watermark(db), include_corpora=corpora)
        CACHE.put(key, index)
        return index

    def tm_lookup(self, project, text, lang, *, context_key="", limit=5, threshold=None):
        """Exact and fuzzy matches for a text."""
        if lang not in ("ja", "en"):
            raise ValidationError("lang must be 'ja' or 'en'")
        with self.db.read() as db:
            proj = resolve_project(db, project)
        config = project_config(proj)
        norm = match_form(text, lang, config.normalization.options())
        index = self.tm_index(proj["id"], lang)
        exact = index.exact(sha256_text(norm), context_key)
        fuzzy = index.fuzzy(
            norm,
            context_key,
            threshold=threshold if threshold is not None else config.tm.fuzzy_threshold,
            limit=limit,
        )
        seen = {m.entry.id for m in exact}
        return (exact + [m for m in fuzzy if m.entry.id not in seen])[:limit]

    def tm_search(
        self, query="", *, lang=None, project=None, include_retired=False, origin=None, offset=0, limit=100
    ):
        limit = max(1, min(limit, 2000))
        with self.db.read() as db:
            where, params = [], []
            if project is not None:
                where.append("(project_id=? OR project_id IS NULL)")
                params.append(resolve_project(db, project)["id"])
            if not include_retired:
                where.append("retired_seq IS NULL")
            if origin == "reference":
                where.append("origin LIKE 'corpus:%'")
            elif origin == "work":
                where.append("origin NOT LIKE 'corpus:%'")
            elif origin:
                where.append("origin=?")
                params.append(origin)
            query = (query or "").strip()
            if query:
                pattern = "%" + escape_like(query) + "%"
                options = []
                if lang in (None, "ja"):
                    options.append("ja_text LIKE ? ESCAPE '\\'")
                    params.append(pattern)
                if lang in (None, "en"):
                    options.append("en_text LIKE ? ESCAPE '\\'")
                    params.append(pattern)
                where.append("(%s)" % " OR ".join(options))
            sql = "SELECT * FROM tm_units"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY id DESC LIMIT %d OFFSET %d" % (limit, max(0, offset))
            return db.all("tm_units", sql, params)

    def tm_count(self, project=None, *, reference=None):
        with self.db.read() as db:
            sql, params = "SELECT count(*) FROM tm_units WHERE retired_seq IS NULL", []
            if project is not None:
                sql += " AND (project_id=? OR project_id IS NULL)"
                params.append(resolve_project(db, project)["id"])
            if reference is True:
                sql += " AND origin LIKE 'corpus:%'"
            elif reference is False:
                sql += " AND origin NOT LIKE 'corpus:%'"
            return int(db.scalar(sql, params) or 0)

    def tm_origins(self):
        """Active unit counts per origin (work, starter, each corpus)."""
        with self.db.read() as db:
            return dict(
                db.execute(
                    "SELECT origin, count(*) FROM tm_units WHERE retired_seq IS NULL GROUP BY origin ORDER BY origin"
                ).fetchall()
            )

    def concordance(self, project, text, lang, *, limit=50):
        """Where a word or phrase appears in approved work (either side)."""
        text = (text or "").strip()
        if not text:
            return []
        pattern = "%" + escape_like(text) + "%"
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            rows = db.execute(
                "SELECT s.id, s.string_key, s.source_raw, s.source_lang, t.target FROM segments s"
                " JOIN documents d ON d.id=s.document_id JOIN translations t ON t.segment_id=s.id"
                " WHERE d.project_id=? AND t.status='approved' AND s.archived=0 AND"
                " ((s.source_lang=? AND s.source_raw LIKE ? ESCAPE '\\') OR"
                " (s.source_lang!=? AND t.target LIKE ? ESCAPE '\\')) ORDER BY s.id LIMIT ?",
                (pid, lang, pattern, lang, pattern, limit),
            ).fetchall()
        return [
            {"segment_id": r[0], "key": r[1], "source": r[2], "source_lang": r[3], "target": r[4]}
            for r in rows
        ]

    def tm_add(self, project, ja_text, en_text, *, context_key="", origin="manual"):
        if not (ja_text or "").strip() or not (en_text or "").strip():
            raise ValidationError("both sides of a memory unit must be filled in")
        with self.db.write() as db:
            proj = resolve_project(db, project) if project is not None else None
            ident = add_unit(
                db, project=proj, ja_text=ja_text, en_text=en_text, context=context_key, origin=origin,
                orig_direction="ja>en", actor=self.actor,
            )  # fmt: skip
            return db.get("tm_units", ident) if ident else None

    def tm_retire(self, unit_id, *, reason=None):
        with self.db.write() as db:
            unit = db.get("tm_units", unit_id)
            if unit is None:
                raise NotFoundError("memory unit not found: %s" % unit_id)
            if unit["retired_seq"] is None:
                event = db.emit(
                    self.actor, "tm.unit_retired", "tm_unit", entity_id=unit_id, project_id=unit["project_id"],
                    payload={"reason": reason},
                )  # fmt: skip
                db.update("tm_units", unit_id, {"retired_seq": event})
            return db.get("tm_units", unit_id)

    def tm_delete(self, unit_ids, *, backup=True):
        """Permanently delete memory units (retire one to keep it but stop using it). The
        database is backed up first unless ``backup`` is false. Returns the count."""
        ids = sorted({int(i) for i in unit_ids})
        if not ids:
            return 0
        if backup:
            self.db.backup("pre-delete")
        removed = 0
        with self.db.write() as db:
            projects = set()
            for chunk in chunks(ids):
                projects.update(
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT project_id FROM tm_units WHERE id IN (%s)" % marks(chunk), chunk
                    )
                    if r[0] is not None
                )
                removed += db.execute("DELETE FROM tm_units WHERE id IN (%s)" % marks(chunk), chunk).rowcount
            if removed:
                projects = sorted(projects)
                db.emit(
                    self.actor, "tm.units_deleted", "tm_unit",
                    project_id=projects[0] if len(projects) == 1 else None,
                    payload={"count": removed, "ids": ids[:500]},
                )  # fmt: skip
                mark_tm_changed(db)
        return removed

    def export_tmx(self, path, project=None):
        units = []
        while True:
            more = self.tm_search("", project=project, offset=len(units), limit=2000)
            if not more:
                break
            units.extend(more)
        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<tmx version="1.4"><header creationtool="DayFrame" creationtoolversion="1" segtype="sentence"'
            ' o-tmf="dayframe" adminlang="en" srclang="ja" datatype="plaintext"/><body>',
        ]
        for u in sorted(units, key=lambda x: x["id"]):
            ctx = '<prop type="x-context">%s</prop>' % escape(u["context_key"]) if u["context_key"] else ""
            lines.append(
                '<tu tuid="%d">%s<tuv xml:lang="ja"><seg>%s</seg></tuv><tuv xml:lang="en"><seg>%s</seg></tuv></tu>'
                % (u["id"], ctx, escape(u["ja_text"]), escape(u["en_text"]))
            )
        lines.append("</body></tmx>")
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return len(units)

    def import_tmx(self, path, project=None):
        from lxml import etree

        try:
            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
            root = etree.parse(str(path), parser).getroot()
        except (etree.XMLSyntaxError, OSError) as exc:
            raise ValidationError("this is not a readable TMX file: %s" % exc) from None
        xml_lang = "{http://www.w3.org/XML/1998/namespace}lang"
        pairs = []
        for tu in root.iter("tu"):
            sides = {}
            for tuv in tu.iter("tuv"):
                lang = (tuv.get(xml_lang) or tuv.get("lang") or "").lower()[:2]
                seg = tuv.find("seg")
                if seg is not None and lang in ("ja", "en"):
                    sides[lang] = "".join(seg.itertext())
            ctx = ""
            for prop in tu.iter("prop"):
                if prop.get("type") == "x-context" and prop.text:
                    ctx = prop.text
            if sides.get("ja", "").strip() and sides.get("en", "").strip():
                pairs.append((sides["ja"], sides["en"], ctx))
        added = 0
        with self.db.write() as db:
            proj = resolve_project(db, project) if project is not None else None
            for ja, en, ctx in pairs:
                if add_unit(
                    db, project=proj, ja_text=ja, en_text=en, context=ctx, origin="tmx", orig_direction="ja>en",
                    actor=self.actor,
                ):  # fmt: skip
                    added += 1
        return added
