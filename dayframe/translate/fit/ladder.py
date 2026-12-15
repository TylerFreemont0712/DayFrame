"""The order in which the fit run tries changes, and how far each goes (D-139).

For each container with a problem the steps are tried in order, each once per run: spacing and
margins, then the box (a slide shape grows into free space below or above it and then widens; a
Word text box grows; a fixed Word row may grow; an Excel column widens or the cell wraps), then
the font, down to its floor, and last shorter wording by the local AI. The effect of each step is
estimated (wrapped text needs height in proportion to its length and to the square of its size),
so one round can take several steps for a container; Office then measures again. Wording always
waits for a fresh measurement, so the AI is told how much room is really left. Floors count from
the original sizes, so accepted changes from earlier runs are not shrunk again past them.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .layout import Change
from .model import Container, Limits, font_scale, overlaps

ORDER = ("spacing", "box", "font", "wording")
# How much a Word text box may grow, as a share of its own height.
WORD_BOX_GROWTH = 1.6
# A slide shape keeps this share of the slide's width or height from its edges.
EDGE = 0.05


def _pt(value: float) -> str:
    return "%g pt" % round(float(value), 1)


@dataclass
class Estimate:
    """Where a container stands as steps are taken, in points."""

    room_w: float
    room_h: float
    need_w: float
    need_h: float
    wrap: bool
    scale: float = 1.0  # font scale taken so far in this run

    @classmethod
    def of(cls, c: Container) -> Estimate:
        return cls(c.room[0], c.room[1], c.need[0], c.need[1], c.wrap)

    def fits(self, c: Container, limits: Limits) -> bool:
        if c.kind == "shrink" or (c.fmt == "xlsx" and c.extra.get("shrink")):
            needed = font_scale(self.room_h, self.need_h, self.wrap)
            if not self.wrap:
                needed = min(needed, font_scale(self.room_w, self.need_w, False))
            return needed >= limits.font_floor
        tol = limits.tolerance
        return self.need_h <= self.room_h + tol and (self.wrap or self.need_w <= self.room_w + tol)

    def widen(self, new_room_w: float) -> None:
        """Wrapped text in a wider box takes fewer lines."""
        if self.wrap and self.room_w > 0 and new_room_w > self.room_w:
            self.need_h *= self.room_w / new_room_w
        self.room_w = new_room_w


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    wording: list[dict[str, Any]] = field(default_factory=list)


def plan(problems: list[Container], limits: Limits, tried: dict, prior: dict | None = None) -> Plan:
    """The next changes for ``problems``. ``tried`` (container key → kinds) is updated so each
    step is taken once; ``prior`` gives each container's accepted font scale from earlier
    runs ({"scale", "spacing"}), so floors count from the original."""
    prior = prior or {}
    out = Plan()
    for c in problems:
        done = tried.setdefault(c.key, set())
        est = Estimate.of(c)
        before = prior.get(c.key) or {}
        took = False
        for kind in ORDER:
            if kind in done or kind not in limits.kinds:
                continue
            if kind == "wording":
                if took:
                    break  # measure the layout steps first
                done.add(kind)
                request = wording_request(c, est)
                if request:
                    out.wording.append(request)
                break
            done.add(kind)
            change = STEPS[c.fmt](kind, c, est, limits, before)
            if change is not None:
                out.changes.append(change)
                took = True
            if est.fits(c, limits):
                break
    return out


def wording_request(c: Container, est: Estimate) -> dict[str, Any] | None:
    """How much shorter the container's text should be: the share of its length that fits."""
    if c.kind == "pages" or not c.segments:
        return None
    if est.wrap and est.need_h > 0:
        share = est.room_h / est.need_h
    elif est.need_w > 0:
        share = est.room_w / est.need_w
    else:
        return None
    if c.kind == "shrink":  # PowerPoint shrinks the rest: aim for the floor, not a full fit
        share = min(1.0, share / 0.85**2)
    share = max(0.4, min(0.95, share * 0.95))
    return {"container": c.key, "segments": list(c.segments), "share": round(share, 3), "note": c.note}


# ----------------------------------------------------------------------------- spacing


def _spacing(c: Container, est: Estimate, limits: Limits, before: dict) -> dict[str, Any] | None:
    if before.get("spacing"):
        return None  # already tightened in an earlier run
    values, notes = {}, []
    margins = c.margins
    if margins is None and c.kind == "table":
        cell = next(iter(c.extra.get("cells") or ()), None)
        margins = tuple(cell["margins"]) if cell and cell.get("margins") else None
    if margins and any(m > 0.5 for m in margins):
        tight = [round(m * limits.margin_floor, 2) for m in margins]
        values["margins"] = tight
        if c.kind != "table":
            est.room_h += (margins[1] - tight[1]) + (margins[3] - tight[3])
            est.widen(est.room_w + (margins[0] - tight[0]) + (margins[2] - tight[2]))
        notes.append("margins %s → %s" % (_pt(max(margins)), _pt(max(tight))))
    spacing = c.spacing if c.spacing and c.spacing < 3 else 1.0
    if est.wrap and spacing > limits.spacing_floor + 0.01:
        values["line_spacing"] = limits.spacing_floor
        est.need_h *= limits.spacing_floor / spacing
        notes.append("line spacing %d%% → %d%%" % (round(spacing * 100), round(limits.spacing_floor * 100)))
    if not values:
        return None
    return {"values": values, "note": "Tighter " + ", ".join(notes)}


