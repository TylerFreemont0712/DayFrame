"""LocForge through its JSON command line (D-096).

LocForge stays a separate program with its own database: DayFrame never opens locforge.db.
Every call runs `locforge … --workspace W --json` from LocForge's own environment and reads
the JSON it prints. Calls block (one takes about two seconds), so the window runs them in a
worker thread. Editing lines happens in LocForge's own window, which `open_gui` starts.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from ..core import translation as TR

DEFAULT_FOLDER = r"C:\Program1\Translation"
ACTOR = TR.LOCFORGE_ACTOR
# Drafts from the local model take LocForge's AI-proposal path under their own name (D-097).
LOCAL_AI_ACTOR = "claude:dayframe-local"
QUICK = 60
LONG = 900
MAX_OUTPUT = 32 * 1024 * 1024
SUPPORTED = TR.SUPPORTED


class LocForgeError(Exception):
    pass


def default_folder():
    return DEFAULT_FOLDER if sys.platform == "win32" else ""


def program(folder, name):
    """The command that runs one of LocForge's programs (locforge, locforge-gui), or None.
    Tests replace this function to run a stand-in script instead."""
    folder = Path(folder)
    if sys.platform == "win32":
        candidate = folder / ".venv" / "Scripts" / (name + ".exe")
    else:
        candidate = folder / ".venv" / "bin" / name
    return [str(candidate)] if candidate.is_file() else None


def actor_for(name):
    """human:<name> for LocForge's history, from the DayFrame user name."""
    cleaned = re.sub(r"[^A-Za-z0-9_.@\-]", "_", (name or "").strip())[:100].strip("_")
    return "human:" + (cleaned or "owner")


def check_actor(actor):
    if not isinstance(actor, str) or not ACTOR.match(actor):
        raise ValueError("A LocForge name looks like human:yourname (letters, digits, _ . @ -).")
    return actor


def _no_window():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


