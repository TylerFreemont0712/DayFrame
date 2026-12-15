"""How much room a line has on its slide, in its Word text box or in its Excel cell (D-139).

A rough count for the translator's brief, read from the original file without Office: the box's
inner width and height and the font size give lines and characters a line, at about half an em
a character for English and a full em for Japanese. Lines that flow (Word body text, a growing
shape, a table) have no line limit. The fit run measures exactly afterwards; this only keeps the
first draft close to the space it has.
"""

from __future__ import annotations

import io
from typing import Any

from .. import preview as P

EM = {"en": 0.5, "ja": 1.0}  # an average character's width, in ems
LEADING = 1.2  # a line's height, in font sizes


class Rooms:
    """Rooms of one document's lines, reading the file once."""

    def __init__(self, content: bytes | None, profile: dict[str, Any], target_lang: str):
        self.content, self.profile = content, profile
        self.fmt = str(profile.get("format") or "")
        self.em = EM.get(target_lang, 0.5)
        self.target_lang = target_lang
        self._shapes: dict[tuple[int, int], dict[str, Any]] | None = None

    def get(self, segment: dict[str, Any]) -> dict[str, Any] | None:
        """{"lines", "characters_per_line", "shared_with"?, "note"?} or None when the line's room
        is not limited or not known."""
        locator = segment.get("locator") or {}
        if not self.content:
            return None
        try:
            if self.fmt == "pptx" and "slide" in locator and "shape" in locator and not locator.get("notes"):
                return self._slide(locator)
            if self.fmt == "docx" and "p" in locator:
                return self._word(segment)
            if self.fmt == "xlsx" and "sheet" in locator:
                return self._excel(segment)
        except Exception:  # noqa: BLE001 - a file this cannot read simply gives no room
            return None
        return None

    def _per_line(self, width_pt: float, size: float) -> int:
        return max(1, int(width_pt / (size * self.em)))

    # PowerPoint ------------------------------------------------------------------------------

    def _slide(self, locator: dict[str, Any]) -> dict[str, Any] | None:
        if "row" in locator:
            return None  # a table row grows with its text
        if self._shapes is None:
            self._shapes = self._read_slides()
        shape = self._shapes.get((int(locator["slide"]), int(locator["shape"])))
        if shape is None:
            return None
        left, top, right, bottom = (v / P.EMU_PER_PT for v in shape["inset"])
        width = shape["w"] - left - right
        room: dict[str, Any] = {"characters_per_line": self._per_line(width, shape["size"])}
        if shape["fit"] != "grow":
            room["lines"] = max(1, int((shape["h"] - top - bottom) / (shape["size"] * LEADING)))
        if shape["paragraphs"] > 1:
            room["shared_with"] = shape["paragraphs"] - 1
        if shape["fit"] == "shrink":
            room["note"] = "PowerPoint shrinks the text when it does not fit, down to a point"
        elif shape["fit"] == "grow":
            room["note"] = "the shape grows with its text, into what is below it"
        return room

    def _read_slides(self) -> dict[tuple[int, int], dict[str, Any]]:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(self.content))
        found = {}
        for number, slide in enumerate(prs.slides, start=1):
            for shape in P._flat(slide.shapes):
                if (
                    shape.width is None
                    or not getattr(shape, "has_text_frame", False)
                    or not shape.has_text_frame
                ):
                    continue
                body = shape.text_frame._txBody.find(P._a("bodyPr"))
                found[(number, int(shape.shape_id))] = {
                    "w": shape.width / P.EMU_PER_PT, "h": shape.height / P.EMU_PER_PT, "inset": P._inset(body),
                    "size": P._slide_size(shape, P._role(shape)), "fit": P._fit_mode(body, shape),
                    "paragraphs": sum(1 for p in shape.text_frame.paragraphs if P._plain(p).strip()),
                }  # fmt: skip
        return found

    # Word and Excel --------------------------------------------------------------------------

    def _word(self, segment: dict[str, Any]) -> dict[str, Any] | None:
        sketch = P.page(self.content, segment, "", ([], []))
        if sketch.get("height_pt") is None:
            return None  # body text and table cells flow onto more lines
        size = float(sketch["size"])
        return {
            "lines": max(1, int(sketch["height_pt"] / (size * LEADING))),
            "characters_per_line": self._per_line(sketch["width_pt"], size),
            "note": "a text box",
        }

    def _excel(self, segment: dict[str, Any]) -> dict[str, Any] | None:
        sketch = P.cell(self.content, self.profile, segment, "")
        column = next((c for c in sketch["columns"] if c["current"]), None)
        if column is None:
            return None
        # Column widths count the default font's digits: about one English letter, half a
        # Japanese character.
        per_line = column["width"] * 11 / max(6.0, column["size"])
        if self.target_lang == "ja":
            per_line /= 2
        room: dict[str, Any] = {"characters_per_line": max(1, int(per_line))}
        if column["wrap"] and sketch.get("height_pt"):
            room["lines"] = max(1, int(sketch["height_pt"] / (column["size"] * 1.3)))
        elif not column["wrap"]:
            room["lines"] = 1
        return room
