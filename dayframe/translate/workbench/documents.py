"""Documents and their lines: manual creation, file import with a re-import diff, pairing with an
existing translation, previews, stored versions and export.

Every import stores the file's bytes as a document version, so export always writes into the
exact file that was read. A re-import matches lines by key: changed sources are flagged and
their translations marked stale, missing lines are archived (never deleted), returning lines
are restored.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ..config import CONTEXT_CLASSES, sha256_text
from ..context.classify import classify_context
from ..errors import NotFoundError, ValidationError
from ..formats import ocrfmt
from ..formats.base import EXPORT_SUFFIX, FormatProfile
from ..formats.registry import extract_document, planned_reader, render_document
from ..pairing import SHARED_ORIGIN, pair_blocks
from ..pipeline.chain import hybrid_text
from ..pipeline.confidence import is_ai_origin
from ..text.length import LengthUnit
from ..text.normalize import match_form
from .common import LANG_NAMES, clean_due_date, determine_source_lang, project_config, resolve_project
from .db import utcnow
from .purge import purge_document, report
from .tmstore import add_units, mark_tm_changed
from .translations import translation_of, write_translation

IMPORTER = "system:importer"


def as_profile(profile):
    """A FormatProfile from a dict (unknown keys, such as a stored outline, are dropped)."""
    if profile is None or isinstance(profile, FormatProfile):
        return profile
    known = set(FormatProfile.field_names())
    return FormatProfile.from_dict({k: v for k, v in profile.items() if k in known})


def paired_with(profile):
    pair = (profile or {}).get("paired_with")
    return str(pair.get("file")) if isinstance(pair, dict) and pair.get("file") else None


def document_info(db, doc):
    info = dict(doc)
    info["segment_count"] = int(
        db.scalar("SELECT count(*) FROM segments WHERE document_id=? AND archived=0", (doc["id"],)) or 0
    )
    info["paired_with"] = paired_with(doc["profile"])
    info["current_version"] = doc["current_version"] or 0
    return info


def _classify(config, *, key, text, lang, explicit_class, explicit_speaker, file_name, sheet_name):
    return classify_context(
        key=key,
        text=text,
        lang=lang,
        key_patterns=config.context.key_patterns,
        explicit_class=explicit_class,
        explicit_speaker=explicit_speaker,
        file_name=file_name,
        sheet_name=sheet_name,
    ).to_dict()


def _context_values(current_json, ctx, extra):
    """The segment columns a classification sets, with the merged context JSON."""
    context = dict(current_json or {})
    for key in ("scene", "term_category"):
        if ctx.get(key):
            context[key] = ctx[key]
    for key, value in extra.items():
        if value is None:
            context.pop(key, None)
        else:
            context[key] = value
    return {
        "context_class": ctx["context_class"],
        "context_confidence": ctx["confidence"],
        "context_reasons": list(ctx["reasons"]),
        "speaker": ctx["speaker"],
        "context_json": context,
    }


def _extract(data, filename, profile, direction):
    if direction in ("ja>en", "en>ja"):
        return extract_document(data, filename, profile, direction[:2])
    result = extract_document(data, filename, profile, "ja")
    if result.segments:
        return result
    return extract_document(data, filename, profile, "en")


class DocumentsMixin:
    def create_document(
        self, project, name, *, format="manual", source_path=None, encoding=None, sha256=None
    ):
        name = (name or "").strip()
        if not name:
            raise ValidationError("a document needs a name")
        with self.db.write() as db:
            proj = resolve_project(db, project)
            if (
                db.scalar("SELECT id FROM documents WHERE project_id=? AND name=?", (proj["id"], name))
                is not None
            ):
                raise ValidationError("document %r already exists in %r" % (name, proj["name"]))
            ident = db.insert(
                "documents",
                {
                    "project_id": proj["id"],
                    "name": name,
                    "format": format,
                    "source_path": source_path,
                    "encoding": encoding,
                    "sha256": sha256,
                    "archived": False,
                    "created_at": utcnow(),
                    "current_version": 0,
                },
            )
            db.emit(
                self.actor, "document.created", "document", entity_id=ident, project_id=proj["id"],
                payload={"name": name, "format": format},
            )  # fmt: skip
            return document_info(db, db.get("documents", ident))

    def list_documents(self, project, *, include_archived=False):
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            sql = "SELECT * FROM documents WHERE project_id=?"
            if not include_archived:
                sql += " AND archived=0"
            return [document_info(db, d) for d in db.all("documents", sql + " ORDER BY id", (pid,))]

    def get_document(self, document_id):
        with self.db.read() as db:
            return document_info(db, db.get("documents", document_id, "document"))

    def set_document_archived(self, document_id, archived=True):
        with self.db.write() as db:
            doc = db.get("documents", document_id, "document")
            if doc["archived"] != archived:
                db.update("documents", document_id, {"archived": archived})
                db.emit(
                    self.actor, "document.archived" if archived else "document.restored", "document",
                    entity_id=document_id, project_id=doc["project_id"],
                )  # fmt: skip
            return document_info(db, db.get("documents", document_id))

    def update_document(self, document_id, *, name=None, due_date=None, note=None):
        """Rename a document or set its due date or note (None keeps, "" clears). Renaming
        changes which file name a later re-import matches."""
        with self.db.write() as db:
            doc = db.get("documents", document_id, "document")
            changes = {}
            if name is not None:
                new_name = name.strip()
                if not new_name or len(new_name) > 500:
                    raise ValidationError("document name must be 1–500 characters")
                if new_name != doc["name"]:
                    if db.scalar(
                        "SELECT id FROM documents WHERE project_id=? AND name=? AND id!=?",
                        (doc["project_id"], new_name, document_id),
                    ):
                        raise ValidationError("document %r already exists" % new_name)
                    changes["name"] = new_name
            if due_date is not None:
                changes["due_date"] = clean_due_date(due_date)
            if note is not None:
                changes["note"] = note.strip() or None
            changes = {k: v for k, v in changes.items() if doc[k] != v}
            if changes:
                db.update("documents", document_id, changes)
                db.emit(
                    self.actor, "document.updated", "document", entity_id=document_id,
                    project_id=doc["project_id"], payload=changes,
                )  # fmt: skip
            return document_info(db, db.get("documents", document_id))

    def delete_document(self, document_id, *, forget_learning=True, backup=True):
        """Permanently delete a document with its lines, translations and their history, flags,
        questions and proposals. ``forget_learning`` also deletes the memory units learned from
        its approved lines. The database is backed up first unless ``backup`` is false."""
        with self.db.read() as db:
            doc = db.get("documents", document_id, "document")
        saved = self.db.backup("pre-delete").name if backup else None
        counts = {}
        with self.db.write() as db:
            purge_document(db, document_id, forget_tm=forget_learning, counts=counts)
            db.emit(
                self.actor, "document.deleted", "document", entity_id=document_id, project_id=doc["project_id"],
                payload={
                    "name": doc["name"], "counts": dict(sorted(counts.items())),
                    "forget_learning": forget_learning, "backup": saved,
                },
            )  # fmt: skip
            if counts.get("tm_units"):
                mark_tm_changed(db)
        return report("document", document_id, doc["name"], counts, saved)

    # ------------------------------------------------------------------ lines
    def add_segments(self, document_id, items):
        """Add lines by hand. Each item: key, source, and optional source_lang, context (dict),
        max_length and length_unit."""
        keys = [item["key"] for item in items]
        if any(not k or len(k) > 500 for k in keys):
            raise ValidationError("every line needs a key of 1–500 characters")
        if len(set(keys)) != len(keys):
            raise ValidationError("the same key appears twice")
        with self.db.write() as db:
            doc = db.get("documents", document_id, "document")
            project = db.get("projects", doc["project_id"])
            config = project_config(project)
            taken = {
                r[0]
                for r in db.execute(
                    "SELECT string_key FROM segments WHERE document_id=? AND string_key IN (%s)"
                    % ",".join("?" * len(keys)),
                    (document_id, *keys),
                )
            } if keys else set()  # fmt: skip
            if taken:
                raise ValidationError("these keys already exist: %s" % ", ".join(sorted(taken)[:5]))
            ordinal = int(
                db.scalar(
                    "SELECT coalesce(max(ordinal), 0) FROM segments WHERE document_id=?", (document_id,)
                )
            )
            opts = config.normalization.options()
            created = []
            for item in items:
                source = item["source"]
                context = dict(item.get("context") or {})
                lang = determine_source_lang(project["direction"], source, item.get("source_lang"))
                unit = LengthUnit(item["length_unit"]).value if item.get("length_unit") else None
                max_length = item.get("max_length")
                if max_length is not None and max_length < 0:
                    raise ValidationError("negative length limit for key %r" % item["key"])
                ordinal += 1
                ctx = _classify(
                    config, key=item["key"], text=source, lang=lang, explicit_class=context.get("class"),
                    explicit_speaker=context.get("speaker"), file_name=doc["name"], sheet_name=None,
                )  # fmt: skip
                values = _context_values(context, ctx, {})
                if max_length is None and ctx.get("max_length"):
                    max_length, unit = ctx["max_length"], ctx.get("length_unit")
                created.append(
                    db.insert(
                        "segments",
                        {
                            "document_id": document_id,
                            "string_key": item["key"],
                            "ordinal": ordinal,
                            "source_lang": lang,
                            "source_raw": source,
                            "source_match": match_form(source, lang, opts),
                            "source_hash": sha256_text(source),
                            "max_length": max_length,
                            "length_unit": unit,
                            "archived": False,
                            "created_at": utcnow(),
                            **values,
                        },
                    )
                )
            if created:
                db.emit(
                    self.actor, "segments.added", "document", entity_id=document_id, project_id=project["id"],
                    payload={"count": len(created), "first_id": created[0], "last_id": created[-1]},
                )  # fmt: skip
            return [db.get("segments", i) for i in created]

    def list_segments(self, document_id, *, offset=0, limit=500, include_archived=False):
        limit = max(1, min(limit, 5000))
        with self.db.read() as db:
            sql = "SELECT * FROM segments WHERE document_id=?"
            if not include_archived:
                sql += " AND archived=0"
            return db.all(
                "segments",
                sql + " ORDER BY ordinal, id LIMIT ? OFFSET ?",
                (document_id, limit, max(0, offset)),
            )

    def get_segment(self, segment_id):
        with self.db.read() as db:
            return db.get("segments", segment_id, "line")

    def neighbours(self, segment_id, before=2, after=2):
        """The lines around one line in its document (for context and previews)."""
        with self.db.read() as db:
            seg = db.get("segments", segment_id, "line")
            sql = (
                "SELECT s.*, t.target AS target, t.status AS status FROM segments s"
                " LEFT JOIN translations t ON t.segment_id=s.id WHERE s.document_id=? AND s.archived=0"
            )
            prev = db.all(
                "segments", sql + " AND s.ordinal<? ORDER BY s.ordinal DESC, s.id DESC LIMIT ?",
                (seg["document_id"], seg["ordinal"], before),
            )  # fmt: skip
            nxt = db.all(
                "segments", sql + " AND s.ordinal>? ORDER BY s.ordinal, s.id LIMIT ?",
                (seg["document_id"], seg["ordinal"], after),
            )  # fmt: skip
        return list(reversed(prev)), nxt

    def set_context(self, segment_id, *, context_class=None, speaker=None, note=None, resolved=None):
        """Manual context: class, speaker, a translator note, or "context resolved"."""
        if context_class is not None and context_class not in CONTEXT_CLASSES:
            raise ValidationError("unknown context class %r" % context_class)
        with self.db.write() as db:
            seg = db.get("segments", segment_id, "line")
            doc = db.get("documents", seg["document_id"])
            changes, values = {}, {}
            if context_class is not None and context_class != seg["context_class"]:
                values.update(
                    context_class=context_class,
                    context_confidence=100,
                    context_reasons=[*(seg["context_reasons"] or []), "set manually"],
                )
                changes["context_class"] = context_class
            if speaker is not None and (speaker or None) != seg["speaker"]:
                values["speaker"] = speaker or None
                changes["speaker"] = speaker
            context = dict(seg["context_json"] or {})
            if note is not None and note != context.get("note"):
                context["note"] = note
                changes["note"] = note
            if resolved is not None and bool(context.get("resolved")) != resolved:
                context["resolved"] = resolved
                changes["resolved"] = resolved
            if changes:
                values["context_json"] = context
                db.update("segments", segment_id, values)
                db.emit(
                    self.actor, "segment.context", "segment", entity_id=segment_id, project_id=doc["project_id"],
                    payload=changes,
                )  # fmt: skip
            return db.get("segments", segment_id)

    # ------------------------------------------------------------------ import
    def import_file(self, project, path, *, name=None, profile=None, progress=None):
        file_path = Path(path)
        if not file_path.is_file():
            raise NotFoundError("file not found: %s" % file_path)
        return self.import_bytes(
            project, file_path.read_bytes(), file_path.name, name=name, profile=profile,
            source_path=str(file_path), progress=progress,
        )  # fmt: skip

    def import_bytes(
        self, project, data, filename, *, name=None, profile=None, source_path=None, progress=None
    ):
        """Import or re-import a file. ``progress`` receives page-by-page messages from a slow
        reader (OCR), on the calling thread."""
        profile = as_profile(profile)
        doc_name = (name or filename).strip()
        digest = hashlib.sha256(data).hexdigest()
        with self.db.read() as db:
            proj = resolve_project(db, project)
            existing = db.one(
                "documents", "SELECT * FROM documents WHERE project_id=? AND name=?", (proj["id"], doc_name)
            )
            prior = dict(existing["profile"]) if existing and existing["profile"] else None
            if existing is not None and existing["sha256"] == digest and profile is None:
                info = document_info(db, existing)
                return {
                    "document": info, "version": info["current_version"], "format": existing["format"],
                    "encoding": existing["encoding"], "added": 0, "changed": 0, "removed": 0,
                    "unchanged": info["segment_count"], "restored": 0, "targets_imported": 0,
                    "warnings": [], "unchanged_file": True, "columns": {},
                }  # fmt: skip
        if profile is None and prior is not None:
            profile = as_profile(prior)
        if (
            prior is not None
            and "layout_version" not in prior
            and prior.get("format") == "docx"
            and profile is not None
            and profile.layout_version is None
        ):
            # Imported before sentence segmentation: keep reading it the same way, so its lines
            # keep their keys and translations.
            profile = profile.replace(layout_version=1)
        with ocrfmt.reporting(progress or (lambda _message: None)):
            result = _extract(data, filename, profile, proj["direction"])
        summary = self._store_import(
            proj["id"], doc_name, data, digest, filename, result, profile or FormatProfile(), source_path
        )
        self.refresh_flags(proj["id"], document_id=summary["document"]["id"])
        return summary

    def _store_import(self, project_id, doc_name, data, digest, filename, result, profile, source_path):
        actor = self.actor
        counts = dict.fromkeys(("added", "changed", "removed", "unchanged", "restored", "targets"), 0)
        with self.db.write() as db:
            project = db.get("projects", project_id)
            config = project_config(project)
            opts = config.normalization.options()
            doc = db.one(
                "documents", "SELECT * FROM documents WHERE project_id=? AND name=?", (project_id, doc_name)
            )
            if doc is None:
                doc_id = db.insert(
                    "documents",
                    {
                        "project_id": project_id,
                        "name": doc_name,
                        "format": result.format,
                        "source_path": source_path,
                        "encoding": result.encoding,
                        "sha256": digest,
                        "archived": False,
                        "created_at": utcnow(),
                        "current_version": 0,
                    },
                )
                db.emit(
                    actor, "document.created", "document", entity_id=doc_id, project_id=project_id,
                    payload={"name": doc_name, "format": result.format},
                )  # fmt: skip
                doc = db.get("documents", doc_id)
            existing = {
                s["string_key"]: s
                for s in db.all("segments", "SELECT * FROM segments WHERE document_id=?", (doc["id"],))
            }
            seen = set()
            for ordinal, item in enumerate(result.segments, start=1):
                seen.add(item.key)
                if project["direction"] == "both":
                    lang = determine_source_lang("both", item.source)
                else:
                    lang = "ja" if project["direction"] == "ja>en" else "en"
                ctx = _classify(
                    config, key=item.key, text=item.source, lang=lang, explicit_class=item.context_class,
                    explicit_speaker=item.speaker, file_name=filename, sheet_name=item.sheet,
                )  # fmt: skip
                extra = {"notes": item.notes, "sheet": item.sheet}
                seg = existing.get(item.key)
                if seg is None:
                    seg_id = db.insert(
                        "segments",
                        {
                            "document_id": doc["id"],
                            "string_key": item.key,
                            "ordinal": ordinal,
                            "source_lang": lang,
                            "source_raw": item.source,
                            "source_match": match_form(item.source, lang, opts),
                            "source_hash": sha256_text(item.source),
                            "max_length": item.max_length or ctx.get("max_length"),
                            "length_unit": item.length_unit or ctx.get("length_unit"),
                            "locator": item.locator,
                            "archived": False,
                            "created_at": utcnow(),
                            **_context_values({}, ctx, extra),
                        },
                    )
                    seg = db.get("segments", seg_id)
                    counts["added"] += 1
                else:
                    values = {"ordinal": ordinal, "locator": item.locator}
                    if seg["archived"]:
                        values["archived"] = False
                        counts["restored"] += 1
                    if item.max_length is not None:
                        values["max_length"] = item.max_length
                        values["length_unit"] = item.length_unit or seg["length_unit"]
                    if "set manually" not in (seg["context_reasons"] or []):
                        values.update(_context_values(seg["context_json"], ctx, extra))
                    db.update("segments", seg["id"], values)
                    seg = db.get("segments", seg["id"])
                    if seg["source_raw"] != item.source:
                        seg = self._source_changed(db, seg, project, item.source, lang, opts)
                        counts["changed"] += 1
                    else:
                        counts["unchanged"] += 1
                if (
                    profile.import_targets != "ignore"
                    and item.target
                    and item.target.strip()
                    and item.target != item.source
                ):
                    counts["targets"] += self._import_target(
                        db, seg, project, item.target, profile.import_targets
                    )
            for key, seg in existing.items():
                if key not in seen and not seg["archived"]:
                    db.update("segments", seg["id"], {"archived": True})
                    counts["removed"] += 1
            version = (doc["current_version"] or 0) + 1
            resolved = dict(result.profile)
            resolved["target_header"] = LANG_NAMES["en" if project["direction"] != "en>ja" else "ja"]
            columns = resolved.get("columns") or resolved.get("sheet_columns") or {}
            summary = {k: counts[k] for k in ("added", "changed", "removed", "unchanged", "restored")}
            summary["targets_imported"] = counts["targets"]
            summary["warnings"] = result.warnings[:50]
            db.insert(
                "document_versions",
                {
                    "document_id": doc["id"],
                    "version": version,
                    "format": result.format,
                    "encoding": result.encoding,
                    "sha256": digest,
                    "profile": resolved,
                    "content": data,
                    "summary": summary,
                    "created_by": actor,
                    "created_at": utcnow(),
                },
            )
            if isinstance(doc["profile"], dict) and "paired_with" in doc["profile"]:
                resolved["paired_with"] = doc["profile"]["paired_with"]
            values = {
                "current_version": version,
                "profile": resolved,
                "sha256": digest,
                "encoding": result.encoding,
                "format": result.format,
            }
            if source_path:
                values["source_path"] = source_path
            db.update("documents", doc["id"], values)
            db.emit(
                actor, "document.imported", "document", entity_id=doc["id"], project_id=project_id,
                payload={"version": version, **summary},
            )  # fmt: skip
            info = document_info(db, db.get("documents", doc["id"]))
        return {
            "document": info,
            "version": version,
            "format": result.format,
            "encoding": result.encoding,
            "added": counts["added"],
            "changed": counts["changed"],
            "removed": counts["removed"],
            "unchanged": counts["unchanged"],
            "restored": counts["restored"],
            "targets_imported": counts["targets"],
            "warnings": list(result.warnings),
            "unchanged_file": False,
            "columns": columns,
        }

    def _source_changed(self, db, seg, project, source, lang, opts):
        db.update(
            "segments",
            seg["id"],
            {
                "previous_source": seg["source_raw"],
                "source_raw": source,
                "source_lang": lang,
                "source_match": match_form(source, lang, opts),
                "source_hash": sha256_text(source),
            },
        )
        if (
            db.scalar(
                "SELECT id FROM segment_flags WHERE segment_id=? AND flag='source_changed'", (seg["id"],)
            )
            is None
        ):
            db.insert(
                "segment_flags",
                {
                    "segment_id": seg["id"],
                    "flag": "source_changed",
                    "reason": "the source changed on re-import",
                    "detail": {"previous": seg["source_raw"]},
                    "set_by": IMPORTER,
                    "at": utcnow(),
                },
            )
        seg = db.get("segments", seg["id"])
        t = translation_of(db, seg["id"])
        if t is not None and t["status"] != "stale":
            write_translation(
                db, actor=self.actor, seg=seg, project=project, target=t["target"], base_revision=t["revision"],
                origin=t["origin"], status="stale", confidence=t["confidence"],
                reason="source changed on re-import", keep_tm=True,
            )  # fmt: skip
        return seg

    def _import_target(self, db, seg, project, target, status):
        t = translation_of(db, seg["id"])
        if t is None:
            write_translation(
                db, actor=self.actor, seg=seg, project=project, target=target, base_revision=0, origin="import",
                status=status, reason="imported from file",
            )  # fmt: skip
            return 1
        if t["origin"] == "import" and t["status"] != "approved" and t["target"] != target:
            write_translation(
                db, actor=self.actor, seg=seg, project=project, target=target, base_revision=t["revision"],
                origin="import", status=status, reason="re-imported from file",
            )  # fmt: skip
            return 1
        return 0

    # ------------------------------------------------------------------ with a translation
    def _pairing(self, direction, source, translated, profile, source_lang):
        """Read both files and pair them (nothing written). Returns (pairing, source language,
        target language)."""
        src_data, src_name = source
        tgt_data, tgt_name = translated
        base = profile or FormatProfile()
        if source_lang is None:
            lines = _extract(src_data, src_name, base, direction)
            source_lang = str(lines.profile.get("source_lang") or ("en" if direction == "en>ja" else "ja"))
        else:
            lines = extract_document(src_data, src_name, base, source_lang)
        target_lang = "en" if source_lang == "ja" else "ja"
        blocks = base.replace(segmentation="paragraph", import_targets="ignore")
        src_blocks = extract_document(src_data, src_name, blocks, source_lang)
        tgt_blocks = extract_document(tgt_data, tgt_name, blocks, target_lang)
        if not tgt_blocks.segments:
            raise ValidationError(
                "no %s text found in %r; is it the translated file?" % (LANG_NAMES[target_lang], tgt_name)
            )
        pairing = pair_blocks(
            lines.segments, src_blocks.segments, tgt_blocks.segments, target_lang=target_lang
        )
        return pairing, source_lang, target_lang

    def pair_preview(self, project, source, translated, *, profile=None, limit=200):
        """What ``import_pair`` would pair, without writing anything."""
        profile = as_profile(profile)
        src, tgt = Path(source), Path(translated)
        for p in (src, tgt):
            if not p.is_file():
                raise NotFoundError("file not found: %s" % p)
        with self.db.read() as db:
            direction = resolve_project(db, project)["direction"]
        pairing, source_lang, target_lang = self._pairing(
            direction, (src.read_bytes(), src.name), (tgt.read_bytes(), tgt.name), profile, None
        )
        data = pairing.to_dict()
        data["lines"] = data["lines"][: max(0, limit)]
        data["blocks"] = data["blocks"][: max(0, limit)]
        data.update(
            line_count=len(pairing.lines),
            block_count=len(pairing.blocks),
            source_lang=source_lang,
            target_lang=target_lang,
        )
        return data

    def import_pair(
        self, project, source, translated, *, name=None, profile=None, status="approved", share=True
    ):
        """Import ``source`` (or re-import it) and give its lines the translations found in
        ``translated``, the same document already translated. Lines get origin ``import`` and
        ``status`` (approved by default, so they are learned at once). Lines that already carry
        approved, human or AI work are left alone. With ``share`` the pairs are also copied into
        the shared memory every project sees."""
        if status not in ("approved", "draft"):
            raise ValidationError("status must be 'approved' or 'draft'")
        profile = as_profile(profile)
        src, tgt = Path(source), Path(translated)
        for p in (src, tgt):
            if not p.is_file():
                raise NotFoundError("file not found: %s" % p)
        if src.resolve() == tgt.resolve():
            raise ValidationError("the source and the translated file are the same file")
        src_data, tgt_data = src.read_bytes(), tgt.read_bytes()
        imported = self.import_bytes(
            project, src_data, src.name, name=name, profile=profile, source_path=str(src)
        )
        doc_id = imported["document"]["id"]
        with self.db.read() as db:
            doc = db.get("documents", doc_id)
            direction = db.get("projects", doc["project_id"])["direction"]
            stored = dict(doc["profile"] or {})
            langs = dict(
                db.execute(
                    "SELECT source_lang, count(id) FROM segments WHERE document_id=? AND archived=0 GROUP BY source_lang",
                    (doc_id,),
                ).fetchall()
            )
        used = as_profile(stored)
        source_lang = str(
            stored.get("source_lang")
            or (
                max(sorted(langs), key=lambda k: langs[k])
                if langs
                else ("en" if direction == "en>ja" else "ja")
            )
        )
        pairing, source_lang, _target_lang = self._pairing(
            direction, (src_data, src.name), (tgt_data, tgt.name), used, source_lang
        )
        digest = hashlib.sha256(tgt_data).hexdigest()
        orig_direction = "ja>en" if source_lang == "ja" else "en>ja"
        paired = kept = block_units = shared_units = 0
        with self.db.write() as db:
            doc = db.get("documents", doc_id, "document")
            project_row = db.get("projects", doc["project_id"])
            by_key = {
                s["string_key"]: s
                for s in db.all(
                    "segments", "SELECT * FROM segments WHERE document_id=? AND archived=0", (doc_id,)
                )
            }
            reason = "paired with %s" % tgt.name
            taken = []
            for line in pairing.lines:
                seg = by_key.get(line.key)
                if seg is None or seg["source_raw"] != line.source:
                    continue
                t = translation_of(db, seg["id"])
                if t is not None and (
                    t["status"] == "approved" or t["origin"] == "human" or is_ai_origin(t["origin"])
                ):
                    kept += 1
                    continue
                if t is None or (t["target"], t["origin"], t["status"]) != (line.target, "import", status):
                    write_translation(
                        db, actor=self.actor, seg=seg, project=project_row, target=line.target,
                        base_revision=t["revision"] if t else 0, origin="import", status=status, reason=reason,
                    )  # fmt: skip
                paired += 1
                taken.append((line.source, line.target))
            ordered = [(a, b) if source_lang == "ja" else (b, a) for a, b in pairing.blocks]
            if ordered:
                block_units = add_units(
                    db, project=project_row, pairs=ordered, context="", origin="import",
                    orig_direction=orig_direction, actor=self.actor,
                )  # fmt: skip
            if share:
                shared = [(a, b) if source_lang == "ja" else (b, a) for a, b in taken]
                shared.extend(ordered)
                if shared:
                    shared_units = add_units(
                        db, project=None, pairs=shared, context="", origin=SHARED_ORIGIN,
                        orig_direction=orig_direction, actor=self.actor,
                    )  # fmt: skip
            profile_json = dict(doc["profile"] or {})
            profile_json["paired_with"] = {"file": tgt.name, "sha256": digest, "paired": paired}
            db.update("documents", doc_id, {"profile": profile_json})
            summary = {
                "file": tgt.name,
                "paired": paired,
                "kept": kept,
                "block_units": block_units,
                "shared_units": shared_units,
                "unmatched_source": pairing.unmatched_source,
                "unmatched_target": pairing.unmatched_target,
            }
            db.emit(
                self.actor,
                "document.paired",
                "document",
                entity_id=doc_id,
                project_id=doc["project_id"],
                payload=summary,
            )
        self.refresh_flags(doc["project_id"], document_id=doc_id)
        imported["document"] = self.get_document(doc_id)
        return {
            "imported": imported,
            "translated_file": tgt.name,
            **{k: v for k, v in summary.items() if k != "file"},
            "source_blocks": pairing.source_blocks,
            "target_blocks": pairing.target_blocks,
            "warnings": list(pairing.warnings),
        }

    @staticmethod
    def planned_reader(data, filename, profile=None):
        """Which reader an import would use (``ocr`` or ``builtin``), without reading: an OCR
        read takes seconds per page, so the import dialog says so instead of previewing."""
        return planned_reader(data, filename, as_profile(profile))

    def import_preview(self, project, data, filename, profile=None, limit=50):
        """What an import would read, without writing anything."""
        profile = as_profile(profile)
        with self.db.read() as db:
            direction = resolve_project(db, project)["direction"]
        result = _extract(data, filename, profile, direction)
        return {
            "format": result.format,
            "encoding": result.encoding,
            "count": len(result.segments),
            "warnings": result.warnings,
            "profile": {k: v for k, v in result.profile.items() if k != "outline"},
            "segments": [
                {
                    "key": x.key,
                    "source": x.source,
                    "target": x.target,
                    "speaker": x.speaker,
                    "notes": x.notes,
                    "sheet": x.sheet,
                }
                for x in result.segments[:limit]
            ],
        }

    def versions(self, document_id):
        with self.db.read() as db:
            rows = db.all(
                "document_versions",
                "SELECT id, document_id, version, format, encoding, sha256, summary, created_by, created_at,"
                " length(content) AS size FROM document_versions WHERE document_id=? ORDER BY version",
                (document_id,),
            )
        return rows

    def latest_version(self, document_id):
        """The stored file (bytes and resolved profile) the document was last imported from."""
        with self.db.read() as db:
            return db.one(
                "document_versions",
                "SELECT * FROM document_versions WHERE document_id=? ORDER BY version DESC LIMIT 1",
                (document_id,),
            )

    # ------------------------------------------------------------------ export
    def export_targets(self, document_id, *, mode="target", approved_only=False, overrides=None):
        """(content, profile, name, [(locator, text)]) for writing a document. ``overrides``
        maps segment id to text and wins over the stored target (the live preview)."""
        with self.db.read() as db:
            doc = db.get("documents", document_id, "document")
            version = db.one(
                "document_versions",
                "SELECT * FROM document_versions WHERE document_id=? ORDER BY version DESC LIMIT 1",
                (document_id,),
            )
            if version is None:
                raise ValidationError("document %r was not imported from a file" % doc["name"])
            rows = db.execute(
                "SELECT s.id, s.locator, s.source_raw, s.source_lang, t.target, t.status FROM segments s"
                " LEFT JOIN translations t ON t.segment_id=s.id WHERE s.document_id=? AND s.archived=0"
                " ORDER BY s.ordinal, s.id",
                (document_id,),
            ).fetchall()
        from .db import loads

        matcher = self.matcher(doc["project_id"]) if mode == "hybrid" else None
        overrides = overrides or {}
        targets = []
        for sid, locator, source, source_lang, target, status in rows:
            locator = loads(locator)
            if not locator:
                continue
            if sid in overrides:
                targets.append((locator, overrides[sid]))
            elif target and status != "blocked" and (not approved_only or status == "approved"):
                targets.append((locator, target))
            elif mode == "hybrid":
                targets.append((locator, hybrid_text(source, source_lang, matcher)))
        return version["content"], dict(version["profile"]), doc, targets

    def export_bytes(self, document_id, *, mode="target", approved_only=False):
        """The original file with targets written in. Returns (bytes, suggested filename)."""
        content, profile, doc, targets = self.export_targets(
            document_id, mode=mode, approved_only=approved_only
        )
        out = render_document(content, profile, targets)
        fmt = str(profile.get("format") or "")
        if mode == "target" and fmt in ("pptx", "docx", "xlsx"):
            # Layout changes the owner accepted in a fit review (D-139).
            from ..fit import layout

            out = layout.apply(fmt, out, self.fit_layout(document_id), profile)
        name = doc["name"]
        stem, dot, ext = name.rpartition(".")
        suffix = "hybrid" if mode == "hybrid" else "translated"
        export_ext = profile.get("export_format") or EXPORT_SUFFIX.get(str(profile.get("format")))
        if export_ext:  # a PDF or an image comes back as a Word document
            filename = "%s.%s.%s" % (stem if dot else name, suffix, export_ext)
        else:
            filename = "%s.%s.%s" % (stem, suffix, ext) if dot else "%s.%s" % (name, suffix)
        with self.db.write() as db:
            db.emit(
                self.actor, "document.exported", "document", entity_id=document_id, project_id=doc["project_id"],
                payload={"mode": mode, "targets": len(targets)},
            )  # fmt: skip
        return out, filename

    def export_file(self, document_id, out, *, mode="target", approved_only=False):
        data, filename = self.export_bytes(document_id, mode=mode, approved_only=approved_only)
        target = Path(out)
        if target.is_dir():
            target = target / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        partial.write_bytes(data)
        partial.replace(target)
        return target