class LocForge:
    def __init__(self, folder="", workspace="", actor="human:owner"):
        # LocForge runs in its own folder, so a relative path would point somewhere else there.
        self.folder = Path(folder or default_folder() or ".").absolute()
        self.workspace = Path(workspace).absolute() if workspace else self.folder / "workspace"
        self.cli = program(self.folder, "locforge")
        self.actor = check_actor(actor)

    def run(self, *args, timeout=QUICK, workspace=True, actor=None, stdin=None):
        """Run one command and return its JSON; raises LocForgeError with LocForge's message."""
        if self.cli is None:
            raise LocForgeError(
                "LocForge was not found in " + str(self.folder) + ". Choose its folder in "
                "Settings > Integrations > Translation."
            )
        command = [*self.cli, *[str(a) for a in args]]
        if workspace:
            command += ["--workspace", str(self.workspace)]
        if actor:
            command += ["--actor", actor if isinstance(actor, str) else self.actor]
        command.append("--json")
        env = {
            **os.environ,
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "NO_COLOR": "1",
            "COLUMNS": "200",
        }
        env.pop("LOCFORGE_ACTOR", None)
        env.pop("LOCFORGE_WORKSPACE", None)
        try:
            done = subprocess.run(
                command,
                input=stdin.encode("utf-8") if stdin is not None else None,
                stdin=None if stdin is not None else subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                cwd=str(self.folder),
                env=env,
                **_no_window(),
            )
        except subprocess.TimeoutExpired as exc:
            raise LocForgeError("LocForge took too long (" + str(args[0]) + ").") from exc
        except OSError as exc:
            raise LocForgeError("LocForge could not be started: " + str(exc)) from exc
        out = done.stdout[:MAX_OUTPUT].decode("utf-8", "replace")
        start = out.find("{")
        try:
            payload = json.loads(out[start:]) if start >= 0 else None
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            detail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
            raise LocForgeError("LocForge did not answer as expected. " + " ".join(detail)[:400])
        if not payload.get("ok"):
            problem = payload.get("error") or {}
            message = problem.get("message") if isinstance(problem, dict) else str(problem)
            raise LocForgeError("LocForge: " + (message or "the command failed."))
        return payload

    # Workspace and projects ------------------------------------------------------------------

    def version(self):
        return self.run("version", workspace=False)["version"]

    def check(self):
        """{"version", "workspace", "projects"} or LocForgeError: used by Settings and the page."""
        version = self.version()
        if not (self.workspace / "locforge.db").is_file():
            raise LocForgeError("There is no LocForge workspace in " + str(self.workspace) + ".")
        return {"version": version, "workspace": str(self.workspace), "projects": self.projects()}

    def projects(self):
        return [
            {"id": p["id"], "name": p["name"], "slug": p.get("slug", ""), "direction": p.get("direction", "")}
            for p in self.run("project", "list").get("projects", [])
        ]

    def find_project(self, name, projects=None):
        folded = (name or "").strip().casefold()
        for p in projects if projects is not None else self.projects():
            if folded in (p["name"].casefold(), p["slug"].casefold(), str(p["id"])):
                return p
        return None

    def ensure_project(self, name, direction, kit):
        """The project called name, created with the direction and starter kit when missing."""
        found = self.find_project(name)
        if found:
            return found, False
        result = self.run(
            "project",
            "create",
            name,
            "--direction",
            direction,
            "--starter",
            "--kit",
            kit,
            timeout=LONG,
            actor=True,
        )["project"]
        return {
            "id": result["id"],
            "name": result["name"],
            "slug": result.get("slug", ""),
            "direction": direction,
        }, True

    # Documents ----------------------------------------------------------------------------------

    def documents(self, project):
        """The project's documents: {"id", "name", "sha256", "format", "progress"}."""
        return [
            {
                "id": d["id"],
                "name": d.get("name", ""),
                "sha256": d.get("sha256") or "",
                "format": d.get("format", ""),
                "progress": progress_fields(d.get("stats") or {}),
            }
            for d in self.run("documents", "--project", str(project)).get("documents", [])
            if isinstance(d, dict)
        ]

    def preview(self, path, project=None):
        """What an import would read: {"format", "count", "source_lang", "texts"}. Writes nothing.
        LocForge wants a project when it has several; any of them will do for a preview."""
        args = ["import", str(path), "--preview"]
        if project is None:
            projects = self.projects()
            project = projects[0]["id"] if projects else None
        if project is not None:
            args += ["--project", str(project)]
        preview = self.run(*args, timeout=LONG)["preview"]
        segments = preview.get("segments") or []
        return {
            "format": preview.get("format", ""),
            "count": preview.get("count", len(segments)),
            "source_lang": (preview.get("profile") or {}).get("source_lang") or "",
            "texts": [s.get("source") or "" for s in segments if isinstance(s, dict)],
            "warnings": preview.get("warnings") or [],
        }

    def import_document(self, path, project, name=None):
        args = ["import", str(path), "--project", str(project)]
        if name:
            args += ["--name", name]
        return self.run(*args, timeout=LONG, actor=True)["import"]

    def translate(self, project, document):
        return self.run(
            "translate", "--project", str(project), "--document", int(document), timeout=LONG, actor=True
        )["job"]

    def stats(self, project, document):
        return self.run("stats", "--project", str(project), "--document", int(document))["stats"]

    def qa(self, project, document):
        """QA issues by severity for the document's translated lines."""
        segments = self.run("qa", "--project", str(project), "--document", int(document), timeout=LONG).get(
            "segments", []
        )
        counts = {"blocker": 0, "error": 0, "warning": 0}
        for segment in segments:
            for issue in segment.get("issues", []) if isinstance(segment, dict) else []:
                severity = issue.get("severity", "warning") if isinstance(issue, dict) else "warning"
                counts[severity] = counts.get(severity, 0) + 1
        return {"segments": len(segments), "issues": counts, "total": sum(counts.values())}

    def export(self, project, document, folder, approved_only=False):
        args = ["export", int(document), "--project", str(project), "--out", str(folder)]
        if approved_only:
            args.append("--approved-only")
        result = self.run(*args, timeout=LONG, actor=True)
        return [Path(p) for p in result.get("written", [])], result.get("skipped", [])

    # Drafts from the local model (D-097) ------------------------------------------------------------

    def queue(self, project, document, flag="needs_translation", limit=500):
        """The document's lines with a flag, in document order: [{"id", "source"}]."""
        rows = self.run(
            "queue",
            "--project",
            str(project),
            "--document",
            int(document),
            "--flag",
            flag,
            "--order",
            "document",
            "--limit",
            int(limit),
            timeout=LONG,
        ).get("rows", [])
        return [{"id": r["id"], "source": r.get("source") or ""} for r in rows if isinstance(r, dict)]

    def pending_segments(self, project, limit=10_000):
        """Ids of the lines that already have a proposal waiting in LocForge's inbox."""
        proposals = self.run(
            "proposals", "list", "--project", str(project), "--status", "pending", "--limit", int(limit)
        ).get("proposals", [])
        return {
            p["entity_id"]
            for p in proposals
            if isinstance(p, dict) and p.get("entity") == "segment" and p.get("entity_id") is not None
        }

    def packet(self, project, document, limit=20, segments=()):
        """A work packet: {"id", "markdown", "segments"}. With segments, exactly those lines;
        otherwise up to limit lines that still need translating. A line with a proposal
        waiting stays flagged, so drafting passes explicit lines (see integrations/drafts.py)."""
        args = ["packet", "export", "--project", str(project), "--document", int(document)]
        for segment in segments:
            args += ["--segment", int(segment)]
        if not segments:
            args += ["--flag", "needs_translation"]
        args += ["--limit", int(len(segments) or limit)]
        packet = self.run(*args, timeout=LONG, actor=True)["packet"]
        return {
            "id": packet["id"],
            "markdown": packet.get("markdown", ""),
            "segments": packet.get("segments", 0),
        }

    def import_reply(self, reply, author=LOCAL_AI_ACTOR):
        """Turn the model's reply into proposals in LocForge's inbox; nothing is approved here."""
        result = self.run("packet", "import", "-", "--author", author, stdin=reply, timeout=LONG, actor=True)[
            "import"
        ]
        return {
            "accepted": len(result.get("accepted", [])),
            "rejected": len(result.get("rejected", [])),
            "queries": len(result.get("queries", [])),
            "reasons": [
                r.get("reason") or r.get("error") or ""
                for r in result.get("rejected", [])
                if isinstance(r, dict)
            ],
        }

    # LocForge's own window ----------------------------------------------------------------------------

    def open_gui(self):
        gui = program(self.folder, "locforge-gui")
        command = [*gui, "--workspace", str(self.workspace), "--actor", self.actor] if gui else None
        if command is None and self.cli is not None:
            command = [*self.cli, "gui", "--workspace", str(self.workspace)]
        if command is None:
            raise LocForgeError("LocForge was not found in " + str(self.folder) + ".")
        options = {"cwd": str(self.folder), "close_fds": True}
        if sys.platform == "win32":
            options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            options["start_new_session"] = True
        subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options
        )
        return command