# ----------------------------------------------------------------------------- PowerPoint


def _free_above(rect, others, gap, edge):
    x, y, w, h = rect
    limit = edge
    for o in others:
        ox, oy, ow, oh = o
        if overlaps(rect, o) or oy + oh > y + 1:
            continue
        if min(x + w, ox + ow) - max(x, ox) > 2:
            limit = max(limit, oy + oh + gap)
    return max(0.0, y - limit)


def _free_below(rect, others, slide_h, gap, edge):
    x, y, w, h = rect
    limit = slide_h - edge
    for o in others:
        ox, oy, ow, oh = o
        if overlaps(rect, o) or oy < y + h - 1:
            continue
        if min(x + w, ox + ow) - max(x, ox) > 2:
            limit = min(limit, oy - gap)
    return max(0.0, limit - (y + h))


def _free_sides(rect, others, slide_w, gap, edge):
    x, y, w, h = rect
    left, right = min(x, edge), max(x + w, slide_w - edge)
    for o in others:
        ox, oy, ow, oh = o
        if overlaps(rect, o) or min(y + h, oy + oh) - max(y, oy) <= 2:
            continue
        if ox + ow <= x + 1:
            left = max(left, ox + ow + gap)
        elif ox >= x + w - 1:
            right = min(right, ox - gap)
    return max(0.0, x - left), max(0.0, right - (x + w))


def _slide_box(c: Container, est: Estimate, limits: Limits) -> dict[str, Any] | None:
    """Grow a slide shape down into free space; when that is not enough, widen it (to the right
    first, so left edges stay lined up) and size its height to what the wider box needs; move it
    up last. It keeps a margin of 5% of the slide from the edges."""
    if not c.extra.get("top") or c.rect is None:
        return None
    slide_w, slide_h = c.extra.get("slide") or (0, 0)
    others = [tuple(o) for o in c.extra.get("others") or ()]
    x, y, w, h = c.rect
    gap = limits.gap
    edge_x, edge_y = max(gap, slide_w * EDGE), max(gap, slide_h * EDGE)
    up = _free_above(c.rect, others, gap, edge_y)
    if c.kind == "table":
        # A table grows by itself; it can only move up into free space.
        short = c.need[1] - est.room_h
        if up <= 1 or short <= 0:
            return None
        move = min(up, short + 1)
        est.room_h += move
        return {"values": {"rect": [x, round(y - move, 2), w, h]}, "note": "Moved up %s" % _pt(move)}
    margins = c.margins or (0, 0, 0, 0)
    pad_h, pad_w = margins[1] + margins[3], margins[0] + margins[2]
    down = _free_below(c.rect, others, slide_h, gap, edge_y)
    tallest = h + down + up
    notes = []
    new_x, new_w = x, w
    if est.need_h + pad_h + 1 > h + down and (est.wrap or est.need_w > est.room_w):
        left, right = _free_sides((x, y - up, w, tallest), others, slide_w, gap, edge_x)
        if left + right > 2:
            if est.wrap:
                # Wide enough to fit where it stands; moving up is the last resort.
                wanted = est.room_w * est.need_h / max(1.0, h + down - pad_h) - est.room_w
            else:
                wanted = est.need_w - est.room_w
            wanted = max(0.0, min(left + right, wanted + 2))
            take_right = min(right, wanted)
            take_left = min(left, wanted - take_right)
            new_x, new_w = x - take_left, w + take_left + take_right
            if new_w > w + 1:
                notes.append("%s → %s wide" % (_pt(w), _pt(new_w)))
                est.widen(new_w - pad_w)
    need = est.need_h + pad_h + 1
    new_y, new_h = y, h
    if need > h:
        new_h = h + min(down, need - h)
        lift = min(up, need - new_h)
        new_y, new_h = y - lift, new_h + lift
        if new_h > h + 1:
            notes.insert(0, "%s → %s high" % (_pt(h), _pt(new_h)))
        if lift > 1:
            notes.append("moved up %s" % _pt(lift))
    est.room_h = new_h - pad_h
    if not notes:
        return None
    return {
        "values": {"rect": [round(v, 2) for v in (new_x, new_y, new_w, new_h)]},
        "note": "Box " + ", ".join(notes),
    }


