"""Questions about lines, bilingual review sheets, editor autosave and the line bundle.

* A question flags its line ``query_open``; the answer is kept with the line's context so the
  next person (or the local AI) sees it.
* A review sheet (xlsx) carries each line's id and the revision it showed; on import an edited
  target is written only if the line is still at that revision, otherwise it is reported as a
  conflict and nothing is lost.
* Autosave keeps one draft per line and actor for crash recovery.
* The bundle is everything needed to work on one line without opening anything else.
"""

from __future__ import annotations

import io
from pathlib import Path

from ..context.cues import ambiguity_cues, register_cues
from ..errors import ConflictError, NotFoundError, ValidationError
from ..text.length import LengthUnit, check_length
from ..text.placeholders import extract
from ..values import QUERY_STATUSES
from .common import project_config, resolve_project, segment_project
from .db import dumps, utcnow
from .translations import translation_of

MAX_TEXT = 4000
MAX_DRAFT_CHARS = 200_000
COLUMNS = (
    ("segment_id", "Segment ID", 11), ("document", "Document", 18), ("key", "Key", 20),
    ("context", "Context", 14), ("speaker", "Speaker", 12), ("source", "Source", 48),
    ("target", "Target", 48), ("approve", "Approve (y)", 11), ("comment", "Comment", 30),
    ("status", "Status", 13), ("origin", "Origin", 13), ("confidence", "Confidence", 11),
    ("flags", "Flags", 24), ("issues", "QA issues", 40), ("max_length", "Max length", 10),
    ("revision", "Revision", 9),
)  # fmt: skip
HEADERS = {label.casefold(): name for name, label, _ in COLUMNS}
YES = frozenset({"y", "yes", "x", "1", "true", "ok", "✓", "はい", "○", "〇"})


def _text(value, name):
    value = (value or "").strip()
    if not value:
        raise ValidationError("the %s is empty" % name)
    if len(value) > MAX_TEXT:
        raise ValidationError("the %s is longer than %d characters" % (name, MAX_TEXT))
    return value


