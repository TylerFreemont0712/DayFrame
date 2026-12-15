"""The fit run (D-139): make a translated PowerPoint, Word or Excel document fit its layout.

Office measures the document with its translations and the layout the owner already accepted
(officefit.py); the ladder (translate/fit/ladder.py) takes spacing, box and font steps within the
project's limits, and Office measures again, up to ROUNDS times. Lines that still do not fit go
to the local AI, which writes up to three shorter versions within a length budget, keeping the
glossary's terms, placeholders and the speaker's voice; each version is measured in Office and the
least shortened one that fits is kept. Everything is stored as pending changes (wording as
proposals by the AI's actor) and the run ends with pictures of each changed slide, page or cell
before and after, for the owner's review. Pure Python, no Qt: it runs in a worker with its own
workbench connection and can be stopped between steps.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..translate.fit import ladder as LD
from ..translate.fit import layout as L
from ..translate.fit import measure as M
from . import drafts, llm, officefit

ROUNDS = 4
OPTIONS = 3
BATCH = 3  # lines a request: thinking models weigh each version at length
MAX_WORDING = 80
MAX_PICTURES = 24
SYSTEM = (
    "You shorten translations so they fit the space they have on a slide, in a text box or in a "
    "spreadsheet cell. For every line you get its source, its current translation and the most "
    "characters the translation may have. Write up to three shorter versions, from the least to "
    "the most shortened, each within max_characters. Keep the meaning and everything that matters; "
    "drop filler, repetition and words the reader can do without. Use the glossary's targets and "
    "never the forms it marks as not to use, keep every placeholder and tag exactly as written, and "
    "keep the speaker's voice. max_characters is a guide: Office measures the layout afterwards, "
    "so do not count letters one by one. A scene, when given, is every line of the slide or script scene "
    "the lines belong to: keep the shortened lines consistent with it. Reply with one "
    'JSON object only: {"results": [{"id": <line id>, "options": ["<shorter>", "<shorter still>"]}]}.'
)
RETRY = (
    "That was not one JSON object in the reply format. Reply again with the JSON object only: "
    '{"results": [{"id": …, "options": [ … ]}]}.'
)


class Stopped(Exception):
    pass


def group_of(c):
    """Where a container is reviewed: its slide, page or cell, as (sort key, label)."""
    if c.fmt == "pptx":
        number = int(c.where.get("slide") or 0)
        return ("S%05d" % number, "Slide %d" % number)
    if c.fmt == "docx":
        page = int(c.extra.get("page") or 0)
        return ("P%05d" % page, "Page %d" % page if page else "The document")
    row, col = int(c.where.get("row") or 0), int(c.where.get("col") or 0)
    return ("C%s%06d%04d" % (c.where.get("sheet"), row, col), c.key)


def remeasured(current, found, slides=None):
    """The containers after measuring again. Word and Excel are measured whole, and a slide's
    shapes slide by slide; a container measured before that is gone now (a Word row that no
    longer has a fixed height) has no problem left."""
    if slides is None:
        return {c.key: c for c in found}
    kept = {k: c for k, c in current.items() if c.where.get("slide") not in set(slides)}
    kept.update({c.key: c for c in found})
    return kept


class Measurer:
    """Writes the document with given texts and changes and has Office measure it."""

    def __init__(self, wb, document_id, limits, office=officefit):
        self.wb, self.document_id, self.limits, self.office = wb, document_id, limits, office
        self.fmt = wb.fit_format(document_id)
        self.segments = wb.fit_segments(document_id)
        content, self.profile, _doc, _targets = wb.export_targets(document_id)
        self.original = content
        self.original_pages = None
        self.cells = None

    def data(self, texts, changes):
        data, _fmt, _profile = self.wb.fit_bytes(self.document_id, texts=texts)
        return L.apply(self.fmt, data, changes, self.profile)

    def measure(self, texts, changes, *, slides=None, pictures=(), before=None, before_pictures=()):
        """Containers of the document as written; with ``pictures``, also those pictures of it
        and ``before_pictures`` of the ``before`` bytes, in the same Office session."""
        data = self.data(texts, changes)
        files = []
        if self.fmt == "pptx":
            files.append({"data": data, "slides": slides or [], "pictures": list(pictures)})
        elif self.fmt == "docx":
            marked, marks = M.mark_docx(data, self.profile, self.segments)
            files.append({"data": marked, "pictures": list(pictures)})
            if self.limits.keep_pages and self.original_pages is None:
                files.append({"data": self.original, "measure": False})
        else:
            if self.cells is None:
                self.cells = M.xlsx_cells(data, self.profile, self.segments)
            files.append({"data": data, "cells": list(self.cells), "pictures": list(pictures)})
        if before is not None:
            files.append({"data": before, "measure": False, "pictures": list(before_pictures), "cells": []})
        answers = self.office.run(self.fmt, files)
        answer = answers[0]
        if self.fmt == "pptx":
            found = M.pptx_containers(answer, self.segments, self.limits, M.stored_rects(data))
        elif self.fmt == "docx":
            if self.limits.keep_pages and self.original_pages is None and len(answers) > 1:
                self.original_pages = int(answers[1].get("pages") or 0)
            found = M.docx_containers(answer, marks, self.limits, self.original_pages)
            by_id = {s["id"]: s for s in self.segments}
            for c in found:
                if c.kind == "pages":
                    c.extra["paragraphs"] = sorted(
                        {
                            (by_id[s]["locator"]["part"], by_id[s]["locator"]["p"])
                            for s in c.segments
                            if s in by_id
                        }
                    )
        else:
            found = M.xlsx_containers(answer, self.cells, self.limits)
        drawn = {
            "after": answer.get("pictures") or [],
            "before": (answers[-1].get("pictures") or []) if before is not None else [],
        }
        return found, drawn


def excerpt(c, texts, by_id, size=70):
    """The start of a container's text as it was before the run, so the review can say which
    shape, box or cell a change is for."""
    words = " ".join(
        " ".join(str(texts.get(s) or (by_id.get(s) or {}).get("target") or "").split()) for s in c.segments
    ).strip()
    return words if len(words) <= size else words[: size - 1].rstrip() + "…"


def reply_options(text):
    """{line id: [options]} from the model's reply; {} when it has nothing usable."""
    text = drafts.THINK.sub("", text or "")
    text = drafts.FENCE.sub("", text.strip())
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
        ident, options = item.get("id", item.get("segment_id")), item.get("options")
        if isinstance(options, str):
            options = [options]
        if not isinstance(options, list) or not isinstance(ident, (int, str)) or not str(ident).isdigit():
            continue
        clean = [o.strip() for o in options if isinstance(o, str) and o.strip()]
        if clean:
            found[int(ident)] = clean[:OPTIONS]
    return found


