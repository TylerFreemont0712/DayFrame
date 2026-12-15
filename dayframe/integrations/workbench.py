"""The translation workbench on this computer (D-130, D-131): where each account's database
lives, the one-time copy of LocForge's workspace, and relinking translation jobs to their
documents. No Qt.

Each DayFrame account has its own translation database in the profile's translation folder,
named after the account id, so accounts stay apart. It never syncs; jobs (tickets) carry their
progress for the other devices.

Jobs keep the ticket detail keys they had with LocForge (``locforge_project``,
``locforge_project_id``, ``locforge_document``), because those are stored on synced tickets.
The copy keeps LocForge's ids, so a job's document number stays valid; relinking checks each one
and drops ``locforge_workspace``, which no longer means anything.
"""

from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path

from ..core import translation as TR
from ..translate.errors import NotFoundError, TranslateError
from ..translate.workbench import Workbench, ai_actor, human_actor
from ..translate.workbench.db import import_file

FOLDER = "translation"
LOCFORGE_FILE = "locforge.db"
ACCOUNT_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
# Flag on a job whose document did not come over: its files stay and the job is imported again.
REIMPORT = "reimport"


# Text inside Office files, for a quick look at a file before it becomes a job.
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
    """The readable text of a file, to guess its direction and size before it is imported.
    PDFs, pictures and unknown files give "" (the owner chooses the direction then)."""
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
        if suffix == ".pdf" or suffix in TR.SCANS or suffix not in TR.SUPPORTED:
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


def database_path(root, account_id):
    if not ACCOUNT_ID.match(str(account_id)):
        raise ValueError("Invalid account id.")
    return Path(root) / FOLDER / (str(account_id) + ".db")


def fit_pictures(root, account_id):
    """Where the fit review's pictures are kept, beside the account's database."""
    return Path(root) / FOLDER / (str(account_id) + "-fit")


def has_database(root, account_id):
    return database_path(root, account_id).is_file()


def open_workbench(root, account, actor=None):
    """The signed-in account's workbench, created empty the first time."""
    return Workbench(database_path(root, account["id"]), actor or human_actor(account["username"]))


class AssistantAccess:
    """The translation workbench as the local AI reaches it from an answer (D-132): it reads
    lines, memory and terms and proposes translations and terms as ai:<model>, each answer's tool
    opening its own connection in the answer's worker; the workbench refuses AI actors that try to
    accept or reject."""

    def __init__(self, root, account, model):
        self.path = database_path(root, account["id"])
        self.actor = ai_actor(model)
        self.pictures = fit_pictures(root, account["id"])

    def open(self):
        if not self.path.exists():
            raise NotFoundError("Translate has no translation database yet.")
        return Workbench(self.path, self.actor, create=False)


def backup_beside(wb, destination):
    """Back up the translation database next to a DayFrame backup (D-131): "X.db" gets
    "X translation.db". Returns the copy's path, or None without a workbench."""
    if wb is None:
        return None
    destination = Path(destination)
    return wb.db.copy_to(destination.with_name(destination.stem + " translation.db"))


def migrated_from(wb):
    """The LocForge database a workbench was copied from, or ""."""
    if wb is None:
        return ""
    with wb.db.read() as db:
        moved = db.setting("migrated_from") or {}
    return moved.get("path", "") if isinstance(moved, dict) else ""


def locforge_database(place):
    """locforge.db from a LocForge workspace folder, its program folder or the file itself, or
    None."""
    if not place:
        return None
    place = Path(place)
    for candidate in (place, place / LOCFORGE_FILE, place / "workspace" / LOCFORGE_FILE):
        if candidate.is_file() and candidate.name.casefold() == LOCFORGE_FILE:
            return candidate
    return None


def find_locforge(settings):
    """The LocForge workspace the owner set up for the old Translate page, if it is still there."""
    for place in (settings.get("locforgeWorkspace"), settings.get("locforgeFolder")):
        found = locforge_database(place)
        if found:
            return found
    return None


def migrate(source, root, account):
    """Copy a LocForge workspace into the account's new translation database. The source is
    read only and never changed; a failed copy leaves no database behind. Returns counts."""
    source = locforge_database(source)
    if source is None:
        raise ValueError("No LocForge workspace (locforge.db) was found there.")
    target = database_path(root, account["id"])
    if target.exists():
        raise ValueError("This account already has a translation database.")
    import_file(source, target)
    try:
        wb = open_workbench(root, account)
    except Exception:
        for leftover in target.parent.glob(target.name + "*"):
            leftover.unlink(missing_ok=True)
        raise
    try:
        counts = {
            table: wb.db.scalar("SELECT count(*) FROM %s" % table)
            for table in (
                "projects",
                "documents",
                "segments",
                "translations",
                "concepts",
                "pattern_rules",
                "tm_units",
            )
        }
        for project in wb.list_projects(include_archived=True):
            wb.refresh_flags(project["id"])
        wb.db.set_setting("migrated_from", {"path": str(source), "counts": counts})
    finally:
        wb.close()
    return {"source": str(source), "database": str(target), "counts": counts}


def progress(wb, document_id):
    """The ticket details kept from a document's state, so every device sees the progress."""
    doc = wb.get_document(document_id)
    found = next(
        (d for d in wb.document_rows(doc["project_id"], include_archived=True) if d["id"] == document_id),
        None,
    )
    issues = wb.qa_report(doc["project_id"], document_id=document_id)
    return {
        "segments": found["lines"] if found else 0,
        "translated": found["translated"] if found else 0,
        "approved": found["approved"] if found else 0,
        "qa_issues": len(issues),
    }