def _cell_str(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class ReviewMixin:
    # ------------------------------------------------------------------ questions
    def raise_query(self, segment_id, question):
        question = _text(question, "question")
        with self.db.write() as db:
            _seg, project = segment_project(db, segment_id)
            ident = db.insert(
                "queries",
                {
                    "segment_id": segment_id,
                    "question": question,
                    "status": "open",
                    "author": self.actor,
                    "created_at": utcnow(),
                },
            )
            db.emit(
                self.actor, "query.raised", "query", entity_id=ident, project_id=project["id"],
                payload={"segment_id": segment_id},
            )  # fmt: skip
            query = db.get("queries", ident)
        self.refresh_flags(project["id"], segment_ids=[segment_id])
        return query

    def answer_query(self, query_id, answer, *, close=False):
        answer = _text(answer, "answer")
        with self.db.write() as db:
            q = db.get("queries", query_id, "question")
            seg, project = segment_project(db, q["segment_id"])
            db.update(
                "queries",
                query_id,
                {
                    "answer": answer,
                    "answered_by": self.actor,
                    "answered_at": utcnow(),
                    "status": "closed" if close else "answered",
                },
            )
            context = dict(seg["context_json"] or {})
            answers = [a for a in context.get("answers", []) if a.get("query_id") != query_id]
            answers.append(
                {"query_id": query_id, "question": q["question"], "answer": answer, "by": self.actor}
            )
            context["answers"] = answers
            db.update("segments", seg["id"], {"context_json": context})
            db.emit(
                self.actor, "query.answered", "query", entity_id=query_id, project_id=project["id"],
                payload={"segment_id": seg["id"]},
            )  # fmt: skip
            query = db.get("queries", query_id)
        self.refresh_flags(project["id"], segment_ids=[query["segment_id"]])
        return query

    def close_query(self, query_id):
        with self.db.write() as db:
            q = db.get("queries", query_id, "question")
            _seg, project = segment_project(db, q["segment_id"])
            if q["status"] != "closed":
                db.update("queries", query_id, {"status": "closed"})
                db.emit(
                    self.actor, "query.closed", "query", entity_id=query_id, project_id=project["id"],
                    payload={"segment_id": q["segment_id"]},
                )  # fmt: skip
            query = db.get("queries", query_id)
        self.refresh_flags(project["id"], segment_ids=[query["segment_id"]])
        return query

    def list_queries(self, project=None, *, status="open", segment_id=None, limit=500):
        if status is not None and status not in QUERY_STATUSES:
            raise ValidationError("status must be one of %s" % ", ".join(QUERY_STATUSES))
        with self.db.read() as db:
            sql, where, params = "SELECT q.* FROM queries q", [], []
            if project is not None:
                sql += " JOIN segments s ON s.id=q.segment_id JOIN documents d ON d.id=s.document_id"
                where.append("d.project_id=?")
                params.append(resolve_project(db, project)["id"])
            if status is not None:
                where.append("q.status=?")
                params.append(status)
            if segment_id is not None:
                where.append("q.segment_id=?")
                params.append(segment_id)
            if where:
                sql += " WHERE " + " AND ".join(where)
            return db.all("queries", sql + " ORDER BY q.id LIMIT %d" % max(1, min(limit, 5000)), params)

    # ------------------------------------------------------------------ review sheets
    def export_review_sheet(self, project, *, document_id=None, flags=None, statuses=None, limit=5000):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        rows = self.rows(project, document_id=document_id, flags=flags, statuses=statuses, limit=limit)
        with self.db.read() as db:
            proj = resolve_project(db, project)
        qa = {
            r["segment_id"]: r
            for r in self.qa_report(proj["id"], document_id=document_id, segment_ids=[r["id"] for r in rows])
        }
        book = Workbook()
        sheet = book.active
        sheet.title = "Review"
        sheet.append([label for _, label, _ in COLUMNS])
        bold, fill = Font(bold=True), PatternFill("solid", fgColor="DDE7F3")
        for i, (_, _, width) in enumerate(COLUMNS, start=1):
            letter = get_column_letter(i)
            sheet.column_dimensions[letter].width = width
            sheet[letter + "1"].font = bold
            sheet[letter + "1"].fill = fill
        wrap = Alignment(wrap_text=True, vertical="top")
        for r in rows:
            issues = qa.get(r["id"], {}).get("issues", [])
            sheet.append(
                [
                    r["id"], r["document"], r["key"], r["context_class"] or "", r["speaker"] or "", r["source"],
                    r["target"] or "", "", "", r["status"] or "untranslated", r["origin"] or "",
                    r["confidence"] if r["confidence"] is not None else "", ", ".join(r["flags"]),
                    "\n".join(i["message"] for i in issues), r["max_length"] or "", r["revision"],
                ]
            )  # fmt: skip
            for col in ("F", "G", "N"):
                sheet["%s%d" % (col, sheet.max_row)].alignment = wrap
        sheet.freeze_panes = "G2"
        sheet.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(COLUMNS)), sheet.max_row)
        sheet.column_dimensions[get_column_letter(len(COLUMNS))].hidden = True
        about = book.create_sheet("About")
        about.append(["Project", proj["name"]])
        about.append(["Exported", utcnow()[:16] + " UTC"])
        about.append(
            [
                "How to use",
                "Edit the Target column, put y in Approve to approve, and leave the other columns as "
                "they are. Bring the sheet back with Translate > Import review sheet in DayFrame.",
            ]
        )
        buffer = io.BytesIO()
        book.save(buffer)
        with self.db.write() as db:
            db.emit(
                self.actor, "review.exported", "project", entity_id=proj["id"], project_id=proj["id"],
                payload={"rows": len(rows)},
            )  # fmt: skip
        return buffer.getvalue()

    def export_review_file(self, project, out, **kw):
        data = self.export_review_sheet(project, **kw)
        target = Path(out)
        if target.is_dir():
            target = target / "review.xlsx"
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        partial.write_bytes(data)
        partial.replace(target)
        return target

    def import_review_sheet(self, data):
        from openpyxl import load_workbook

        try:
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001 - openpyxl raises many types for a bad file
            raise ValidationError("not a readable xlsx file: %s" % exc) from None
        sheet = book["Review"] if "Review" in book.sheetnames else book.worksheets[0]
        it = sheet.iter_rows(values_only=True)
        header = next(it, None)
        if header is None:
            raise ValidationError("the review sheet is empty")
        index = {
            HEADERS[_cell_str(h).strip().casefold()]: i
            for i, h in enumerate(header)
            if _cell_str(h).strip().casefold() in HEADERS
        }
        for needed in ("segment_id", "target", "revision"):
            if needed not in index:
                raise ValidationError("the review sheet has no %r column" % needed)
        result = {
            "rows": 0,
            "updated": [],
            "approved": [],
            "unchanged": 0,
            "conflicts": [],
            "errors": [],
            "comments": [],
        }
        for row_no, values in enumerate(it, start=2):

            def get(name, values=values):
                i = index.get(name)
                return _cell_str(values[i]) if i is not None and i < len(values) else ""

            sid_text = get("segment_id").strip()
            if not sid_text:
                continue
            result["rows"] += 1
            try:
                sid, revision = int(sid_text), int(get("revision") or 0)
            except ValueError:
                result["errors"].append({"row": row_no, "message": "bad segment id or revision"})
                continue
            target = get("target")
            approve = get("approve").strip().casefold() in YES
            comment = get("comment").strip()
            if comment:
                result["comments"].append({"row": row_no, "segment_id": sid, "comment": comment})
            try:
                current = self.translation(sid)
                current_target = current["target"] if current else ""
                if target.strip() == "" and not current_target:
                    result["unchanged"] += 1
                    continue
                if target == current_target and not (
                    approve and current is not None and current["status"] != "approved"
                ):
                    result["unchanged"] += 1
                    continue
                if target.strip() == "":
                    result["errors"].append(
                        {"row": row_no, "segment_id": sid, "message": "an empty target cannot replace one"}
                    )
                    continue
                if approve:
                    self.approve(
                        sid, base_revision=revision, target=target if target != current_target else None
                    )
                    result["approved"].append(sid)
                else:
                    self.set_target(
                        sid,
                        target,
                        base_revision=revision,
                        origin="human",
                        status="needs_review",
                        reason="review sheet",
                    )
                if target != current_target:
                    result["updated"].append(sid)
            except ConflictError as exc:
                result["conflicts"].append(
                    {
                        "row": row_no,
                        "segment_id": sid,
                        "sheet_revision": revision,
                        "current_revision": exc.current_revision,
                        "sheet_target": target,
                    }
                )
            except (NotFoundError, ValidationError) as exc:
                result["errors"].append({"row": row_no, "segment_id": sid, "message": str(exc)})
        return result

    # ------------------------------------------------------------------ autosave
    def save_draft(self, entity, entity_id, content):
        if len(dumps(content)) > MAX_DRAFT_CHARS:
            raise ValidationError("the draft is too large to keep")
        with self.db.write() as db:
            db.execute(
                "INSERT INTO drafts (entity, entity_id, actor, content, updated_at) VALUES (?,?,?,?,?)"
                " ON CONFLICT(entity, entity_id, actor) DO UPDATE SET content=excluded.content,"
                " updated_at=excluded.updated_at",
                (entity, entity_id, self.actor, dumps(content), utcnow()),
            )

    def load_draft(self, entity, entity_id):
        with self.db.read() as db:
            return db.one(
                "drafts",
                "SELECT * FROM drafts WHERE entity=? AND entity_id=? AND actor=?",
                (entity, entity_id, self.actor),
            )

    def pending_drafts(self):
        """This actor's drafts, oldest first: what to offer for recovery."""
        with self.db.read() as db:
            return db.all(
                "drafts", "SELECT * FROM drafts WHERE actor=? ORDER BY updated_at, id", (self.actor,)
            )

    def discard_draft(self, entity, entity_id):
        with self.db.write() as db:
            db.execute(
                "DELETE FROM drafts WHERE entity=? AND entity_id=? AND actor=?",
                (entity, entity_id, self.actor),
            )

    # ------------------------------------------------------------------ bundle
    def bundle(self, segment_id, *, neighbours=3):
        """Everything about one line: source, translation, context, neighbours, glossary hits,
        memory matches, the machine suggestion, length, flags, questions and proposals."""
        neighbours = max(0, min(neighbours, 20))
        with self.db.read() as db:
            seg, project = segment_project(db, segment_id)
            config = project_config(project)
            doc = db.get("documents", seg["document_id"])
            t = translation_of(db, segment_id)
            around = db.all(
                "segments",
                "SELECT s.*, t.target AS t_target, t.status AS t_status FROM segments s"
                " LEFT JOIN translations t ON t.segment_id=s.id WHERE s.document_id=? AND s.archived=0"
                " AND s.ordinal>=? AND s.ordinal<=? AND s.id!=? ORDER BY s.ordinal, s.id",
                (seg["document_id"], seg["ordinal"] - neighbours, seg["ordinal"] + neighbours, segment_id),
            )
        context = dict(seg["context_json"] or {})
        data = {
            "segment": {
                "id": seg["id"], "key": seg["string_key"], "document": doc["name"], "document_id": doc["id"],
                "project": project["slug"], "project_id": project["id"], "source": seg["source_raw"],
                "source_lang": seg["source_lang"], "target_lang": "en" if seg["source_lang"] == "ja" else "ja",
                "source_hash": seg["source_hash"], "previous_source": seg["previous_source"],
                "max_length": seg["max_length"],
                "length_unit": seg["length_unit"] or config.length.default_unit.value,
                "locator": seg["locator"], "format": doc["format"],
            },
            "translation": None if t is None else {
                "target": t["target"], "revision": t["revision"], "status": t["status"], "origin": t["origin"],
                "confidence": t["confidence"],
            },
            "base_revision": t["revision"] if t else 0,
            "context": {
                "class": seg["context_class"], "class_confidence": seg["context_confidence"],
                "reasons": list(seg["context_reasons"] or []), "speaker": seg["speaker"], "note": context.get("note"),
                "notes": context.get("notes"), "sheet": context.get("sheet"), "resolved": bool(context.get("resolved")),
                "answers": context.get("answers", []),
            },
            "neighbours": [
                {
                    "id": n["id"], "key": n["string_key"], "offset": n["ordinal"] - seg["ordinal"],
                    "speaker": n["speaker"], "source": n["source_raw"], "target": n["t_target"],
                    "status": n["t_status"],
                }
                for n in around
            ],
        }  # fmt: skip
        character = self.profile_for(project["id"], seg["speaker"])
        data["profile"] = None if character is None else {
            k: character[k] for k in ("id", "name", "first_person", "addresses", "register", "pronouns", "voice", "samples", "colour")
        }  # fmt: skip
        data["phrases"] = self.phrases_in(project["id"], seg["source_raw"], seg["source_lang"])
        profiles = config.placeholders.profiles()
        source, lang = seg["source_raw"], seg["source_lang"]
        data["placeholders"] = [ph.original for ph in extract(source, profiles)]
        data["cues"] = {
            "register": [c.to_dict() for c in register_cues(source, lang)],
            "ambiguity": [
                c.to_dict()
                for c in ambiguity_cues(
                    source, lang, context_class=data["context"]["class"], speaker=data["context"]["speaker"]
                )
            ],
        }
        suggestion = self.suggest(segment_id)
        data["glossary"] = suggestion["terms"]
        data["tm"] = suggestion["tm"]
        data["machine"] = {
            "origin": suggestion["chain"]["origin"],
            "target": suggestion["chain"]["target"],
            "confidence": suggestion["chain"]["confidence"]["score"],
            "detail": suggestion["chain"].get("detail", {}),
        }
        data["hybrid"] = suggestion["hybrid"]
        target = t["target"] if t else None
        if target and data["segment"]["max_length"]:
            result = check_length(
                target,
                int(data["segment"]["max_length"]),
                LengthUnit(data["segment"]["length_unit"]),
                markup_profiles=profiles,
            )
            data["length"] = {"value": result.value, "limit": result.limit, "ok": result.ok}
        data["flags"] = self.flags_for(segment_id)
        data["queries"] = self.list_queries(status=None, segment_id=segment_id)
        data["proposals"] = self.list_proposals(project["id"], status="pending", segment_id=segment_id)
        return data
