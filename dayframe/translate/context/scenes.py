"""Scenes: a document's lines grouped so a conversation reads in order (D-138).

A scene is, in order of preference: the scene a key pattern set on the line; the storyboard cut,
slide, sheet or page the line came from; the line's key without its last part (``ch1.s2.003``
belongs to ``ch1.s2``) when that gives scenes of a sensible size; or else runs of lines.
Scenes longer than ``MAX_LINES`` are split, so the script stays readable.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

MAX_LINES = 60
RUN = 40
_KEY_SPLIT = re.compile(r"^(.*[._/\-:#])[^._/\-:#]+$")


def _from_place(row: Mapping[str, Any]) -> str | None:
    context = row.get("context") or {}
    if context.get("scene"):
        return "Scene %s" % context["scene"]
    locator = row.get("locator") or {}
    if not isinstance(locator, Mapping):
        return None
    for key, name in (("cut", "Cut"), ("slide", "Slide"), ("sheet", "Sheet"), ("page", "Page")):
        if locator.get(key) not in (None, ""):
            return "%s %s" % (name, locator[key])
    return None


def _key_prefix(key: str) -> str | None:
    m = _KEY_SPLIT.match(key or "")
    return m.group(1).rstrip("._/-:#") if m else None


def group(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` (in document order, each with id, key, context and locator) as scenes:
    [{"label": ..., "ids": [...]}, ...]."""
    if not rows:
        return []
    labels = [_from_place(r) for r in rows]
    if sum(label is not None for label in labels) < len(rows) / 2:
        prefixes = [_key_prefix(str(r.get("key") or "")) for r in rows]
        distinct = {p for p in prefixes if p}
        if (
            distinct
            and len(distinct) <= len(rows) / 2
            and sum(p is not None for p in prefixes) >= len(rows) / 2
        ):
            labels = prefixes
        else:
            labels = [None] * len(rows)
    scenes: list[dict[str, Any]] = []
    last = object()
    for i, (row, label) in enumerate(zip(rows, labels, strict=True)):
        if label is None:
            label = "Lines %d–%d" % (i // RUN * RUN + 1, min(len(rows), i // RUN * RUN + RUN))
        if label != last or len(scenes[-1]["ids"]) >= MAX_LINES:
            if label == last:
                scenes[-1]["label"] = scenes[-1]["label"].split(" (")[0] + " (part %d)" % scenes[-1]["part"]
                part = scenes[-1]["part"] + 1
                scenes.append({"label": "%s (part %d)" % (label, part), "ids": [], "part": part})
            else:
                scenes.append({"label": label, "ids": [], "part": 1})
            last = label
        scenes[-1]["ids"].append(row["id"])
    for scene in scenes:
        scene.pop("part")
    return scenes
