"""Skills for the local AI (D-129): folders of instructions in the Agent Skills format
(agentskills.io): a SKILL.md whose front matter gives a name and a description, and any
reference files beside it. DayFrame ships a few of its own in dayframe/resources/skills; the
owner adds more in the profile's skills folder, where a skill with the same name wins.

So that a small local model keeps its context for the conversation, an answer is told only
about the few skills whose name and description match what the owner asked (relevant()),
one line each, and reads a skill's instructions, piece by piece, only when it asks for them
(read()). Scripts in a skill are never run from here. No Qt, no SQLite.
"""

from __future__ import annotations

import math
import re
import unicodedata
from pathlib import Path

SKILL_FILE = "SKILL.md"
# Skills found at most, how deep below a skills folder a SKILL.md may sit (skills/<name>/ or a
# cloned repository's skills/<group>/<name>/), and the largest SKILL.md or reference file read.
MAX_SKILLS = 200
MAX_DEPTH = 4
MAX_BYTES = 512 * 1024
MAX_DESCRIPTION = 1024
# A piece of a skill's text one use_skill call returns, in characters.
PIECE = 6000
# Skills an answer is told about, and the score a skill needs to be one of them: one specific
# word of its description is enough, a word most skills share is not.
SUGGEST = 3
MIN_SCORE = 1.5
# Reference files listed for a skill, and the kinds read as text.
MAX_LISTED = 40
TEXT_SUFFIXES = {
    ".md",
    ".markdown",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".csv",
    ".tsv",
    ".html",
    ".htm",
    ".css",
    ".xml",
    ".svg",
    ".py",
    ".js",
    ".ts",
    ".sh",
    ".ps1",
}
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
WORD = re.compile(r"[a-z0-9]+|[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]+")
CJK = re.compile(r"[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]")
# Words that say nothing about which skill fits: requests and skill descriptions are full of them.
STOP = set(
    """
    a about above after again all also am an and any are as at be been before being below
    between both but by can could did do does doing done down during each else few for from
    further get got had has have having he her here hers him his how i if in into is it its
    itself just let like make made me more most my myself need no nor not now of off on once
    only or other our ours out over own please same she should so some such than that the
    their theirs them then there these they this those through to too under until up use used
    using very want was we were what when where which while who whom why will with would you
    your yours yourself help thing things something way ways new good well one two lot lots
    really quite maybe today tomorrow skill skills write writing written create draft add put
    keep show give tell take find look work owner asks ask request requests plan planning
    """.split()
)
SKILLS_NOTE = "Instructions to follow for this kind of work, not facts about the owner's work."


class SkillError(ValueError):
    """A skill that cannot be read, or a file outside it."""


def builtin_folder():
    """The skills DayFrame ships (packaged with the application)."""
    return Path(__file__).resolve().parent.parent / "resources" / "skills"


# Reading SKILL.md --------------------------------------------------------------------------


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        return inner.replace('\\"', '"') if value[0] == '"' else inner.replace("''", "'")
    return value


def front_matter(text):
    """(fields, body) from a SKILL.md: the top-level "key: value" pairs of its YAML front
    matter, with quoted strings and folded (>) or literal (|) blocks, and the text after it.
    Nested mappings such as metadata are skipped; a file without front matter has none."""
    text = text.lstrip("﻿")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")), None)
    if end is None:
        return {}, text
    fields = {}
    index = 1
    while index < end:
        line = lines[index]
        index += 1
        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2).strip()
        if value[:1] in (">", "|"):
            block = []
            while index < end and (not lines[index].strip() or lines[index][:1] in " \t"):
                block.append(lines[index].strip())
                index += 1
            joiner = " " if value[0] == ">" else "\n"
            fields[key] = joiner.join(block).strip()
        elif value:
            fields[key] = _unquote(value)
        else:
            # A nested mapping or list: skip its indented lines.
            while index < end and (not lines[index].strip() or lines[index][:1] in " \t-"):
                index += 1
    return fields, "".join(text.splitlines(keepends=True)[end + 1 :]).lstrip("\r\n")


def load(skill_file, source):
    """The skill a SKILL.md describes, or None when it has no description."""
    path = Path(skill_file)
    if path.stat().st_size > MAX_BYTES:
        return None
    fields, body = front_matter(path.read_text(encoding="utf-8", errors="replace"))
    description = " ".join(str(fields.get("description") or "").split())[:MAX_DESCRIPTION]
    if not description:
        return None
    name = str(fields.get("name") or path.parent.name).strip().lower()
    if not NAME.match(name) or len(name) > 64:
        name = re.sub(r"[^a-z0-9]+", "-", path.parent.name.lower()).strip("-")[:64] or "skill"
    return {
        "name": name,
        "description": description,
        "folder": path.parent,
        "source": source,
        "body": body,
        "license": str(fields.get("license") or ""),
    }


def find(folders):
    """Every skill in the folders, as [(folder, source)] pairs in order: a later folder's skill
    replaces an earlier one with the same name. Unreadable skills and dot folders are skipped."""
    found = {}
    for folder, source in folders:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for skill_file in sorted(_skill_files(folder)):
            try:
                skill = load(skill_file, source)
            except (OSError, UnicodeError):
                continue
            if skill:
                found.pop(skill["name"], None)
                found[skill["name"]] = skill
            if len(found) >= MAX_SKILLS:
                break
    return sorted(found.values(), key=lambda s: s["name"])


