"""Draft translations with the local model into LocForge (D-097).

The lines of a job's document that still need translating, and have no proposal waiting, go
to the local model in LocForge work packets of a few lines each. A packet carries LocForge's
own rules, glossary hits, neighbouring lines and reply schema, so the model gets the same
brief Claude would. Its JSON reply goes back with `packet import` as claude:dayframe-local:
every draft lands in LocForge's proposals inbox for review, and nothing is approved here.
Pure Python, no Qt and no SQLite; it runs in a worker and stops between packets on request.
"""

from __future__ import annotations

import json
import re

from . import llm
from .locforge import LOCAL_AI_ACTOR

BATCH = 8
MAX_LINES = 200
MAX_TOKENS = 4096
DRAFT_TIMEOUT = 600
TEMPERATURE = 0.2
DOMAINS = {"game": "video games", "business": "business documents"}
DIRECTIONS = {"ja>en": "Japanese into English", "en>ja": "English into Japanese"}
SYSTEM = (
    "You are a professional translator of {domain}, translating {direction}. Translate every item "
    "of the LocForge work packet you are given and follow its rules exactly: glossary targets, "
    "placeholders and tags, length limits, speaker and tone. Reply with one JSON object only, in "
    "the packet's reply schema, with one result for every item."
)
RETRY = (
    "That was not one JSON object in the reply schema. Reply again with the JSON object only: "
    '{"packet_id": …, "results": [{"segment_id": …, "source_hash": …, "target": …}]}.'
)
FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$", re.M)


def system_message(direction, kit):
    return SYSTEM.format(
        domain=DOMAINS.get(kit, DOMAINS["business"]),
        direction=DIRECTIONS.get(direction, "between Japanese and English"),
    )


def reply_json(text, packet_id):
    """The model's reply as the JSON LocForge imports, or None when it has no usable result.

    Code fences and text around the object are dropped, the packet id is set (models
    sometimes change it) and results without a target are left out."""
    text = FENCE.sub("", (text or "").strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return None
    results = [
        r
        for r in data["results"]
        if isinstance(r, dict)
        and isinstance(r.get("target"), str)
        and r["target"].strip()
        and "segment_id" in r
    ]
    if not results:
        return None
    return json.dumps({**data, "packet_id": packet_id, "results": results}, ensure_ascii=False)


def ask(client, packet, direction, kit):
    """The model's usable reply to one packet, asking once more after an unusable one."""
    messages = [
        {"role": "system", "content": system_message(direction, kit)},
        {"role": "user", "content": packet["markdown"]},
    ]
    for _ in range(2):
        answer = client.chat(messages, temperature=TEMPERATURE, max_tokens=MAX_TOKENS, timeout=DRAFT_TIMEOUT)
        reply = reply_json(answer["content"], packet["id"])
        if reply:
            return reply
        messages += [
            {"role": "assistant", "content": (answer["content"] or "")[:4000]},
            {"role": "user", "content": RETRY},
        ]
    return None


def draft(
    lf, client, project, document, direction, kit, cancelled=lambda: False, progress=None, limit=MAX_LINES
):
    """Draft up to limit lines of a document; returns what happened.

    {"lines": lines sent, "waiting": lines skipped because a proposal waits, "accepted",
    "rejected", "queries", "unusable": lines the model gave no usable answer for, "reasons":
    LocForge's reasons for rejections, "stopped", "error": a model error after some drafts}.
    progress(done, total) is called after each packet, from the worker thread.
    """
    waiting = lf.pending_segments(project)
    rows = lf.queue(project, document, limit=limit + len(waiting))
    todo = [row["id"] for row in rows if row["id"] not in waiting][:limit]
    result = {
        "lines": len(todo),
        "waiting": sum(1 for row in rows if row["id"] in waiting),
        "accepted": 0,
        "rejected": 0,
        "queries": 0,
        "unusable": 0,
        "reasons": [],
        "stopped": False,
        "error": "",
    }
    for start in range(0, len(todo), BATCH):
        if cancelled():
            result["stopped"] = True
            break
        chunk = todo[start : start + BATCH]
        packet = lf.packet(project, document, segments=chunk)
        try:
            reply = ask(client, packet, direction, kit)
        except llm.Aborted:
            result["stopped"] = True
            break
        except llm.LocalModelError as exc:
            if not result["accepted"]:
                raise
            result["error"] = str(exc)
            break
        if cancelled():
            result["stopped"] = True
            break
        if reply is None:
            result["unusable"] += len(chunk)
        else:
            imported = lf.import_reply(reply, LOCAL_AI_ACTOR)
            for key in ("accepted", "rejected", "queries"):
                result[key] += imported[key]
            result["reasons"] += [r for r in imported["reasons"] if r]
        if progress:
            progress(min(start + BATCH, len(todo)), len(todo))
    return result


def summary(result):
    """A one-line report for the toast."""
    if not result["lines"]:
        if result["waiting"]:
            return "Every line left already has a proposal waiting in LocForge."
        return "No lines need translating in this document."
    parts = ["Local AI drafted %d line%s" % (result["accepted"], "" if result["accepted"] == 1 else "s")]
    if result["rejected"]:
        parts.append("%d rejected by LocForge's checks" % result["rejected"])
    if result["unusable"]:
        parts.append("%d without a usable answer" % result["unusable"])
    if result["queries"]:
        parts.append("%d question%s" % (result["queries"], "" if result["queries"] == 1 else "s"))
    text = ", ".join(parts) + ". Review them in LocForge's proposals inbox."
    if result["stopped"]:
        text = "Stopped. " + text
    if result["error"]:
        text += " It stopped early: " + result["error"]
    return text