def wording_brief(wb, segment_id, current, budget):
    brief = drafts.line_brief(wb.bundle(segment_id, neighbours=3))
    brief.pop("memory", None)
    brief["translation"] = current
    brief["max_characters"] = budget
    return brief


def shorten(wb, client, requests, texts, by_id, cancelled=lambda: False):
    """Ask the local AI for shorter versions, a scene at a time: {line id: [options, least
    shortened first]}."""
    budgets = {}
    for request in requests:
        for sid in request["segments"]:
            current = texts.get(sid) or (by_id.get(sid) or {}).get("target")
            budget = max(1, int(len(current or "") * request["share"]))
            if current and budget < len(current):
                budgets[sid] = (current, budget)
    wanted = [sid for sid in budgets][:MAX_WORDING]
    found = {}
    for document_id, label, chunk in drafts.scene_batches(wb, wanted, BATCH):
        if cancelled():
            raise Stopped()
        briefs = [wording_brief(wb, sid, *budgets[sid]) for sid in chunk]
        scene = drafts.scene_block(wb, document_id, label, chunk)
        if scene is not None:
            for line in scene["lines"]:  # the scene as it reads with the run's changes so far
                if line["id"] in texts:
                    line["translation"] = texts[line["id"]]
        request = {"scene": scene, "lines": drafts.with_scene(briefs, scene)} if scene else {"lines": briefs}
        messages = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(request, ensure_ascii=False, indent=1)},
        ]
        for _ in range(2):
            answer = client.chat(
                messages,
                temperature=drafts.TEMPERATURE,
                max_tokens=drafts.MAX_TOKENS,
                timeout=drafts.DRAFT_TIMEOUT,
            )
            got = reply_options(answer["content"])
            if got:
                found.update({k: v for k, v in got.items() if k in set(chunk)})
                break
            messages += [
                {"role": "assistant", "content": (answer["content"] or "")[:4000]},
                {"role": "user", "content": RETRY},
            ]
    return found