def _skill_files(folder, depth=0):
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    files = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_file() and entry.name == SKILL_FILE and depth:
            files.append(entry)
        elif entry.is_dir() and depth < MAX_DEPTH:
            files += _skill_files(entry, depth + 1)
    return files


# Choosing ------------------------------------------------------------------------------------


def _stem(word):
    for suffix in ("ations", "ation", "ings", "ing", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def words(text):
    """The words of a text that can say which skill fits, stemmed; Japanese and Chinese runs
    as overlapping two-character parts."""
    out = []
    for word in WORD.findall(unicodedata.normalize("NFKC", text or "").casefold()):
        if CJK.match(word):
            out += [word[i : i + 2] for i in range(max(1, len(word) - 1))]
        elif len(word) > 2 and word not in STOP and not word.isdigit():
            out.append(_stem(word))
    return out


def _vocabulary(skill):
    return set(words(skill["name"].replace("-", " "))), set(words(skill["description"]))


def weights(skills):
    """How telling each word is among these skills: a word only one skill has counts most, one
    that most of them share counts least."""
    counts = {}
    for skill in skills:
        name, described = _vocabulary(skill)
        for word in name | described:
            counts[word] = counts.get(word, 0) + 1
    total = len(skills)
    return {word: 1 + math.log((total + 1) / count) for word, count in counts.items()}


def score(skill, request_words, weight=None):
    """How well a skill fits the request's words: each word once, by its weight, three times
    over when it is in the skill's name."""
    return _match(skill, request_words, weight or {})[0]


def _match(skill, request_words, weight):
    """(score, whether a telling word matched: one in the skill's name, or one few skills share)."""
    name, described = _vocabulary(skill)
    total, telling = 0.0, False
    for word in set(request_words or ()):
        value = weight.get(word, 1.0)
        if word in name:
            total += 3 * value
            telling = True
        elif word in described:
            total += value
            telling = telling or value >= MIN_SCORE
    return total, telling


def relevant(skills, texts, limit=SUGGEST, used=()):
    """The skills that fit the owner's request, best first: those already used in the
    conversation, then those whose score reaches MIN_SCORE with at least one telling word, so
    a word every skill mentions, such as "meeting", does not bring them all in. texts are the
    latest owner messages, newest first; earlier ones count less, so "yes, do that" still finds
    the skill the request before it needed."""
    chosen = [s for s in skills if s["name"] in used]
    scored = []
    weight = weights(skills)
    asked = [words(text) for text in texts[:3]]
    for skill in skills:
        if skill in chosen:
            continue
        value, telling = 0.0, False
        for share, request_words in zip((1.0, 0.75, 0.5), asked):
            points, strong = _match(skill, request_words, weight)
            value += share * points
            telling = telling or strong
        if value >= MIN_SCORE and telling:
            scored.append((value, skill["name"], skill))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return (chosen + [s for _, _, s in scored])[:limit]


def named(skills, reference):
    """The skill with this name (hyphens, spaces and case ignored), or None."""
    key = re.sub(r"[\s_]+", "-", str(reference or "").strip().casefold())
    return next((s for s in skills if s["name"] == key), None)


# Reading a skill -------------------------------------------------------------------------------


def files_of(skill):
    """The skill's other files, as paths relative to its folder."""
    folder = skill["folder"]
    listed = []
    for path in sorted(folder.rglob("*")):
        if len(listed) >= MAX_LISTED:
            break
        relative = path.relative_to(folder)
        if path.is_file() and path.name != SKILL_FILE and not any(p.startswith(".") for p in relative.parts):
            listed.append(relative.as_posix())
    return listed


def _piece(text, offset, size):
    offset = max(0, int(offset or 0))
    if offset >= len(text) and text:
        raise SkillError("That is past the end (%d characters)." % len(text))
    end = min(len(text), offset + size)
    if end < len(text):
        # End the piece at a line break when one is near.
        cut = text.rfind("\n", offset + size // 2, end)
        end = cut + 1 if cut > offset else end
    return text[offset:end], (end if end < len(text) else None)


def read(skill, file="", offset=0, size=PIECE):
    """A piece of the skill's instructions, or of one of its text files. The first piece of the
    instructions lists the skill's other files."""
    file = str(file or "").strip().replace("\\", "/").lstrip("/")
    if file and file != SKILL_FILE:
        folder = skill["folder"].resolve()
        path = (folder / file).resolve()
        if folder not in path.parents:
            raise SkillError("Files are named inside the skill's folder, such as references/guide.md.")
        if not path.is_file():
            raise SkillError("The skill %s has no file %s." % (skill["name"], file))
        if path.suffix.lower() not in TEXT_SUFFIXES:
            raise SkillError("%s is not a text file; skills' other files are not read from here." % file)
        if path.stat().st_size > MAX_BYTES:
            raise SkillError("%s is too large to read here." % file)
        text = path.read_text(encoding="utf-8", errors="replace")
    else:
        file = ""
        text = skill["body"]
    piece, next_offset = _piece(text, offset, size)
    out = {"skill": skill["name"], "text": piece, "note": SKILLS_NOTE}
    if file:
        out["file"] = file
    if next_offset is not None:
        out["next_offset"] = next_offset
    if not file and not offset:
        listed = files_of(skill)
        if listed:
            out["files"] = listed
            out["files_note"] = "Read one with use_skill and file when the instructions point to it."
    return out


def brief(skill, size=200):
    """A skill as the model is first told about it."""
    text = skill["description"]
    return {"name": skill["name"], "description": text if len(text) <= size else text[: size - 1] + "…"}
