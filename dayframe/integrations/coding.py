"""The assistant's coding mode (D-116): reading, searching and changing code in one folder.

A coding conversation works in a folder the owner chooses, such as a repository from the Code
page, and may read anything inside it. Reading, searching and read-only git run freely; edits,
new files, moves, deletions and commands are proposals the owner applies, like every other
change the assistant suggests (D-095): safe mode, nothing changes or runs without the owner's
click. An applied edit keeps the file as it was, so Undo puts it back unless the file changed
again since. Paths never leave the folder, and git's own folder is never written.

A command runs in the folder with the environment's tokens and passwords left out, one at a
time, and ends with everything it started when it times out or is stopped (D-118). No Qt.
"""

from __future__ import annotations

import codecs
import difflib
import fnmatch
import hashlib
import locale
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

# Folders a pattern listing or search walks past: tools, caches and builds, not the project's
# code. They can still be listed, read and searched by naming them.
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache",
    ".ruff_cache", ".pytest_cache", ".tox", "build", "dist", ".idea", ".vs", ".gradle", "target",
}  # fmt: skip
MAX_FILE = 20_000_000
# Files a search reads; larger ones are read by name with read_code.
MAX_SEARCH_FILE = 2_000_000
MAX_READ_CHARS = 6000
MAX_READ_LINES = 400
MAX_LIST = 300
MAX_MATCHES = 80
MAX_WRITE = 5_000_000
MAX_OUTPUT = 12000
MAX_DIFF = 6000
RUN_TIMEOUT = 120
MAX_RUN_TIMEOUT = 1800
GIT_TIMEOUT = 30
# The project's own instructions, read into the conversation's notes when they exist.
GUIDES = ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "README.md")
GUIDE_CHARS = 3000
GIT_VIEWS = ("status", "diff", "staged", "log", "show", "branches", "blame")
# Text encodings tried in turn after a byte-order mark: UTF-8, then Japanese Windows (Shift-JIS).
ENCODINGS = ("utf-8", "cp932")
# Environment variables a command does not get: anything that looks like a secret, and the hub's.
SECRET_NAME = re.compile(
    r"(^|_)(TOKEN|TOKENS|SECRET|SECRETS|PASSWORD|PASSWD|PASSPHRASE|APIKEY|API_KEY|ACCESS_KEY|"
    r"PRIVATE_KEY|CREDENTIAL|CREDENTIALS|COOKIE|AUTH)(_|$)|^TM_HUB_",
    re.IGNORECASE,
)


class CodeError(ValueError):
    """A mistake in a request, in words for the model."""


def _hidden():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else ""


def text_digest(text):
    return digest(text.encode("utf-8")) if text is not None else ""


def plain(data):
    """A file's text with LF line endings, as proposals see and change it."""
    return decode(data).replace("\r\n", "\n") if data is not None else None


def decode(data):
    return detect(data)[0]


def detect(data):
    """(text, encoding) of a text file. A byte-order mark stays in the text, so writing the text
    back in the same encoding gives the same bytes."""
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        encoding = "utf-16-le" if data.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            pass
    elif b"\0" not in data[:8000]:
        for encoding in dict.fromkeys(ENCODINGS + (locale.getpreferredencoding(False) or "utf-8",)):
            try:
                return data.decode(encoding), encoding
            except (UnicodeDecodeError, LookupError):
                continue
    raise CodeError("That file is not text (UTF-8, UTF-16 or Shift-JIS), so it is not read or changed here.")


def encode(text, encoding, inside):
    try:
        return text.encode(encoding)
    except UnicodeEncodeError:
        raise CodeError(
            "%s is saved as %s, which cannot hold every character of the change." % (inside, encoding)
        ) from None


def diff_text(path, before, after):
    """A unified diff of a change, shortened to MAX_DIFF characters."""
    lines = difflib.unified_diff(
        (before or "").splitlines(keepends=True),
        (after or "").splitlines(keepends=True),
        "a/" + path if before is not None else "/dev/null",
        "b/" + path if after is not None else "/dev/null",
        n=2,
    )
    text = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
    return text if len(text) <= MAX_DIFF else text[:MAX_DIFF] + "… (diff shortened)\n"