def fit_document(wb, document_id, *, client=None, office=officefit, cancelled=lambda: False, progress=None,
                 pictures_dir=None, use_drafts=False):  # fmt: skip
    """Run the fit for one document as wb's actor and store its changes for review. Returns the
    run's summary. ``client`` is the local AI (None: layout steps only); ``progress(text)`` is
    called from the worker between steps; ``pictures_dir`` receives the review's pictures. With
    ``use_drafts`` the drafts waiting in Proposals are measured in place of the lines' current
    translations (as after Draft with local AI); a shorter wording of a draft replaces it."""
    fmt = wb.fit_format(document_id)
    if fmt is None:
        raise ValueError("Only PowerPoint, Word and Excel documents can be fitted.")
    project_id = wb.get_document(document_id)["project_id"]
    limits = wb.fit_limits(project_id)
    run = wb.start_fit_run(document_id, limits)
    say = progress or (lambda text: None)
    summary = {"format": fmt, "rounds": 0, "changes": 0, "wording": 0, "refused": [], "no_ai": 0, "left": []}
    status, base = "done", {}
    try:
        m = Measurer(wb, document_id, limits, office)
        by_id = {s["id"]: s for s in m.segments}
        prior = LD.prior_of(wb.fit_layout(document_id))
        base = wb.fit_drafts(document_id) if use_drafts else {}
        summary["drafts"] = len(base)
        texts, changes, wording, tried = dict(base), [], [], {}
        say("Measuring in %s…" % officefit.FORMATS[fmt])
        found, _drawn = m.measure(texts, changes)
        current = {c.key: c for c in found}
        seen = dict(current)  # every container measured, as last measured: where changes are shown
        summary["before"] = [c.to_dict() for c in found if c.problem]
        for round_ in range(ROUNDS):
            if cancelled():
                raise Stopped()
            problems = M.problems(list(current.values()))
            if not problems:
                break
            summary["rounds"] = round_ + 1
            step = LD.plan(problems, limits, tried, prior)
            changes += step.changes
            if step.wording and client is None:
                summary["no_ai"] += sum(len(r["segments"]) for r in step.wording)
            elif step.wording:
                count = sum(len(r["segments"]) for r in step.wording)
                say("The local AI is shortening %d line%s…" % (count, "" if count == 1 else "s"))
                try:
                    options = shorten(wb, client, step.wording, texts, by_id, cancelled)
                except llm.LocalModelError as exc:
                    # The layout changes still stand; the lines are reported as left.
                    summary["error"], client = str(exc), None
                    summary["no_ai"] += count
                    options = {}
                if options:
                    wording += choose(
                        m, step.wording, options, texts, changes, current, by_id, cancelled, say
                    )
            elif not step.changes:
                break
            if cancelled():
                raise Stopped()
            say("Measuring again (round %d)…" % (round_ + 2))
            slides = sorted({c.where["slide"] for c in problems}) if fmt == "pptx" else None
            found, _drawn = m.measure(texts, changes, slides=slides)
            current = remeasured(current, found, slides)
            seen.update(current)
    except Stopped:
        status = "stopped"
    except llm.Aborted:
        status = "stopped"
    except Exception:
        wb.finish_fit_run(run["id"], "failed", summary)
        raise
    layout = LD.merge(changes)
    places = {}
    for c in seen.values():
        sort, label = group_of(c)
        places[c.key] = {
            "group": sort,
            "label": label,
            "text": excerpt(c, base, by_id),
            **({"slide": c.where["slide"]} if fmt == "pptx" else {}),
        }
    result = wb.add_fit_changes(run["id"], layout + wording, places)
    summary["changes"] = len(result["added"])
    summary["wording"] = sum(1 for r in result["added"] if r["kind"] == "wording")
    summary["refused"] = [
        {"container": ch.container, "segment": ch.segment_id, "reason": why} for ch, why in result["refused"]
    ]
    summary["left"] = [c.to_dict() for c in M.problems(list(current.values()))]
    summary["notices"] = [c.to_dict() for c in M.notices(list(current.values()))]
    if pictures_dir is not None and result["added"] and status == "done":
        try:
            say(
                "Drawing the %s before and after…" % {"pptx": "slides", "docx": "pages", "xlsx": "cells"}[fmt]
            )
            summary["pictures"] = draw(
                m, run["id"], result["added"], seen, texts, changes, Path(pictures_dir), base
            )
        except Exception as exc:  # the review still works from the list of changes
            summary["pictures_error"] = str(exc)
    wb.finish_fit_run(run["id"], status, summary)
    return summary


