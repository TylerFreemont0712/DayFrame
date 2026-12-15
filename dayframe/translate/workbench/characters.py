"""Character profiles and scenes (D-138).

A profile describes how one character speaks: first-person pronoun, how they address others,
register, pronouns, voice notes and sample lines, optionally linked to the character's concept
in the termbase. A line's speaker is matched to a profile by name (case and width ignored), and
the profile travels with the line: the editor shows it, the Scene view colours the speaker with
it, and the local AI's brief includes it. Profiles belong to a project and are saved with
optimistic locking like rules.
"""

from __future__ import annotations

import unicodedata

from ..context import scenes as S
from ..errors import ConflictError, NotFoundError, ValidationError
from .common import clean_color, resolve_project
from .db import utcnow

FIELDS = (
    "name",
    "concept_id",
    "first_person",
    "addresses",
    "register",
    "pronouns",
    "voice",
    "samples",
    "colour",
)
LIMITS = {"name": 200, "first_person": 40, "register": 60, "pronouns": 60, "addresses": 2000, "voice": 4000}
MAX_SAMPLES = 20


def name_key(name):
    return unicodedata.normalize("NFKC", name or "").strip().casefold()


class CharactersMixin:
    # ------------------------------------------------------------------ profiles
    def list_profiles(self, project):
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            return db.all(
                "character_profiles",
                "SELECT * FROM character_profiles WHERE project_id=? ORDER BY name COLLATE NOCASE",
                (pid,),
            )

    def get_profile(self, profile_id):
        with self.db.read() as db:
            return db.get("character_profiles", profile_id, "character profile")

    def profile_for(self, project_id, speaker):
        """The profile whose name is the speaker's, or None."""
        if not (speaker or "").strip():
            return None
        wanted = name_key(speaker)
        return next((p for p in self.list_profiles(project_id) if name_key(p["name"]) == wanted), None)

    def _clean_profile(self, db, project_id, values):
        clean = {}
        for key in FIELDS:
            if key not in values:
                continue
            value = values[key]
            if key == "samples":
                samples = [str(s).strip() for s in (value or []) if str(s).strip()]
                if len(samples) > MAX_SAMPLES:
                    raise ValidationError("keep at most %d sample lines" % MAX_SAMPLES)
                clean[key] = samples
            elif key == "colour":
                clean[key] = clean_color(value)
            elif key == "concept_id":
                if value in (None, ""):
                    clean[key] = None
                else:
                    if db.one("concepts", "SELECT id FROM concepts WHERE id=?", (int(value),)) is None:
                        raise NotFoundError("term %s not found" % value)
                    clean[key] = int(value)
            else:
                text = (value or "").strip()
                if len(text) > LIMITS[key]:
                    raise ValidationError(
                        "%s is longer than %d characters" % (key.replace("_", " "), LIMITS[key])
                    )
                clean[key] = text or None
        if "name" in clean:
            if not clean["name"]:
                raise ValidationError("a character needs a name")
            for other in db.all(
                "character_profiles",
                "SELECT id, name FROM character_profiles WHERE project_id=?",
                (project_id,),
            ):
                if name_key(other["name"]) == name_key(clean["name"]) and other["id"] != values.get("_id"):
                    raise ValidationError("there is already a profile for %s" % other["name"])
        return clean

    def create_profile(self, project, **values):
        with self.db.write() as db:
            pid = resolve_project(db, project)["id"]
            clean = self._clean_profile(db, pid, {"samples": [], **values})
            if not clean.get("name"):
                raise ValidationError("a character needs a name")
            now = utcnow()
            ident = db.insert(
                "character_profiles",
                {"project_id": pid, **clean, "revision": 1, "created_at": now, "updated_at": now},
            )
            db.emit(
                self.actor, "profile.created", "profile", entity_id=ident, project_id=pid,
                payload={"name": clean["name"]},
            )  # fmt: skip
            return db.get("character_profiles", ident)

    def update_profile(self, profile_id, *, base_revision, **values):
        unknown = set(values) - set(FIELDS)
        if unknown:
            raise ValidationError("unknown profile field %r" % sorted(unknown)[0])
        with self.db.write() as db:
            profile = db.get("character_profiles", profile_id, "character profile")
            if profile["revision"] != base_revision:
                raise ConflictError(
                    "profile %d changed (revision %d)" % (profile_id, profile["revision"]),
                    current_revision=profile["revision"],
                )
            clean = self._clean_profile(db, profile["project_id"], {**values, "_id": profile_id})
            if all(profile[k] == v for k, v in clean.items()):
                return profile
            clean.update(revision=profile["revision"] + 1, updated_at=utcnow())
            db.update("character_profiles", profile_id, clean)
            db.emit(
                self.actor, "profile.updated", "profile", entity_id=profile_id, project_id=profile["project_id"],
                payload={"revision": clean["revision"]},
            )  # fmt: skip
            return db.get("character_profiles", profile_id)

    def delete_profile(self, profile_id):
        with self.db.write() as db:
            profile = db.get("character_profiles", profile_id, "character profile")
            db.execute("DELETE FROM character_profiles WHERE id=?", (profile_id,))
            db.emit(
                self.actor, "profile.deleted", "profile", entity_id=profile_id, project_id=profile["project_id"],
                payload={"name": profile["name"]},
            )  # fmt: skip

    def speakers(self, project):
        """Every speaker in the project's lines with how many lines they have and their profile id."""
        with self.db.read() as db:
            pid = resolve_project(db, project)["id"]
            rows = db.execute(
                "SELECT s.speaker, count(s.id) FROM segments s JOIN documents d ON d.id=s.document_id"
                " WHERE d.project_id=? AND s.archived=0 AND s.speaker IS NOT NULL AND s.speaker!=''"
                " GROUP BY s.speaker ORDER BY count(s.id) DESC, s.speaker",
                (pid,),
            ).fetchall()
        profiles = {name_key(p["name"]): p["id"] for p in self.list_profiles(pid)}
        merged = {}
        for speaker, count in rows:
            key = name_key(speaker)
            if key in merged:
                merged[key]["lines"] += int(count)
            else:
                merged[key] = {"speaker": speaker, "lines": int(count), "profile_id": profiles.get(key)}
        return list(merged.values())

    # ------------------------------------------------------------------ scenes
    def scenes(self, document_id):
        """The document's lines grouped into scenes: [{"label", "ids"}], in order."""
        with self.db.read() as db:
            db.get("documents", document_id, "document")
            rows = db.all(
                "segments",
                "SELECT id, string_key, context_json, locator FROM segments WHERE document_id=? AND archived=0"
                " ORDER BY ordinal, id",
                (document_id,),
            )
        return S.group(
            [
                {"id": r["id"], "key": r["string_key"], "context": r["context_json"], "locator": r["locator"]}
                for r in rows
            ]
        )

    def scene_lines(self, document_id, segment_id):
        """The scene holding ``segment_id``: its label, its place among the scenes and its lines
        (speaker, source, translation and status), for the Scene view."""
        scenes = self.scenes(document_id)
        index = next((i for i, s in enumerate(scenes) if segment_id in s["ids"]), 0 if scenes else None)
        if index is None:
            return {"label": "", "index": 0, "count": 0, "lines": [], "first_ids": []}
        ids = scenes[index]["ids"]
        with self.db.read() as db:
            marks = ",".join("?" * len(ids))
            rows = db.execute(
                "SELECT s.id, s.string_key, s.speaker, s.context_class, s.source_raw, t.target, t.status"
                " FROM segments s LEFT JOIN translations t ON t.segment_id=s.id WHERE s.id IN (%s)" % marks,
                ids,
            ).fetchall()
        by_id = {r[0]: r for r in rows}
        lines = [
            {
                "id": i, "key": by_id[i][1], "speaker": by_id[i][2], "class": by_id[i][3],
                "source": by_id[i][4], "target": by_id[i][5], "status": by_id[i][6],
            }
            for i in ids
            if i in by_id
        ]  # fmt: skip
        return {
            "label": scenes[index]["label"],
            "index": index,
            "count": len(scenes),
            "lines": lines,
            "first_ids": [s["ids"][0] for s in scenes],
        }
