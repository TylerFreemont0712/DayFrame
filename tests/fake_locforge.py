"""A stand-in for LocForge's command line, for tests: `python fake_locforge.py locforge <args>`.

It answers the JSON commands DayFrame uses and keeps its state as JSON in the workspace's
locforge.db, so tests never touch a real LocForge or workspace. Every call is appended to
state["calls"]. FAKE_LOCFORGE_FAIL=<command> makes that command fail.
"""

import json
import os
import sys
from pathlib import Path


def option(args, name, default=None):
    if name in args:
        index = args.index(name)
        if index + 1 < len(args):
            return args[index + 1]
    return default


def reply(payload):
    sys.stdout.write(json.dumps(payload))
    sys.exit(0)


def fail(message):
    reply({"ok": False, "error": {"type": "ValidationError", "message": message}})


def main():
    program, args = sys.argv[1], sys.argv[2:]
    if program != "locforge":
        sys.exit(0)  # the window: nothing to show in a test
    command = args[0] if args else ""
    if command == "version":
        reply({"ok": True, "version": "9.9-test"})
    workspace = Path(option(args, "--workspace", "workspace"))
    db = workspace / "locforge.db"
    if not db.is_file():
        fail("no workspace at " + str(workspace))
    state = json.loads(db.read_text(encoding="utf-8") or "{}")
    state.setdefault("projects", [])
    state.setdefault("documents", [])
    state.setdefault("calls", [])
    state.setdefault("next", 1)
    state["calls"].append({"args": args, "stdin": ""})
    if os.environ.get("FAKE_LOCFORGE_FAIL") == command:
        db.write_text(json.dumps(state), encoding="utf-8")
        fail(command + " failed on purpose")

    def save():
        db.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def project(ref):
        for p in state["projects"]:
            if ref is not None and str(ref).casefold() in (p["name"].casefold(), p["slug"], str(p["id"])):
                return p
        if ref is None and len(state["projects"]) == 1:
            return state["projects"][0]
        fail("several projects exist; pass --project" if ref is None else "no project " + str(ref))

    def document(ref):
        for d in state["documents"]:
            if str(d["id"]) == str(ref):
                return d
        fail("no document " + str(ref))

    def stats(d):
        return {"total": d["segments"], "translated": d["translated"], "approved": d["approved"]}

    def new_id():
        state["next"] += 1
        return state["next"] - 1

    if command == "project" and args[1] == "list":
        save()
        reply({"ok": True, "projects": state["projects"]})
    if command == "project" and args[1] == "create":
        name = args[2]
        p = {
            "id": new_id(),
            "name": name,
            "slug": name.lower().replace(" ", "-"),
            "direction": option(args, "--direction"),
            "kit": option(args, "--kit"),
        }
        state["projects"].append(p)
        save()
        reply({"ok": True, "project": p})
    if command == "documents":
        p = project(option(args, "--project"))
        save()
        documents = [
            {"id": d["id"], "name": d["name"], "sha256": d["sha256"], "format": "txt", "stats": stats(d)}
            for d in state["documents"]
            if d["project_id"] == p["id"]
        ]
        reply({"ok": True, "documents": documents})
    if command == "import":
        path = Path(args[1])
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if "--preview" in args:
            save()
            reply(
                {
                    "ok": True,
                    "preview": {
                        "format": path.suffix[1:],
                        "count": len(lines),
                        "segments": [{"source": line} for line in lines],
                        "profile": {"source_lang": "ja"},
                    },
                }
            )
        import hashlib

        p = project(option(args, "--project"))
        name = option(args, "--name", path.name)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        same = next((d for d in state["documents"] if d["project_id"] == p["id"] and d["name"] == name), None)
        if same:
            changed = 0 if same["sha256"] == digest else 1
            same.update({"sha256": digest, "segments": len(lines)})
            result = {"document": same, "added": 0, "changed": changed, "removed": 0}
        else:
            d = {
                "id": new_id(),
                "project_id": p["id"],
                "name": name,
                "sha256": digest,
                "segments": len(lines),
                "translated": 0,
                "approved": 0,
            }
            state["documents"].append(d)
            result = {"document": d, "added": len(lines), "changed": 0, "removed": 0}
        save()
        reply({"ok": True, "import": result})
    if command == "translate":
        d = document(option(args, "--document"))
        before = d["translated"]
        d["translated"] = max(before, d["segments"] // 2)
        save()
        reply({"ok": True, "job": {"status": "done", "summary": {"applied": d["translated"] - before}}})
    if command == "stats":
        d = document(option(args, "--document"))
        save()
        reply({"ok": True, "stats": stats(d)})
    if command == "qa":
        d = document(option(args, "--document"))
        save()
        issues = [{"severity": s} for s in d.get("qa", ["warning"])]
        reply({"ok": True, "segments": [{"id": 1, "issues": issues}]})
    if command == "export":
        d = document(args[1])
        folder = Path(option(args, "--out"))
        stem, _, suffix = d["name"].rpartition(".")
        target = folder / (stem + ".translated." + suffix)
        target.write_text("translated " + d["name"], encoding="utf-8")
        save()
        skipped = [1] * (d["segments"] - d["approved"]) if "--approved-only" in args else []
        reply({"ok": True, "written": [str(target)], "skipped": skipped})
    if command == "queue":
        # Line ids are document id * 1000 + line number; the untranslated ones are flagged.
        d = document(option(args, "--document"))
        limit = int(option(args, "--limit", "50"))
        rows = [
            {"id": d["id"] * 1000 + i, "source": "行%d" % i, "flags": ["needs_translation"]}
            for i in range(d["translated"], d["segments"])
        ]
        save()
        reply({"ok": True, "rows": rows[:limit]})
    if command == "proposals" and args[1] == "list":
        save()
        proposals = [
            {"entity": "segment", "entity_id": i, "status": "pending"} for i in state.get("proposals", [])
        ]
        reply({"ok": True, "proposals": proposals})
    if command == "packet" and args[1] == "export":
        d = document(option(args, "--document"))
        limit = int(option(args, "--limit", "20"))
        explicit = [int(args[i + 1]) for i, a in enumerate(args) if a == "--segment"]
        ids = explicit or [d["id"] * 1000 + i for i in range(d["translated"], d["segments"])][:limit]
        state.setdefault("packets", 0)
        state["packets"] += 1
        packet_id = "P%d" % state["packets"]
        items = [{"segment_id": i, "source_hash": "h%d" % i, "source": "行%d" % (i % 1000)} for i in ids]
        markdown = (
            "# LocForge work packet "
            + packet_id
            + "\n\nRules…\n\nItems:\n\n```json\n"
            + json.dumps({"packet_id": packet_id, "items": items}, ensure_ascii=False)
            + "\n```\n"
        )
        save()
        reply({"ok": True, "packet": {"id": packet_id, "markdown": markdown, "segments": len(ids)}})
    if command == "packet" and args[1] == "import":
        text = sys.stdin.read()
        state["calls"][-1]["stdin"] = text
        body = text.strip().strip("`").removeprefix("json").strip()
        try:
            results = json.loads(body)["results"]
        except (ValueError, KeyError, TypeError):
            fail("the reply is not a packet reply")
        accepted = [r for r in results if r.get("target") and "REJECT" not in r["target"]]
        rejected = [r for r in results if r not in accepted]
        state.setdefault("proposals", []).extend(r["segment_id"] for r in accepted)
        save()
        reply(
            {
                "ok": True,
                "import": {
                    "accepted": [{"segment_id": r["segment_id"]} for r in accepted],
                    "rejected": [
                        {"segment_id": r["segment_id"], "reason": "QA: placeholders"} for r in rejected
                    ],
                    "queries": [{"segment_id": r["segment_id"]} for r in results if r.get("queries")],
                },
            }
        )
    fail("unknown command " + " ".join(args[:2]))


main()