def choose(m, requests, options, texts, changes, current, by_id, cancelled, say):
    """Measure the AI's versions, least shortened first, and keep for each container the first
    that fits (or the shortest when none does). Returns the wording changes; ``texts`` is updated."""
    wanted = [r for r in requests if any(s in options for s in r["segments"])]
    chosen = {}
    for k in range(OPTIONS):
        if cancelled():
            raise Stopped()
        trial = dict(texts)
        open_ = [r for r in wanted if r["container"] not in chosen]
        if not open_:
            break
        for r in open_:
            for sid in r["segments"]:
                if sid in options:
                    trial[sid] = options[sid][min(k, len(options[sid]) - 1)]
        say("Measuring the shorter versions (%d of %d)…" % (k + 1, OPTIONS))
        slides = sorted({current[r["container"]].where["slide"] for r in open_}) if m.fmt == "pptx" else None
        found, _drawn = m.measure(trial, changes, slides=slides)
        fits = {c.key for c in found if c.fits}
        for r in open_:
            if r["container"] in fits or k == OPTIONS - 1:
                chosen[r["container"]] = {s: trial[s] for s in r["segments"] if s in options}
    out = []
    for r in wanted:
        c = current[r["container"]]
        for sid, text in (chosen.get(r["container"]) or {}).items():
            before = texts.get(sid) or by_id[sid]["target"] or ""
            if text == before:
                continue
            texts[sid] = text
            note = "Shortened to fit: %d → %d characters" % (len(before), len(text))
            out.append(
                L.Change(
                    c.key, c.fmt, "wording", dict(c.where), {"target": text}, {"target": before}, note, sid
                )
            )
    return out


def draw(m, run_id, added, current, texts, changes, folder, base=None):
    """Pictures of each changed slide, page or cell before and after: {group: {label, before,
    after}} with file names in ``folder``/run id."""
    groups = {}
    for row in added:
        c = current.get(row["container"])
        if c is None:
            continue
        sort, label = group_of(c)
        if sort not in groups:
            if m.fmt == "pptx":
                where = int(c.where["slide"])
            elif m.fmt == "docx":
                where = int(c.extra.get("page") or 1)
            else:
                where = (c.where["sheet"], int(c.where["row"]), int(c.where["col"]))
            groups[sort] = (label, where)
    order = sorted(groups)[:MAX_PICTURES]
    wheres = [groups[k][1] for k in order]
    before = m.data(base or {}, [])
    _found, drawn = m.measure(texts, changes, slides=[w for w in wheres] if m.fmt == "pptx" else None,
                              pictures=wheres, before=before, before_pictures=wheres)  # fmt: skip
    target = folder / str(run_id)
    target.mkdir(parents=True, exist_ok=True)
    out = {}
    for n, key in enumerate(order):
        entry = {"label": groups[key][0]}
        for side in ("before", "after"):
            pictures = drawn[side]
            if n < len(pictures) and pictures[n]:
                name = "%s-%s.png" % (key, side)
                (target / name).write_bytes(pictures[n])
                entry[side] = name
        out[key] = entry
    return out


def report(summary):
    """A one-line report of a run for the toast."""
    where = {"pptx": "shape", "xlsx": "cell"}.get(summary.get("format"), "place")
    before = len(summary.get("before") or ())
    if not before and not summary.get("changes"):
        return "Everything fits; nothing to change."
    count = summary.get("changes") or 0
    parts = ["%d %s%s did not fit" % (before, where, "" if before == 1 else "s")] if before else []
    parts.append("%d change%s wait%s for you" % (count, "" if count == 1 else "s", "s" if count == 1 else ""))
    if summary.get("wording"):
        parts.append("%d of them shorter wording" % summary["wording"])
    left = len(summary.get("left") or ())
    if left:
        parts.append("%d still do%s not fit" % (left, "es" if left == 1 else ""))
    text = ", ".join(parts) + "."
    if summary.get("no_ai") and not summary.get("error"):
        text += " Shorter wording needs the local AI."
    if summary.get("error"):
        text += " The local AI stopped: " + summary["error"]
    return text
