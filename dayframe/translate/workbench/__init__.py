"""The translation workbench: LocForge's services rebuilt on DayFrame's own sqlite3 style.

``Workbench(path, actor)`` opens (or creates) one translation database and offers every
operation as a method; the parts live in one mixin per area. Methods return plain dicts and
lists. Nothing here imports Qt.
"""

from __future__ import annotations

import re

from ..errors import ValidationError
from .alignment import AlignmentMixin
from .characters import CharactersMixin
from .db import Database
from .documents import DocumentsMixin
from .fit import FitMixin
from .flags import FlagsMixin
from .learning import LearningMixin
from .library import LibraryMixin
from .memory import MemoryMixin
from .overview import OverviewMixin
from .pipeline import PipelineMixin
from .projects import ProjectsMixin
from .proposals import ProposalsMixin
from .review import ReviewMixin
from .rules import RulesMixin
from .termbase import TermbaseMixin
from .translations import TranslationsMixin

ACTOR = re.compile(r"^(human|ai|claude|system):[A-Za-z0-9_.@\-]{1,100}$")


def check_actor(actor):
    """Actors look like ``human:taylor``, ``ai:qwen``, ``system:learner`` (``claude:`` appears in
    migrated LocForge history)."""
    if not ACTOR.match(actor or ""):
        raise ValidationError("invalid actor %r" % (actor,))
    return actor


def human_actor(name):
    cleaned = re.sub(r"[^A-Za-z0-9_.@\-]", "_", name or "")[:100] or "owner"
    return "human:" + cleaned


def ai_actor(model):
    cleaned = re.sub(r"[^A-Za-z0-9_.@\-]", "_", model or "")[:100] or "local"
    return "ai:" + cleaned


class Workbench(
    ProjectsMixin,
    DocumentsMixin,
    TranslationsMixin,
    FlagsMixin,
    TermbaseMixin,
    MemoryMixin,
    RulesMixin,
    PipelineMixin,
    ProposalsMixin,
    ReviewMixin,
    LibraryMixin,
    LearningMixin,
    OverviewMixin,
    AlignmentMixin,
    CharactersMixin,
    FitMixin,
):
    def __init__(self, path, actor, *, create=True, db=None):
        self.actor = check_actor(actor)
        self.db = db if db is not None else Database(path, create=create)

    def acting_as(self, actor):
        """The same database under another actor (the learner, the local AI)."""
        return Workbench(self.db.path, actor, db=self.db)

    def close(self):
        self.db.close()


__all__ = ["Workbench", "ai_actor", "check_actor", "human_actor"]