class Folder:
    """The folder a coding conversation works in. overlay holds files as the proposals made so
    far in one answer would leave them, so later edits build on earlier ones."""

    def __init__(self, root):
        root = Path(str(root or "")).expanduser()
        if not str(root) or not root.is_dir():
            raise CodeError("The coding folder %s does not exist on this computer." % root)
        self.root = root.resolve()
        self.overlay = {}
        self.encodings = {}
        self._git = None

    # Paths ------------------------------------------------------------------------------

    def path(self, relative, must_exist=True):
        """(absolute Path, path relative to the folder with / separators) for a path the model gave."""
        text = str(relative or "").strip().strip('"').replace("\\", "/")
        if text in ("", ".", "/"):
            return self.root, ""
        target = Path(text)
        target = (target if target.is_absolute() else self.root / target).resolve()
        try:
            inside = target.relative_to(self.root).as_posix()
        except ValueError:
            raise CodeError("Only paths inside " + str(self.root) + " can be used.") from None
        if must_exist and not target.exists():
            raise CodeError("There is no " + inside + " in the folder. Use list_files to look.")
        return target, inside

    def writable(self, relative):
        target, inside = self.path(relative, must_exist=False)
        if not inside:
            raise CodeError("Give a file's path.")
        if inside.split("/", 1)[0] == ".git":
            raise CodeError("Git's own folder is not changed here.")
        if target.is_dir():
            raise CodeError(inside + " is a folder.")
        return target, inside

    def current(self, inside):
        """A file's text (with LF line endings) as earlier proposals would leave it, or None when
        it does not exist."""
        if inside in self.overlay:
            return self.overlay[inside]
        target = self.root / inside
        if not target.is_file():
            return None
        if target.stat().st_size > MAX_FILE:
            raise CodeError(inside + " is too large to work with here (over 20 MB).")
        text, self.encodings[inside] = detect(target.read_bytes())
        return text.replace("\r\n", "\n")

    # Reading ----------------------------------------------------------------------------

    def listing(self, relative="", pattern=""):
        """A folder's files and folders, or every file below it whose path matches pattern."""
        base, inside = self.path(relative)
        if not base.is_dir():
            raise CodeError(inside + " is a file; read it with read_code.")
        entries = []
        if pattern:
            pattern = pattern.replace("\\", "/")
            for folder, dirs, files in os.walk(base):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in sorted(files):
                    rel = (Path(folder) / name).relative_to(self.root).as_posix()
                    if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern):
                        entries.append(rel)
                        if len(entries) >= MAX_LIST:
                            return {"folder": inside or ".", "matches": entries, "more": True}
            return {"folder": inside or ".", "matches": entries}
        for item in sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold())):
            if item.is_dir():
                skipped = item.name in SKIP_DIRS
                entries.append(
                    item.name + "/" + (" (tools or build output; searches skip it)" if skipped else "")
                )
            else:
                size = item.stat().st_size
                entries.append("%s (%s)" % (item.name, _size(size)))
            if len(entries) >= MAX_LIST:
                break
        return {"folder": inside or ".", "entries": entries}

    def read(self, relative, start=1, end=0):
        """Lines start to end of a file, numbered; at most MAX_READ_LINES lines and MAX_READ_CHARS
        characters, with where to go on."""
        target, inside = self.path(relative, must_exist=False)
        if target.is_dir():
            raise CodeError(inside + " is a folder; list it with list_files.")
        text = self.current(inside) if inside else None
        if text is None:
            raise CodeError("There is no " + (inside or "file") + " in the folder. Use list_files to look.")
        lines = text.splitlines()
        try:
            start = max(1, int(start or 1))
            end = int(end or 0)
        except (TypeError, ValueError):
            raise CodeError("start and end are line numbers.") from None
        last = min(
            len(lines), end if end >= start else start + MAX_READ_LINES - 1, start + MAX_READ_LINES - 1
        )
        width = len(str(max(last, 1)))
        shown, size = [], 0
        for number in range(start, last + 1):
            line = "%*d| %s" % (width, number, lines[number - 1])
            if size + len(line) > MAX_READ_CHARS and shown:
                last = number - 1
                break
            shown.append(line)
            size += len(line) + 1
        result = {"file": inside, "lines": len(lines), "start": start, "end": last, "text": "\n".join(shown)}
        if inside in self.overlay:
            result["note"] = "As your proposed changes would leave it; they are not applied yet."
        if last < len(lines):
            result["next_start"] = last + 1
        return result

    def search(self, text, regex=False, relative="", pattern=""):
        """Lines that contain text (or match the regular expression), as path:line: text."""
        if not str(text or "").strip():
            raise CodeError("Say what to search for.")
        base, inside = self.path(relative)
        try:
            finder = re.compile(text if regex else re.escape(text), re.IGNORECASE if not regex else 0)
        except re.error as exc:
            raise CodeError("That regular expression does not work: " + str(exc)) from None
        found, files = [], 0
        walk = [(base.parent, [], [base.name])] if base.is_file() else os.walk(base)
        for folder, dirs, names in walk:
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(names):
                path = Path(folder) / name
                rel = path.relative_to(self.root).as_posix()
                if pattern and not (fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern)):
                    continue
                try:
                    if path.stat().st_size > MAX_SEARCH_FILE:
                        continue
                    content = self.overlay.get(rel)
                    if content is None:
                        data = path.read_bytes()
                        if b"\0" in data[:4000]:
                            continue
                        content = data.decode("utf-8", "replace")
                except OSError:
                    continue
                files += 1
                for number, line in enumerate(content.splitlines(), 1):
                    if finder.search(line):
                        found.append("%s:%d: %s" % (rel, number, line.strip()[:200]))
                        if len(found) >= MAX_MATCHES:
                            return {"matches": found, "more": True, "searched": inside or "."}
        return {"matches": found, "count": len(found), "files_searched": files, "searched": inside or "."}

    # Git --------------------------------------------------------------------------------

    def git_program(self):
        if self._git is None:
            self._git = shutil.which("git") or ""
        return self._git

    def git(self, view, relative="", rev=""):
        """Read-only git: status, diff, staged, log, show (a commit, or rev:path), branches and
        blame (a file's lines with the commit that last changed each)."""
        if view not in GIT_VIEWS:
            raise CodeError("view is one of: " + ", ".join(GIT_VIEWS) + ".")
        if not self.git_program():
            raise CodeError("Git is not installed on this computer.")
        rev = str(rev or "").strip()
        # Never an option: a revision starting with - would be read as one.
        if rev and (rev.startswith("-") or not re.fullmatch(r"[\w./~^:@{}-]{1,200}", rev)):
            raise CodeError("That revision is not one git understands here.")
        paths = []
        if relative:
            paths = ["--", self.path(relative, must_exist=False)[1] or "."]
        if view == "blame" and not relative:
            raise CodeError("blame needs the path of a file.")
        args = {
            "status": ["status", "--short", "--branch"],
            "diff": ["diff", "--stat", "--patch"] + ([rev] if rev else []),
            "staged": ["diff", "--staged", "--stat", "--patch"],
            "log": ["log", "--oneline", "--decorate", "-n", "30"] + ([rev] if rev else []),
            "show": ["show", "--stat", "--patch", rev or "HEAD"],
            "branches": ["branch", "--all", "--verbose"],
            "blame": ["blame", "--date=short"] + ([rev] if rev else []),
        }[view] + (paths if view in ("status", "diff", "staged", "log", "blame") else [])
        try:
            done = subprocess.run(
                [self.git_program(), "-c", "core.quotepath=off", "--no-pager"] + args,
                cwd=self.root,
                capture_output=True,
                timeout=GIT_TIMEOUT,
                **_hidden(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise CodeError("Git did not answer: " + str(exc)) from None
        text = (done.stdout or b"").decode("utf-8", "replace")
        if done.returncode:
            problem = (done.stderr or b"").decode("utf-8", "replace").strip()
            raise CodeError(
                "git " + view + " did not work: " + (problem[:400] or "exit %d" % done.returncode)
            )
        cut = len(text) > MAX_OUTPUT
        return {"view": view, "text": text[:MAX_OUTPUT] or "(nothing)", **({"cut": True} if cut else {})}

    # Changes ----------------------------------------------------------------------------

    def edit(self, relative, old, new, every=False):
        """The payload and diff for replacing old with new in a file."""
        target, inside = self.writable(relative)
        text = self.current(inside)
        if text is None:
            raise CodeError("There is no " + inside + "; use write_file to create it.")
        old, new = str(old or "").replace("\r\n", "\n"), str(new or "").replace("\r\n", "\n")
        if not old:
            raise CodeError(
                "old_text is the exact text to replace, copied from read_code without line numbers."
            )
        count = text.count(old)
        if not count:
            hint = ""
            if " ".join(old.split()) in " ".join(text.split()):
                hint = " (it differs in spaces or indentation; copy it exactly)"
            raise CodeError("old_text does not appear in " + inside + hint + ". Read the file again.")
        if count > 1 and not every:
            raise CodeError(
                "old_text appears %d times in %s; include more lines around it, or set replace_all."
                % (count, inside)
            )
        after = text.replace(old, new) if every else text.replace(old, new, 1)
        if after == text:
            raise CodeError("That edit changes nothing.")
        # An edit keeps only what it replaces, so conversations stay small; it is made again on apply.
        return self._change(inside, text, after, {"old": old, "new": new, "every": bool(every)})

    def write(self, relative, content):
        target, inside = self.writable(relative)
        content = str(content if content is not None else "").replace("\r\n", "\n")
        if len(content.encode("utf-8")) > MAX_WRITE:
            raise CodeError("That is too much for one file here (over 1 MB).")
        before = self.current(inside)
        if before == content:
            raise CodeError("The file already has that content.")
        return self._change(inside, before, content)

    def delete(self, relative):
        target, inside = self.writable(relative)
        before = self.current(inside)
        if before is None:
            raise CodeError("There is no " + inside + " to delete.")
        return self._change(inside, before, None)

    def move(self, relative, destination):
        """The payload and a description for moving or renaming a file or folder."""
        source, inside = self.path(relative)
        target, to = self.path(destination, must_exist=False)
        if not inside or not to:
            raise CodeError("Give the path to move and where it goes.")
        if ".git" in (inside.split("/", 1)[0], to.split("/", 1)[0]):
            raise CodeError("Git's own folder is not changed here.")
        if target.exists() or self.overlay.get(to) is not None:
            raise CodeError(to + " already exists.")
        if to.startswith(inside + "/"):
            raise CodeError("A folder cannot move into itself.")
        pending = [k for k in self.overlay if k == inside or k.startswith(inside + "/")]
        if pending:
            raise CodeError(
                "Changes are already proposed for " + pending[0] + "; move it in a later answer, once "
                "they are applied."
            )
        if source.is_file():
            self.overlay[to] = self.current(inside)
            self.overlay[inside] = None
            if inside in self.encodings:
                self.encodings[to] = self.encodings[inside]
        payload = {"folder": str(self.root), "path": inside, "to": to, "move": True}
        return payload, "rename %s%s\n    to %s\n" % (inside, "/" if source.is_dir() else "", to)

    def _change(self, inside, before, after, edit=None):
        if after is not None:
            encode(after, self.encodings.get(inside, "utf-8"), inside)
        self.overlay[inside] = after
        payload = {"folder": str(self.root), "path": inside, "before": text_digest(before)}
        payload.update(edit or {"after": after})
        return payload, diff_text(inside, before, after)

    def guides(self):
        """The start of the project's own instructions (AGENTS.md, README.md and the like)."""
        parts = []
        for name in GUIDES:
            path = self.root / name
            if path.is_file() and path.stat().st_size < MAX_FILE:
                text = path.read_bytes().decode("utf-8", "replace").strip()
                parts.append(
                    "%s:\n%s" % (name, text[:GUIDE_CHARS] + (" …" if len(text) > GUIDE_CHARS else ""))
                )
            if sum(len(p) for p in parts) > GUIDE_CHARS * 2:
                break
        return parts


def _size(size):
    for unit in ("bytes", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return ("%d %s" % (size, unit)) if unit == "bytes" else "%.1f %s" % (size, unit)
        size /= 1024
    return ""


# Applying and undoing (the window calls these) --------------------------------------------


def apply_change(payload):
    """Write a proposed edit, new file, move or deletion; returns the undo plan. The file must
    still be as it was when the change was proposed."""
    folder = Folder(payload["folder"])
    if payload.get("move"):
        return _apply_move(folder, payload)
    target, inside = folder.writable(payload["path"])
    before_bytes = target.read_bytes() if target.is_file() else None
    before_text, encoding = detect(before_bytes) if before_bytes is not None else (None, "utf-8")
    plain_before = before_text.replace("\r\n", "\n") if before_text is not None else None
    if text_digest(plain_before) != payload["before"]:
        raise CodeError(inside + " changed after this was proposed; ask the assistant to look again.")
    if "old" in payload:
        after = (plain_before or "").replace(
            payload["old"], payload["new"], -1 if payload.get("every") else 1
        )
    else:
        after = payload["after"]
    if after is None:
        target.unlink()
    else:
        # Keep the file's own line endings and encoding: the model writes LF text.
        if before_text is not None and "\r\n" in before_text:
            after = after.replace("\r\n", "\n").replace("\n", "\r\n")
        data = encode(after, encoding, inside)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    written = target.read_bytes() if target.is_file() else None
    return {
        "method": "code.restore",
        "kind": "file",
        "id": inside,
        "payload": {
            "folder": str(folder.root),
            "path": inside,
            "before": before_text,
            "encoding": encoding,
            "after": digest(written),
        },
    }


def _apply_move(folder, payload):
    source, inside = folder.path(payload["path"])
    target, to = folder.path(payload["to"], must_exist=False)
    if ".git" in (inside.split("/", 1)[0], to.split("/", 1)[0]) or not inside or not to:
        raise CodeError("Git's own folder is not changed here.")
    if target.exists():
        raise CodeError(to + " exists now, so " + inside + " was not moved.")
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    return {
        "method": "code.restore",
        "kind": "file",
        "id": to,
        "payload": {"folder": str(folder.root), "path": to, "back_to": inside, "move": True},
    }


def restore(plan):
    """Undo an applied change, unless the file changed again since."""
    payload = plan["payload"]
    folder = Folder(payload["folder"])
    if payload.get("move"):
        target, back = folder.path(payload["back_to"], must_exist=False)
        if not (folder.root / payload["path"]).exists():
            raise CodeError(payload["path"] + " is no longer there, so move it back by hand.")
        source, inside = folder.path(payload["path"])
        if target.exists():
            raise CodeError(back + " exists again, so move it back by hand.")
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
        return
    target, inside = folder.writable(payload["path"])
    now = target.read_bytes() if target.is_file() else None
    if digest(now) != payload["after"]:
        raise CodeError(inside + " was changed again after this, so undo it by hand.")
    if payload["before"] is None:
        target.unlink()
    else:
        target.write_bytes(payload["before"].encode(payload.get("encoding") or "utf-8"))


def shell():
    """The shell commands run in: PowerShell on Windows, sh elsewhere."""
    if sys.platform == "win32":
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
    return ["/bin/sh", "-c"]


def command_line(command):
    if sys.platform == "win32":
        # Progress bars would otherwise arrive as XML on the error stream.
        return "$ProgressPreference = 'SilentlyContinue'; " + command
    return command


def output_text(data):
    """A command's output: UTF-8, or the system's own encoding (such as cp932) when it is not."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False) or "utf-8", "replace")


def environment():
    """The environment a command gets: this one without anything that looks like a secret, and
    with git and pagers told never to wait for input."""
    env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_PAGER="cat",
        PAGER="cat",
        PYTHONIOENCODING="utf-8",
        DAYFRAME_ASSISTANT="1",
    )
    return env


# The command running now, by proposal id, and the ids the owner stopped.
_running = {}
_stopped = set()
_lock = threading.Lock()


def running():
    with _lock:
        return bool(_running)


def stop(key):
    """End a running command and everything it started; False when it is not running."""
    with _lock:
        process = _running.get(key)
        if process is None:
            return False
        _stopped.add(key)
    _end_tree(process)
    return True


def _end_tree(process):
    if process.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                timeout=15,
                **_hidden(),
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


def run(payload, key=""):
    """Run a proposed command in the folder: {"exit", "output", "seconds", "timed_out",
    "stopped"}. One command runs at a time; key names it for stop()."""
    folder = Folder(payload["folder"])
    timeout = min(MAX_RUN_TIMEOUT, max(5, int(payload.get("timeout") or RUN_TIMEOUT)))
    key = key or "run"
    started = time.monotonic()
    group = (
        {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    with _lock:
        if _running:
            raise CodeError("Another command is still running; wait for it or stop it first.")
        try:
            process = subprocess.Popen(
                shell() + [command_line(payload["command"])],
                cwd=folder.root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=environment(),
                **group,
            )
        except OSError as exc:
            return {"exit": None, "output": str(exc), "seconds": 0, "timed_out": False, "stopped": False}
        _running[key] = process
        _stopped.discard(key)
    timed_out = False
    try:
        try:
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _end_tree(process)
            try:
                out, err = process.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                # Something it started still holds the output open; give up on the rest.
                out, err = b"", b"(The command's output could not be collected after it was ended.)"
    finally:
        with _lock:
            _running.pop(key, None)
            stopped = key in _stopped
            _stopped.discard(key)
    output = (out or b"") + ((b"\n" + err) if err else b"")
    text = output_text(output).replace("\r\n", "\n").strip()
    if len(text) > MAX_OUTPUT:
        text = "… (start cut)\n" + text[-MAX_OUTPUT:]
    ended = timed_out or stopped
    return {
        "exit": None if ended else process.returncode,
        "output": text,
        "seconds": round(time.monotonic() - started, 1),
        "timed_out": timed_out and not stopped,
        "stopped": stopped,
    }