def _same_place(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, ValueError):
        return str(a).casefold() == str(b).casefold()


def relink_plan(tickets, wb, workspace=None):
    """Ticket patches that point every translation job at its document in the workbench, with
    fresh progress. ``workspace`` is the LocForge workspace folder that was copied: a job sent to
    another workspace, or whose document is not there, keeps its files and is marked to import
    again. Jobs never sent to LocForge are left alone."""
    documents = {d["id"]: d for d in wb.document_rows(include_archived=True)}
    patches = []
    # Archived jobs too: their documents came over as well.
    for job in (t for t in tickets if t.get("ticket_type") == TR.KIND):
        details = dict(job.get("details") or {})
        if not details.get("locforge_document"):
            continue
        try:
            document_id = int(details["locforge_document"])
        except (TypeError, ValueError):
            document_id = None
        sent_to = details.pop("locforge_workspace", None)
        found = documents.get(document_id)
        if sent_to and workspace is not None and not _same_place(sent_to, workspace):
            found = None
        if found is None:
            details[REIMPORT] = True
            details.pop("locforge_document", None)
        else:
            details.pop(REIMPORT, None)
            details["locforge_project"] = found["project"]
            details["locforge_project_id"] = found["project_id"]
            try:
                details.update(progress(wb, document_id))
            except TranslateError:
                pass
        if details != (job.get("details") or {}):
            patches.append({"id": job["id"], "details": details})
    return patches


def find_project(wb, name):
    folded = (name or "").strip().casefold()
    return next((p for p in wb.list_projects(include_archived=True) if p["name"].casefold() == folded), None)


def import_job(
    wb, path, *, project_name, project_id, direction, kit, sha256, current=None, linked=(), day="",
    ocr_mode=None, reading=None,
):  # fmt: skip
    """Import a job's source file into the workbench and fill it from memory, terms and rules.

    A job imported before names its project by id and its document as current: the file is
    imported again, which keeps the work done (lines are matched by key). Otherwise the project
    is found by name or created with the starter kit, a document of the same name and content
    that no other job uses is linked as it is, and a name another document already has gets the
    date added, so one job never overwrites another's document. ocr_mode ("auto", "document" or
    "storyboard") is how next-ocr reads a new scan; one imported before keeps how it was read.
    reading receives next-ocr's page-by-page messages, on the calling thread.
    Returns {"project", "created", "document", "name", "imported", "changes", "filled", "progress"}.
    """
    created = False
    if project_id:
        try:
            project = wb.get_project(int(project_id))
        except (NotFoundError, TypeError, ValueError):
            raise ValueError(
                "The workbench no longer has this job's project. Choose another project for the job."
            )
    else:
        project = find_project(wb, project_name)
        if project is None:
            project = wb.create_project(project_name, direction=direction)
            wb.install_starter(project["id"], kits=[kit])
            created = True
    documents = wb.list_documents(project["id"], include_archived=True)
    by_id = {d["id"]: d for d in documents}
    path = Path(path)
    data = path.read_bytes()
    summary = None
    if current in by_id:
        document = by_id[current]
        summary = wb.import_bytes(
            project["id"], data, path.name, name=document["name"], source_path=str(path), progress=reading
        )
    else:
        same = next((d for d in documents if d["name"].casefold() == path.name.casefold()), None)
        if same and sha256 and same["sha256"] == sha256 and same["id"] not in set(linked):
            document = same
        else:
            name = TR.unique_name(path.name, [d["name"] for d in documents], day)
            profile = {"ocr_mode": ocr_mode} if ocr_mode else None
            summary = wb.import_bytes(
                project["id"], data, path.name, name=name, profile=profile, source_path=str(path),
                progress=reading,
            )  # fmt: skip
            document = summary["document"]
    run = wb.run_fill(project["id"], document_id=document["id"])
    changes = {k: int(summary.get(k, 0)) for k in ("added", "changed", "removed")} if summary else {}
    return {
        "project": project,
        "created": created,
        "document": document["id"],
        "name": document["name"],
        "imported": summary is not None,
        "changes": changes,
        "filled": int((run.get("summary") or {}).get("applied", 0)),
        "progress": progress(wb, document["id"]),
        "warnings": list((summary or {}).get("warnings") or []),
    }


def analyse_file(path):
    """What DayFrame can tell about a file before it becomes a job: its direction, size, document
    type and how many lines the workbench would read. Runs in a worker; never runs OCR."""
    from ..translate.formats.registry import extract_document, planned_reader

    path = Path(path)
    sample = sample_text(path)
    texts, segments, note = [], 0, ""
    direction = TR.detect_direction([sample])
    try:
        data = path.read_bytes()
        if planned_reader(data, path.name, None) == "ocr":
            note = path.name + " is read by next-ocr when it is imported, which takes a while."
        else:
            found = extract_document(data, path.name, None, (direction or "ja>en").split(">")[0])
            texts = [s.source for s in found.segments]
            segments = len(texts)
    except (OSError, TranslateError):
        pass  # The file's own text still gives the direction and size.
    direction = direction or TR.detect_direction(texts)
    characters = TR.source_characters(texts) or TR.source_characters([sample])
    if not direction or not characters:
        note = note or "DayFrame could not read the text of " + path.name + ": check its direction and size."
    return {
        "path": str(path),
        "name": path.name,
        "title": path.stem,
        "direction": direction,
        "document_type": TR.guess_type(path.name),
        "characters": characters,
        "segments": segments,
        "note": note,
    }
