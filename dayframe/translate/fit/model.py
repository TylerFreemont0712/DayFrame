"""Containers, problems and the limits the fit run keeps to (D-139)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

# What may change to make text fit; the owner can switch any off per project.
KINDS = ("spacing", "box", "font", "wording")
KIND_NAMES = {
    "spacing": "Spacing and margins",
    "box": "Bigger or moved boxes",
    "font": "Smaller font",
    "wording": "Shorter wording",
}
# Problems the fit run fixes, and notices it only reports.
PROBLEMS = {
    "overflow": "Text runs out of its box",
    "shrink": "PowerPoint shrinks the text too far",
    "off-slide": "The box grows off the slide",
    "covers": "The box grows over another shape",
    "cut": "Text is cut off in its cell",
    "pages": "The document has more pages than the original",
}
NOTICES = {"spills": "Text runs into the empty cell beside it"}


@dataclass
class Limits:
    """How far layout changes may go. Sizes are in points; floors are shares of the original."""

    font_floor: float = 0.85  # smallest font, as a share of its original size
    min_size: float = 8.0  # and never below this many points
    margin_floor: float = 0.5  # inner margins down to half
    spacing_floor: float = 0.9  # line spacing down to 90%
    gap: float = 4.0  # space kept between a grown box and its neighbours or the slide's edge
    keep_pages: bool = False  # a Word document may not grow by a page
    spill_ok: bool = True  # Excel text may run into an empty neighbour
    tolerance: float = 1.5
    kinds: tuple[str, ...] = KINDS

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Limits:
        data = dict(data or {})
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "kinds" in known:
            known["kinds"] = tuple(k for k in KINDS if k in set(known["kinds"]))
        return cls(**known)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["kinds"] = list(self.kinds)
        return out

    def floor(self, size: float | None) -> float:
        if not size:
            return self.min_size
        return max(self.min_size, size * self.font_floor)


@dataclass
class Container:
    """Something text has to fit in: a slide shape or table, a Word text box or table cell, a
    Word document's pages, an Excel cell. Geometry is in points."""

    key: str
    fmt: str
    kind: str  # box, grow, shrink, table, textbox, row, pages, cell
    where: dict[str, Any]
    segments: list[int] = field(default_factory=list)
    rect: tuple[float, float, float, float] | None = None
    room: tuple[float, float] = (0.0, 0.0)  # the text's room: width, height
    need: tuple[float, float] = (0.0, 0.0)  # what the text needs
    size: float | None = None
    lines: int = 0
    margins: tuple[float, float, float, float] | None = None
    spacing: float | None = None
    wrap: bool = True
    problem: str | None = None
    note: str = ""
    scale: float = 1.0  # the font scale that would make it fit
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Container:
        data = dict(data)
        for name in ("rect", "room", "need", "margins"):
            if data.get(name) is not None:
                data[name] = tuple(data[name])
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    @property
    def fits(self) -> bool:
        return self.problem is None or self.problem in NOTICES


def font_scale(room: float, need: float, wrapped: bool = True) -> float:
    """The font scale at which text needing ``need`` fits ``room``. Wrapped text shrinks in
    both directions (fewer lines as well as shorter ones), so its height goes with the square
    of the size; text on one line goes with the size."""
    if need <= 0 or room >= need:
        return 1.0
    if room <= 0:
        return 0.0
    share = room / need
    return math.sqrt(share) if wrapped else share


def overlaps(a, b, slack: float = 2.0) -> bool:
    """Whether rectangles (x, y, w, h) overlap by more than ``slack`` points both ways."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return min(ax + aw, bx + bw) - max(ax, bx) > slack and min(ay + ah, by + bh) - max(ay, by) > slack
