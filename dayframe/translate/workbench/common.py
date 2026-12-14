"""Helpers shared by the workbench's parts: projects and their settings, segments, small checks."""

from __future__ import annotations

import difflib
import re
import unicodedata
from datetime import date

from ..config import ProjectConfig
from ..errors import NotFoundError, ValidationError
from ..text.inspect import Lang, script_profile

COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
TOKEN = re.compile(r"\w+|\s+|[^\w\s]", re.UNICODE)
LANG_NAMES = {"ja": "Japanese", "en": "English"}


def resolve_project(db, ref):
    """A project row found by id, slug or exact name."""
    if isinstance(ref, dict):
        ref = ref["id"]
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        found = db.get("projects", int(ref))
    else:
        found = db.one("projects", "SELECT * FROM projects WHERE slug=? OR name=?", (ref, ref))
    if found is None:
        raise NotFoundError("project not found: %r" % (ref,))
    return found


def project_config(project):
    return ProjectConfig.from_dict(project["config_json"])


def segment_project(db, segment_id):
    seg = db.get("segments", segment_id, "segment")
    doc = db.get("documents", seg["document_id"])
    return seg, db.get("projects", doc["project_id"])


def clean_due_date(value):
    """``YYYY-MM-DD`` (or empty for none)."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValidationError("due date must be YYYY-MM-DD, got %r" % value) from None


def clean_color(value):
    """``#rrggbb`` (or empty for none)."""
    value = (value or "").strip()
    if not value:
        return None
    if not COLOR.match(value):
        raise ValidationError("colour must look like #3a7bd5, got %r" % value)
    return value.lower()


def clean_style_guide(text):
    """Style guides are stored trimmed, ending in one newline (or empty)."""
    cleaned = (text or "").strip()
    return cleaned + "\n" if cleaned else ""


def slugify(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:80]


def token_diff(before, after):
    """Word-level diff ops ``[op, before, after]`` (op: replace / delete / insert)."""
    a, b = TOKEN.findall(before), TOKEN.findall(after)
    ops = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            ops.append([op, "".join(a[i1:i2]), "".join(b[j1:j2])])
    return ops


def determine_source_lang(direction, text, explicit=None):
    if explicit is not None:
        if explicit not in ("ja", "en"):
            raise ValidationError("source_lang must be 'ja' or 'en', got %r" % (explicit,))
        return explicit
    if direction == "ja>en":
        return "ja"
    if direction == "en>ja":
        return "en"
    guess = script_profile(text).language
    if guess in (Lang.JA, Lang.CJK):
        return "ja"
    if guess == Lang.EN:
        return "en"
    raise ValidationError(
        "cannot tell the source language of a line with no letters in a two-way project; "
        "give the source language explicitly"
    )


def escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def chunks(ids, size=500):
    ordered = sorted(set(ids))
    for i in range(0, len(ordered), size):
        yield ordered[i : i + size]


def marks(items):
    return ",".join("?" for _ in items)
