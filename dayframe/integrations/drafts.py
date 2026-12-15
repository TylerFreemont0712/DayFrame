"""Drafts by the local AI for the translation workbench (D-132).

The lines the deterministic fill could not translate go to the local model a few at a time, a
scene at a time (D-139): a batch never mixes scenes, and it carries its whole scene (the slide,
cut, sheet or script scene) with each line's speaker and the translations already made, and the
speakers' profiles. Each line's brief comes from the workbench: its speaker and kind, the
glossary's targets (and forms not to use), the closest memory matches, placeholders to keep, a
length limit and, on a slide, in a Word text box or an Excel cell, the room it has there, with the
project's style guide. The model replies with JSON; every usable target is
submitted as a proposal by `ai:<model>`, QA-checked and scored by the workbench, and waits in the
Proposals inbox. Nothing is approved here, and the workbench refuses AI authors that try.

Pure Python, no Qt: it runs in a worker with its own workbench connection and stops between
batches (or mid-answer, through the client's abort) on request.
"""

from __future__ import annotations

import json
import re

from ..translate.errors import ConflictError, TranslateError
from ..translate.fit.room import Rooms
from . import llm

BATCH = 6
MAX_LINES = 500
# Room for the answer after the thinking: LLMLauncher's thinking models stop thinking at 4096 tokens.
MAX_TOKENS = 8192
DRAFT_TIMEOUT = 600
TEMPERATURE = 0.2
MEMORY_FLOOR = 60
MAX_TERMS = 12
MAX_MATCHES = 2
SCENE_LINES = 40  # the most of a scene a batch shows
SCENE_TEXT = 300  # characters of each of its lines
ROOM_FORMATS = ("pptx", "docx", "xlsx")
DOMAINS = {"game": "video games", "business": "business documents"}
DIRECTIONS = {"ja>en": "Japanese into English", "en>ja": "English into Japanese"}
SYSTEM = (
    "You are a professional translator of {domain}, translating {direction}. For every line you "
    "are given, write the translation a careful human translator would deliver. Follow the brief "
    "exactly: use the glossary's targets and never the forms it marks as not to use, keep every "
    "placeholder and tag exactly as written, stay within the length limit, and match the speaker "
    "and tone; a speaker_profile says how that character talks. Use the memory matches and the "
    "phrases the owner has used before as references, not as answers to copy. A scene, when given, "
    "is every line of the slide or script scene the lines belong to, in order, with the "
    "translations already made: translate so the scene reads as one, consistent in its terms and "
    "in each speaker's voice. A line's room is the space it has on the page (lines, and characters "
    "a line); keep within it when you can without losing meaning. Reply with one JSON "
    'object only: {{"results": [{{"id": <line id>, "target": "<translation>", "note": "<optional '
    'doubt>"}}]}}, with one result for every line.'
)
RETRY = (
    "That was not one JSON object in the reply format. Reply again with the JSON object only: "
    '{"results": [{"id": …, "target": …}]}.'
)
FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$", re.M)
THINK = re.compile(r"<think>.*?</think>", re.S)


def system_message(direction, kit, style_guide=""):
    text = SYSTEM.format(
        domain=DOMAINS.get(kit, DOMAINS["business"]),
        direction=DIRECTIONS.get(direction, "between Japanese and English"),
    )
    if style_guide.strip():
        text += "\n\nThe project's style guide:\n" + style_guide.strip()[:3000]
    return text


def line_brief(bundle):
    """One line's brief as a small dict the model reads (from Workbench.bundle)."""
    seg, context = bundle["segment"], bundle["context"]
    brief = {"id": seg["id"], "source": seg["source"]}
    if context.get("speaker"):
        brief["speaker"] = context["speaker"]
    if context.get("class"):
        brief["kind"] = context["class"].replace("_", " ")
    for note in (context.get("note"), context.get("notes")):
        if note:
            brief["note"] = str(note)[:400]
            break
    before = [n["source"] for n in bundle["neighbours"] if n["offset"] in (-2, -1)]
    after = [n["source"] for n in bundle["neighbours"] if n["offset"] == 1]
    if before:
        brief["before"] = before
    if after:
        brief["after"] = after
    terms = []
    for hit in bundle["glossary"][:MAX_TERMS]:
        if hit.get("dnt"):
            terms.append({"source": hit["text"], "target": hit["text"], "keep_as_is": True})
        elif hit.get("target"):
            term = {"source": hit["text"], "target": hit["target"]}
            if hit.get("forbidden"):
                term["not"] = list(hit["forbidden"])
            terms.append(term)
    if terms:
        brief["glossary"] = terms
    matches = [m for m in bundle["tm"] if m["similarity"] >= MEMORY_FLOOR][:MAX_MATCHES]
    if matches:
        brief["memory"] = [
            {"source": m["source"], "target": m["target"], "similarity": round(m["similarity"])}
            for m in matches
        ]
    phrases = bundle.get("phrases") or []
    if phrases:
        brief["phrases"] = [{"source": p["source"], "target": p["target"]} for p in phrases]
    character = bundle.get("profile")
    if character:
        voice = {
            k: character[k]
            for k in ("first_person", "addresses", "register", "pronouns", "voice")
            if character.get(k)
        }
        if character.get("samples"):
            voice["sample_lines"] = list(character["samples"])[:3]
        if voice:
            brief["speaker_profile"] = voice
    if bundle["placeholders"]:
        brief["keep"] = bundle["placeholders"]
    if seg.get("max_length"):
        brief["max_length"] = "%d %s" % (seg["max_length"], seg["length_unit"] or "characters")
    return brief


