"""Translation projects and their versioned settings.

A project holds documents, its own memory and rules, and links to glossaries. Its settings
(ProjectConfig) are stored with a content hash, which doubles as an optimistic lock.
"""

from __future__ import annotations

from ..config import DIRECTIONS, ProjectConfig
from ..errors import ConflictError, ValidationError
from .common import clean_color, clean_due_date, clean_style_guide, project_config, resolve_project, slugify
from .db import utcnow
from .purge import purge_project, report
from .tmstore import mark_tm_changed

DETAILS = ("name", "client", "description", "color", "due_date")


def project_info(row):
    info = dict(row)
    info["config"] = project_config(row)
    return info


def checked_config(config):
    if isinstance(config, dict):
        config = ProjectConfig.from_dict(config)
    config.check()
    return config


class ProjectsMixin:
    def create_project(
        self,
        name,
        *,
        direction="ja>en",
        config=None,
        client=None,
        description=None,
        color=None,
        due_date=None,
    ):
        name = (name or "").strip()
        if not name or len(name) > 200:
            raise ValidationError("project name must be 1–200 characters")
        if direction not in DIRECTIONS:
            raise ValidationError("direction must be one of %s" % ", ".join(DIRECTIONS))
        cfg = checked_config((config or ProjectConfig()).replace(direction=direction))
        with self.db.write() as db:
            if db.scalar("SELECT id FROM projects WHERE name=?", (name,)) is not None:
                raise ValidationError("a project named %r already exists" % name)
            base = slugify(name) or "project"
            slug, n = base, 2
            while db.scalar("SELECT id FROM projects WHERE slug=?", (slug,)) is not None:
                slug, n = "%s-%d" % (base, n), n + 1
            now = utcnow()
            ident = db.insert(
                "projects",
                {
                    "name": name,
                    "slug": slug,
                    "direction": cfg.direction,
                    "config_json": cfg.to_dict(),
                    "config_hash": cfg.config_hash(),
                    "archived": False,
                    "created_at": now,
                    "updated_at": now,
                    "client": (client or "").strip()[:200] or None,
                    "description": (description or "").strip() or None,
                    "color": clean_color(color or ""),
                    "due_date": clean_due_date(due_date or ""),
                },
            )
            db.emit(
                self.actor, "project.created", "project", entity_id=ident, project_id=ident,
                payload={"name": name, "direction": cfg.direction},
            )  # fmt: skip
            # The shared libraries (starter glossaries) are linked to every new project.
            for (gid,) in db.execute(
                "SELECT id FROM glossaries WHERE archived=0 AND (name LIKE 'Starter: %' OR name LIKE 'Reference: %')"
            ).fetchall():
                db.insert("project_glossaries", {"project_id": ident, "glossary_id": gid, "enabled": True})
            return project_info(db.get("projects", ident))

    def list_projects(self, *, include_archived=False):
        with self.db.read() as db:
            sql = "SELECT * FROM projects"
            if not include_archived:
                sql += " WHERE archived=0"
            return [project_info(p) for p in db.all("projects", sql + " ORDER BY id")]

    def get_project(self, ref):
        with self.db.read() as db:
            return project_info(resolve_project(db, ref))

    def update_config(self, ref, config, *, base_hash):
        """Replace the settings. ``base_hash`` must match the current hash."""
        config = checked_config(config)
        with self.db.write() as db:
            project = resolve_project(db, ref)
            if project["config_hash"] != base_hash:
                raise ConflictError("the project settings changed since they were read")
            new_hash = config.config_hash()
            if new_hash == project["config_hash"]:
                return project_info(project)
            db.update(
                "projects",
                project["id"],
                {
                    "config_json": config.to_dict(),
                    "config_hash": new_hash,
                    "direction": config.direction,
                    "updated_at": utcnow(),
                },
            )
            db.emit(
                self.actor, "project.config_changed", "project", entity_id=project["id"], project_id=project["id"],
                payload={"old_hash": project["config_hash"], "new_hash": new_hash},
            )  # fmt: skip
            return project_info(db.get("projects", project["id"]))

    def set_style_guide(self, ref, text, *, base_hash=None):
        """Replace the project's style guide (what the local AI reads first)."""
        with self.db.write() as db:
            current = project_info(resolve_project(db, ref))
            config = current["config"].replace(style_guide=clean_style_guide(text))
            return self.update_config(ref, config, base_hash=base_hash or current["config_hash"])

    def update_project(self, ref, *, name=None, client=None, description=None, color=None, due_date=None):
        """Rename a project or change its client, description, colour or due date. None leaves
        a field as it is; an empty string clears it. The slug never changes."""
        with self.db.write() as db:
            project = resolve_project(db, ref)
            changes = {}
            if name is not None:
                new_name = name.strip()
                if not new_name or len(new_name) > 200:
                    raise ValidationError("project name must be 1–200 characters")
                if new_name != project["name"]:
                    if (
                        db.scalar("SELECT id FROM projects WHERE name=? AND id!=?", (new_name, project["id"]))
                        is not None
                    ):
                        raise ValidationError("a project named %r already exists" % new_name)
                    changes["name"] = new_name
            if client is not None:
                changes["client"] = client.strip()[:200] or None
            if description is not None:
                changes["description"] = description.strip() or None
            if color is not None:
                changes["color"] = clean_color(color)
            if due_date is not None:
                changes["due_date"] = clean_due_date(due_date)
            changes = {k: v for k, v in changes.items() if project[k] != v}
            if changes:
                db.update("projects", project["id"], {**changes, "updated_at": utcnow()})
                db.emit(
                    self.actor, "project.updated", "project", entity_id=project["id"], project_id=project["id"],
                    payload=changes,
                )  # fmt: skip
            return project_info(db.get("projects", project["id"]))

    def set_project_archived(self, ref, archived):
        with self.db.write() as db:
            project = resolve_project(db, ref)
            if project["archived"] != archived:
                db.update("projects", project["id"], {"archived": archived, "updated_at": utcnow()})
                db.emit(
                    self.actor, "project.archived" if archived else "project.unarchived", "project",
                    entity_id=project["id"], project_id=project["id"],
                )  # fmt: skip
            return project_info(db.get("projects", project["id"]))

    def delete_project(self, ref, *, delete_glossaries=True, backup=True):
        """Permanently delete a project with its documents, translations, history, memory,
        rules, proposals and candidates. Glossaries only this project uses go too; shared ones
        stay. The database is backed up first unless ``backup`` is false."""
        with self.db.read() as db:
            project = resolve_project(db, ref)
        saved = self.db.backup("pre-delete").name if backup else None
        counts = {}
        with self.db.write() as db:
            purge_project(db, project["id"], delete_glossaries=delete_glossaries, counts=counts)
            db.emit(
                self.actor, "project.deleted", "project", entity_id=project["id"], project_id=None,
                payload={"name": project["name"], "counts": dict(sorted(counts.items())), "backup": saved},
            )  # fmt: skip
            if counts.get("tm_units"):
                mark_tm_changed(db)
        return report("project", project["id"], project["name"], counts, saved)