def _font(c: Container, est: Estimate, limits: Limits, before: dict) -> dict[str, Any] | None:
    size = c.size
    if not size or c.kind == "shrink" or (c.fmt == "xlsx" and c.extra.get("shrink")):
        return None  # Office shrinks these itself
    earlier = float(before.get("scale") or 1.0)
    original = size / earlier
    lowest = limits.floor(original) / size
    if lowest >= 0.995:
        return None
    needed = font_scale(est.room_h, est.need_h, est.wrap)
    if not est.wrap or c.fmt == "xlsx" and not c.wrap:
        needed = min(needed, font_scale(est.room_w, est.need_w, False))
    scale = max(lowest, min(1.0, needed * 0.98))
    if scale >= 0.995:
        return None
    new = math.floor(size * scale * 2) / 2
    scale = new / size
    if est.wrap:
        est.need_h *= scale * scale
    else:
        est.need_w *= scale
        est.need_h *= scale
    return {
        "values": {"scale": round(scale, 4), "base": size},
        "note": "Font %s → %s" % (_pt(size), _pt(new)),
    }


def _pptx_step(kind, c, est, limits, before):
    if kind == "spacing":
        found = _spacing(c, est, limits, before)
    elif kind == "box":
        found = _slide_box(c, est, limits)
    else:
        found = _font(c, est, limits, before)
    return _change(c, kind, found)


# ----------------------------------------------------------------------------- Word


def _word_step(kind, c, est, limits, before):
    found = None
    if kind == "spacing" and c.kind in ("textbox", "pages"):  # a row only needs to grow
        found = _spacing(c, est, limits, before)
        if found and c.kind == "pages":
            found["values"].pop("margins", None)
            found["values"]["paragraphs"] = c.extra.get("paragraphs") or []
    elif kind == "box" and c.kind == "textbox" and c.rect:
        pad = (c.margins or (0, 0, 0, 0))[1] + (c.margins or (0, 0, 0, 0))[3]
        height = min(c.rect[3] * WORD_BOX_GROWTH, est.need_h + pad + 2)
        if height > c.rect[3] + 1:
            est.room_h = height - pad
            found = {
                "values": {"height": round(height, 2)},
                "note": "Text box %s → %s high" % (_pt(c.rect[3]), _pt(height)),
            }
    elif kind == "box" and c.kind == "row":
        est.room_h = est.need_h
        found = {
            "values": {"rule": "atLeast"},
            "note": "The row grows with its text instead of staying %s" % _pt(c.room[1]),
        }
    elif kind == "font":
        found = _font(c, est, limits, before)
        if found and c.kind == "pages":
            found["values"]["paragraphs"] = c.extra.get("paragraphs") or []
    return _change(c, kind, found)


# ----------------------------------------------------------------------------- Excel


def _excel_step(kind, c, est, limits, before):
    found = None
    if kind == "box":
        one, wrapped = float(c.extra.get("one") or 0), float(c.extra.get("wrapped") or 0)
        chars, width = float(c.extra.get("chars") or 0), float(c.extra.get("width") or 0)
        per_char = width / chars if chars else 0
        if c.wrap:
            est.room_h = est.need_h + 2
            found = {
                "values": {"height": round(est.need_h + 2, 2)},
                "note": "Row %s → %s high" % (_pt(c.room[1]), _pt(est.need_h + 2)),
            }
        elif one <= c.room[0] * 2.5 and per_char:
            extra = one - c.room[0] + 6
            new_chars = round(chars + extra / per_char + 0.5, 1)
            est.room_w = c.room[0] + extra
            found = {
                "values": {"width": new_chars},
                "note": "Column %g → %g characters wide" % (round(chars, 1), new_chars),
            }
        elif wrapped:
            est.wrap, est.room_h, est.need_h = True, wrapped + 2, wrapped
            found = {
                "values": {"wrap": True, "height": round(wrapped + 2, 2)},
                "note": "Wrapped, row %s → %s high" % (_pt(c.room[1]), _pt(wrapped + 2)),
            }
    elif kind == "font":
        found = _font(c, est, limits, before)
    return _change(c, kind, found)


def _change(c: Container, kind: str, found: dict[str, Any] | None) -> Change | None:
    if not found:
        return None
    return Change(c.key, c.fmt, kind, dict(c.where), found["values"], note=found["note"])


STEPS = {"pptx": _pptx_step, "docx": _word_step, "xlsx": _excel_step}


def merge(changes: list[Change]) -> list[Change]:
    """One change per container and kind, the last one made: what a run stores."""
    last: dict[tuple[str, str, int | None], Change] = {}
    for change in changes:
        last[(change.container, change.kind, change.segment_id)] = change
    return list(last.values())


def prior_of(accepted: list[Change]) -> dict[str, dict[str, Any]]:
    """Each container's font scale and whether its spacing was tightened, from accepted changes."""
    out: dict[str, dict[str, Any]] = defaultdict(dict)
    for change in accepted:
        if change.kind == "font" and change.values.get("scale"):
            out[change.container]["scale"] = out[change.container].get("scale", 1.0) * float(
                change.values["scale"]
            )
        elif change.kind == "spacing":
            out[change.container]["spacing"] = True
    return dict(out)