def reply_items(text):
    """{line id: (target, note)} from the model's reply; {} when it has nothing usable.

    Thinking blocks, code fences and text around the object are dropped, and results without a
    target are left out."""
    text = THINK.sub("", text or "")
    text = FENCE.sub("", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return {}
    results = data.get("results") if isinstance(data, dict) else None
    found = {}
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        target, ident = item.get("target"), item.get("id", item.get("segment_id"))
        if (
            isinstance(target, str)
            and target.strip()
            and isinstance(ident, (int, str))
            and str(ident).isdigit()
        ):
            note = item.get("note")
            found[int(ident)] = (
                target.strip(),
                note.strip()[:500] if isinstance(note, str) and note.strip() else None,
            )
    return found


def ask(client, system, briefs, scene=None):
    """The model's usable results for one batch, asking once more after an unusable reply."""
    request = {"scene": scene, "lines": briefs} if scene else {"lines": briefs}
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(request, ensure_ascii=False, indent=1)},
    ]
    for _ in range(2):
        answer = client.chat(messages, temperature=TEMPERATURE, max_tokens=MAX_TOKENS, timeout=DRAFT_TIMEOUT)
        found = reply_items(answer["content"])
        if found:
            return found
        messages += [
            {"role": "assistant", "content": (answer["content"] or "")[:4000]},
            {"role": "user", "content": RETRY},
        ]
    return {}


def scene_batches(wb, segment_ids, size=BATCH):
    """The lines in batches of at most ``size`` that keep to one scene, in document and scene
    order: [(document id, scene label, [line ids])]."""
    wanted, by_document = set(segment_ids), {}
    for sid in segment_ids:
        by_document.setdefault(wb.get_segment(sid)["document_id"], []).append(sid)
    batches = []
    for document_id, ids in by_document.items():
        placed = set()
        for scene in wb.scenes(document_id):
            chosen = [i for i in scene["ids"] if i in wanted]
            placed.update(chosen)
            batches += [
                (document_id, scene["label"], chosen[k : k + size]) for k in range(0, len(chosen), size)
            ]
        rest = [i for i in ids if i not in placed]
        batches += [(document_id, "", rest[k : k + size]) for k in range(0, len(rest), size)]
    return batches


