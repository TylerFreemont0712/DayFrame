"""JSON string tables: flat or nested objects (and arrays) of strings.

Keys are dotted paths (``menu.start``; array items as ``list[0]``). With
``json_source_field`` set, objects holding that field are units (``{"ja": …, "en": …}``)
and the target goes into ``json_target_field``. Export re-serialises with the original
indentation, so a file in canonical ``json.dumps`` layout round-trips byte for byte.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..errors import ValidationError
from ..formats.base import ExtractedSegment, ExtractResult, FormatProfile, encode_like
from ..text.encoding import decode_bytes
from ..text.unicode_ranges import contains_japanese

_IDENT = re.compile(r"^[\w./\\:\-#]+$")


def _path_key(path: list[str | int]) -> str:
    out = ""
    for part in path:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            escaped = part.replace("\\", "\\\\").replace(".", "\\.")
            out += ("." if out else "") + escaped
    return out


def _translatable(text: str, lang: str) -> bool:
    if not text.strip():
        return False
    if lang == "ja":
        return contains_japanese(text)
    if contains_japanese(text):
        return False
    letters = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if letters < 2:
        return False
    return not (
        " " not in text.strip()
        and _IDENT.match(text)
        and any(c in text for c in "_/\\.")
        and not text[:1].isupper()
    )


def _detect_indent(text: str) -> int | None:
    lines = text.splitlines()
    if len(lines) <= 1:
        return None
    for line in lines[1:]:
        stripped = line.lstrip(" ")
        if stripped and len(stripped) != len(line):
            return len(line) - len(stripped)
    return None


def extract(data: bytes, filename: str, profile: FormatProfile, source_lang: str) -> ExtractResult:
    decoded = decode_bytes(data)
    try:
        root = json.loads(decoded.text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid JSON: {exc}") from exc
    segments: list[ExtractedSegment] = []
    sfield, tfield = profile.json_source_field, profile.json_target_field

    def walk(node: Any, path: list[str | int]) -> None:
        if isinstance(node, dict):
            if sfield and isinstance(node.get(sfield), str):
                source = node[sfield]
                if _translatable(source, source_lang):
                    target = node.get(tfield) if tfield else None
                    segments.append(
                        ExtractedSegment(
                            key=_path_key(path) or "(root)",
                            source=source,
                            locator={"path": list(path), "field": tfield},
                            target=target if isinstance(target, str) and target else None,
                            speaker=node.get("speaker") if isinstance(node.get("speaker"), str) else None,
                            notes=node.get("note") or node.get("notes")
                            if isinstance(node.get("note") or node.get("notes"), str)
                            else None,
                        )
                    )
                return
            for k, v in node.items():
                walk(v, [*path, str(k)])
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, [*path, i])
        elif isinstance(node, str) and _translatable(node, source_lang):
            segments.append(
                ExtractedSegment(key=_path_key(path) or "(root)", source=node, locator={"path": list(path)})
            )

    walk(root, [])
    resolved = profile.to_dict()
    resolved.update(
        {
            "format": "json",
            "indent": _detect_indent(decoded.text),
            "trailing_newline": decoded.text.endswith("\n"),
        }
    )
    return ExtractResult("json", segments, resolved, decoded.encoding, [])


def render(data: bytes, profile: dict[str, Any], targets: list[tuple[dict[str, Any], str]]) -> bytes:
    decoded = decode_bytes(data)
    root = json.loads(decoded.text)
    for locator, text in targets:
        path = locator["path"]
        node = root
        for part in path[:-1]:
            node = node[part]
        field = locator.get("field")
        if field:
            container = node[path[-1]] if path else root
            container[field] = text
        elif path:
            node[path[-1]] = text
        else:
            root = text
    indent = profile.get("indent")
    out = json.dumps(root, ensure_ascii=False, indent=indent)
    if profile.get("trailing_newline"):
        out += "\n"
    if "\r\n" in decoded.text:
        out = out.replace("\n", "\r\n")
    return encode_like(data, out, decoded.encoding)