ZIPPED_TEXT = re.compile(
    r"^(word/document\.xml|ppt/slides/slide\d+\.xml|xl/sharedStrings\.xml|xl/worksheets/sheet\d+\.xml"
    r"|content\.xml)$"
)
BREAKS = re.compile(r"</(w:p|a:p|text:p|text:h|si|c|row)>")
TAGS = re.compile(r"<[^>]+>")
# Spreadsheet cells that hold only numbers are shared-string indexes or values, not text.
NUMBER_LINES = re.compile(r"^[\d.,:\-+eE ]*\n", re.M)
SUBTITLE_TIMING = re.compile(r"^\s*(\d+|[\d:.,]+\s*-->\s*[\d:.,]+.*|WEBVTT.*)\s*$", re.M)


def sample_text(path, limit=200_000):
    """The readable text of a file, to guess its direction and size before LocForge sees it.
    PDFs and unknown files give "" (the owner chooses the direction then)."""
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        if suffix in (".docx", ".pptx", ".xlsx", ".odt", ".odp", ".ods"):
            with zipfile.ZipFile(path) as archive:
                parts = [n for n in archive.namelist() if ZIPPED_TEXT.match(n)]
                xml = "".join(archive.read(n)[: limit * 4].decode("utf-8", "replace") for n in parts)
            text = html.unescape(TAGS.sub("", BREAKS.sub("\n", xml)))
            if suffix in (".xlsx", ".ods"):
                text = NUMBER_LINES.sub("", text)
            return text[:limit]
        if suffix == ".pdf" or suffix not in SUPPORTED:
            return ""
        raw = path.read_bytes()[: limit * 4]
        utf16 = raw[:2] in (b"\xff\xfe", b"\xfe\xff")
        for encoding in ("utf-16",) if utf16 else ("utf-8-sig", "cp932"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = raw.decode("utf-8", "replace")
        if suffix in (".html", ".htm", ".xliff", ".xlf"):
            text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", text)
            text = html.unescape(TAGS.sub(" ", text))
        elif suffix in (".srt", ".vtt"):
            text = SUBTITLE_TIMING.sub("", text)
        return text[:limit]
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        return ""


def send_document(
    lf, path, project_name, direction, kit, sha256, current=None, linked=(), day="", project_id=None
):
    """Import a job's source file into LocForge and run Translate on it.

    A job sent before names its project by id and its document as current: the file is imported
    again, which LocForge merges by key, keeping the work done. Otherwise the project is found
    by name or created with the starter kit, a document of the same name and content that no
    other job uses is linked as it is, and a name another document already has gets the date
    added, so one job never overwrites another's document.
    Returns {"project", "created", "document", "name", "imported", "changes", "progress"}.
    """
    if project_id:
        project, created = lf.find_project(str(project_id)), False
        if not project:
            raise LocForgeError(
                "LocForge no longer has this job's project. Choose another LocForge project for the job."
            )
    else:
        project, created = lf.ensure_project(project_name, direction, kit)
    documents = lf.documents(project["id"])
    by_id = {d["id"]: d for d in documents}
    name = Path(path).name
    result = None
    if current in by_id:
        document = by_id[current]
        result = lf.import_document(path, project["id"], document["name"])
    else:
        same = next((d for d in documents if d["name"].casefold() == name.casefold()), None)
        if same and sha256 and same["sha256"] == sha256 and same["id"] not in set(linked):
            document = same
        else:
            name = TR.unique_name(name, [d["name"] for d in documents], day)
            result = lf.import_document(path, project["id"], name)
            document = result["document"]
    lf.translate(project["id"], document["id"])
    stats = lf.stats(project["id"], document["id"])
    changes = {k: int(result.get(k, 0)) for k in ("added", "changed", "removed")} if result else {}
    return {
        "project": project,
        "created": created,
        "document": document["id"],
        "name": document["name"],
        "imported": result is not None,
        "changes": changes,
        "progress": progress_fields(stats),
    }


def progress_of(lf, project_names):
    """{document id: progress fields} for these projects' documents, one call per project.
    Projects LocForge no longer has are left out."""
    projects = lf.projects()
    result = {}
    for name in dict.fromkeys(project_names):
        project = lf.find_project(name, projects)
        if project:
            for document in lf.documents(project["id"]):
                result[document["id"]] = document["progress"]
    return result


def progress_fields(stats):
    """The ticket details kept from LocForge's stats, so every device sees the progress."""
    return {
        "segments": int(stats.get("total", 0)),
        "translated": int(stats.get("translated", 0)),
        "approved": int(stats.get("approved", 0)),
    }