def scene_block(wb, document_id, label, batch_ids):
    """The scene a batch belongs to, for the model: its label and lines (id, speaker, source and
    the translation so far), at most SCENE_LINES of them round the batch."""
    if not label:
        return None
    lines = wb.scene_lines(document_id, batch_ids[0])["lines"]
    if len(lines) > SCENE_LINES:
        at = next((k for k, line in enumerate(lines) if line["id"] == batch_ids[0]), 0)
        start = max(0, min(at - SCENE_LINES // 3, len(lines) - SCENE_LINES))
        lines = lines[start : start + SCENE_LINES]
    shown = []
    for line in lines:
        item = {"id": line["id"], "source": " ".join((line["source"] or "").split())[:SCENE_TEXT]}
        if line.get("speaker"):
            item["speaker"] = line["speaker"]
        if line.get("target"):
            item["translation"] = line["target"][:SCENE_TEXT]
        shown.append(item)
    return {"label": label, "lines": shown}


def with_scene(briefs, scene):
    """Briefs for a batch shown with its scene: the scene replaces each line's neighbours, and
    each speaker's profile is given once, with the scene."""
    if scene is None:
        return briefs
    speakers = {}
    for brief in briefs:
        brief.pop("before", None)
        brief.pop("after", None)
        profile = brief.pop("speaker_profile", None)
        if profile and brief.get("speaker"):
            speakers[brief["speaker"]] = profile
    if speakers:
        scene["speakers"] = speakers
    return briefs


class RoomFinder:
    """Each line's room in its document, reading each document's file once."""

    def __init__(self, wb):
        self.wb, self.rooms = wb, {}

    def __call__(self, segment):
        if segment.get("format") not in ROOM_FORMATS:
            return None
        key = (segment["document_id"], segment["target_lang"])
        if key not in self.rooms:
            try:
                content, profile, _name, _targets = self.wb.export_targets(segment["document_id"])
            except TranslateError:
                content, profile = None, {}
            self.rooms[key] = Rooms(content, profile, segment["target_lang"])
        return self.rooms[key].get(segment)


def todo(wb, project_id, *, document_id=None, segment_ids=None, limit=MAX_LINES):
    """The lines a draft run works on: the chosen ones, or those of the document (or project)
    that have no translation yet or whose source changed; approved and blocked lines and lines
    with a translation proposal waiting are left out."""
    waiting = {
        p["entity_id"]
        for p in wb.list_proposals(project_id, kind="translation", limit=5000)
        if p["entity_id"]
    }
    if segment_ids is not None:
        wanted = set(segment_ids)
        rows = [r for r in wb.rows(project_id, document_id=document_id, limit=20000) if r["id"] in wanted]
    else:
        rows = wb.rows(
            project_id,
            document_id=document_id,
            flags=("needs_translation", "source_changed", "stale"),
            limit=20000,
        )
    lines = [
        r["id"]
        for r in rows
        if r["status"] != "approved" and "blocked" not in r["flags"] and r["id"] not in waiting
    ]
    return lines[:limit], sum(1 for r in rows if r["id"] in waiting)


def draft(wb, client, project_id, segment_ids, *, kit="business", cancelled=lambda: False, progress=None):
    """Draft the given lines as proposals by wb's (AI) actor; returns what happened. kit
    ("game" or "business", from the job's document type) sets the translator's field.

    {"lines": lines asked about, "proposed", "refused": drafts the workbench's checks turned
    down, "unusable": lines without a usable answer, "changed": lines edited meanwhile, "reasons",
    "stopped", "error": a model error after some drafts}. progress(done, total) is called after
    each batch, from the worker thread."""
    style = wb.get_project(project_id)["config"].style_guide
    result = {"lines": len(segment_ids), "proposed": 0, "refused": 0, "unusable": 0, "changed": 0}
    result.update(reasons=[], stopped=False, error="")
    room_of, done = RoomFinder(wb), 0
    for document_id, label, chunk in scene_batches(wb, segment_ids):
        if cancelled():
            result["stopped"] = True
            break
        bundles = {sid: wb.bundle(sid, neighbours=2) for sid in chunk}
        briefs = []
        for bundle in bundles.values():
            brief = line_brief(bundle)
            room = room_of(bundle["segment"])
            if room:
                brief["room"] = room
            briefs.append(brief)
        scene = scene_block(wb, document_id, label, chunk)
        briefs = with_scene(briefs, scene)
        # A project may hold both directions: each line's own source language decides.
        directions = {
            b["segment"]["source_lang"] + ">" + b["segment"]["target_lang"] for b in bundles.values()
        }
        direction = directions.pop() if len(directions) == 1 else ""
        try:
            found = ask(client, system_message(direction, kit, style), briefs, scene)
        except llm.Aborted:
            result["stopped"] = True
            break
        except llm.LocalModelError as exc:
            if not result["proposed"]:
                raise
            result["error"] = str(exc)
            break
        for sid, bundle in bundles.items():
            if sid not in found:
                result["unusable"] += 1
                continue
            target, note = found[sid]
            try:
                wb.submit_translation(sid, target, base_revision=bundle["base_revision"], notes=note)
                result["proposed"] += 1
            except ConflictError:
                result["changed"] += 1
            except TranslateError as exc:
                result["refused"] += 1
                result["reasons"].append(str(exc))
        done += len(chunk)
        if progress:
            progress(done, len(segment_ids))
        if cancelled():
            result["stopped"] = True
            break
    return result


def summary(result, waiting=0):
    """A one-line report for the toast."""
    if not result["lines"]:
        if waiting:
            return "Every line left already has a draft waiting in Proposals."
        return "No lines need drafting here."
    count = result["proposed"]
    parts = ["The local AI drafted %d line%s" % (count, "" if count == 1 else "s")]
    if result["refused"]:
        parts.append("%d turned down by the checks" % result["refused"])
    if result["unusable"]:
        parts.append("%d without a usable answer" % result["unusable"])
    if result["changed"]:
        parts.append("%d changed meanwhile" % result["changed"])
    text = ", ".join(parts) + ". They wait for you in Proposals."
    if result["stopped"]:
        text = "Stopped. " + text
    if result["error"]:
        text += " It stopped early: " + result["error"]
    return text
