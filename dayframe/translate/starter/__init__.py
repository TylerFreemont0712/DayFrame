"""The starter library: common game terms, UI and system phrases, stock dialogue
and message patterns, plus business and office vocabulary, phrases and date and figure
patterns, that ship with DayFrame's translation workbench, so a new project starts with a good share of its lines
already in reach.

All of it is original, generic content written for LocForge (the workbench's origin): everyday game vocabulary,
standard menu wording, common office wording and common lines. Nothing is taken from any
particular game or company document.

This module only reads the data files (``data/*.tsv``, UTF-8, tab-separated, ``#`` starts a
comment line). Installing them is ``workbench.library.LibraryMixin.install_starter``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any, Final, Literal

#: Bump when the data changes in a way installs should know about.
STARTER_VERSION: Final = 2

PackKind = Literal["glossary", "tm", "rules"]
Kit = Literal["game", "business"]
#: The kits a pack belongs to; installing without naming packs takes one or more kits.
KITS: Final[tuple[Kit, ...]] = ("game", "business")


@dataclass(frozen=True, slots=True)
class PackInfo:
    id: str
    title: str
    kind: PackKind
    description: str
    file: str
    kit: Kit = "game"
    #: Glossary packs: the glossary they go into.
    glossary: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "kit": self.kit,
            "description": self.description,
        }


PACKS: Final[tuple[PackInfo, ...]] = (
    PackInfo(
        "terms",
        "Common game terms",
        "glossary",
        "Stats, status effects, elements, equipment and item types, classes, generic "
        "monsters, places and menu nouns. Goes into a studio-level glossary, so your "
        "game's own glossary always wins.",
        "terms.tsv",
        glossary="Starter: common game terms",
    ),
    PackInfo(
        "ui",
        "Menus and UI labels",
        "tm",
        "Title and pause menus, commands, settings, shop and result screens, loading and prompt text.",
        "ui.tsv",
    ),
    PackInfo(
        "system",
        "System messages",
        "tm",
        "Save and load, confirmations, errors, battle and field messages, rewards and notifications.",
        "system.tsv",
    ),
    PackInfo(
        "dialogue",
        "Stock dialogue",
        "tm",
        "Greetings, shop and inn lines, reactions, battle cries and other short everyday lines.",
        "dialogue.tsv",
    ),
    PackInfo(
        "patterns",
        "Message patterns",
        "rules",
        "Pattern rules for slotted messages such as 「Xを手に入れた！」 or 「XにNの"
        "ダメージ！」. A slot fills only from your glossary, a number or a placeholder.",
        "patterns.tsv",
    ),
    PackInfo(
        "storyboard-terms",
        "Storyboard and production terms",
        "glossary",
        "絵コンテ, ト書き, 口パク, カットイン, F.O., T.U. and other storyboard and "
        "animation vocabulary, for storyboards and cutscene scripts read with OCR. "
        "Goes into its own studio-level glossary.",
        "storyboard_terms.tsv",
        glossary="Starter: storyboard and production terms",
    ),
    PackInfo(
        "business-terms",
        "Business and office terms",
        "glossary",
        "Departments, job titles, HR, finance, sales, IT, meetings and document "
        "vocabulary. Goes into its own studio-level glossary.",
        "business_terms.tsv",
        kit="business",
        glossary="Starter: business and office terms",
    ),
    PackInfo(
        "business",
        "Business phrases",
        "tm",
        "Set phrases of e-mails, memos, notices, reports and presentations: greetings, "
        "requests, closings, headings and table labels.",
        "business.tsv",
        kit="business",
    ),
    PackInfo(
        "business-patterns",
        "Dates and figures",
        "rules",
        "Pattern rules for dates (2026年4月1日 → April 1, 2026), fiscal years and "
        "quarters, year-on-year changes, amounts in yen and times, both ways.",
        "business_patterns.tsv",
        kit="business",
    ),
)
PACK_IDS: Final = tuple(p.id for p in PACKS)


@dataclass(frozen=True, slots=True)
class StarterTerm:
    category: str
    ja: tuple[str, ...]  # preferred first, then allowed forms
    en: tuple[str, ...]  # preferred first, then allowed forms
    notes: str | None
    line: int


@dataclass(frozen=True, slots=True)
class StarterPhrase:
    ja: str
    en: str
    line: int


@dataclass(frozen=True, slots=True)
class StarterRule:
    name: str
    source_regex: str
    target_template: str
    slots: tuple[tuple[str, str], ...]
    priority: int
    notes: str | None
    line: int
    direction: str = "ja>en"

    def slot_map(self) -> dict[str, str]:
        return dict(self.slots)


class StarterDataError(ValueError):
    """A malformed line in a starter data file."""


def pack(pack_id: str) -> PackInfo:
    for p in PACKS:
        if p.id == pack_id:
            return p
    raise KeyError(pack_id)


def _rows(name: str) -> list[tuple[int, list[str]]]:
    text = resources.files(__package__).joinpath("data", name).read_text(encoding="utf-8")
    out: list[tuple[int, list[str]]] = []
    for no, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        out.append((no, [c.strip() for c in raw.split("\t")]))
    return out


def _split(cell: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in cell.split(";") if part.strip())


@cache
def terms(pack_id: str = "terms") -> tuple[StarterTerm, ...]:
    """``category <TAB> ja[;ja...] <TAB> en[;en...] [<TAB> notes]``"""
    info = pack(pack_id)
    if info.kind != "glossary":
        raise KeyError(pack_id)
    out: list[StarterTerm] = []
    for no, cells in _rows(info.file):
        if len(cells) < 3 or not cells[1] or not cells[2]:
            raise StarterDataError(f"{info.file}:{no}: expected category, ja, en")
        notes = cells[3] if len(cells) > 3 and cells[3] else None
        out.append(StarterTerm(cells[0], _split(cells[1]), _split(cells[2]), notes, no))
    return tuple(out)


@cache
def phrases(pack_id: str) -> tuple[StarterPhrase, ...]:
    """``ja <TAB> en``"""
    info = pack(pack_id)
    if info.kind != "tm":
        raise KeyError(pack_id)
    out: list[StarterPhrase] = []
    for no, cells in _rows(info.file):
        if len(cells) != 2 or not cells[0] or not cells[1]:
            raise StarterDataError(f"{info.file}:{no}: expected exactly ja and en")
        out.append(StarterPhrase(cells[0], cells[1], no))
    return tuple(out)


@cache
def rules(pack_id: str = "patterns") -> tuple[StarterRule, ...]:
    """``name <TAB> regex <TAB> template <TAB> slots <TAB> priority [<TAB> notes [<TAB> dir]]``

    ``slots`` is ``name=resolvers; name=resolvers`` (``-`` for none); ``dir`` is ``ja>en``
    (the default) or ``en>ja``.
    """
    info = pack(pack_id)
    if info.kind != "rules":
        raise KeyError(pack_id)
    out: list[StarterRule] = []
    for no, cells in _rows(info.file):
        if len(cells) < 5:
            raise StarterDataError(f"{info.file}:{no}: expected name, regex, template, slots, priority")
        slots: list[tuple[str, str]] = []
        if cells[3] not in ("", "-"):
            for part in _split(cells[3]):
                slot, sep, spec = part.partition("=")
                if not sep or not slot.strip() or not spec.strip():
                    raise StarterDataError(f"{info.file}:{no}: bad slot {part!r}")
                slots.append((slot.strip(), spec.strip()))
        try:
            priority = int(cells[4])
        except ValueError as exc:
            raise StarterDataError(f"{info.file}:{no}: bad priority {cells[4]!r}") from exc
        notes = cells[5] if len(cells) > 5 and cells[5] else None
        direction = cells[6] if len(cells) > 6 and cells[6] else "ja>en"
        if direction not in ("ja>en", "en>ja"):
            raise StarterDataError(f"{info.file}:{no}: bad direction {direction!r}")
        out.append(
            StarterRule(cells[0], cells[1], cells[2], tuple(sorted(slots)), priority, notes, no, direction)
        )
    return tuple(out)


def entry_count(pack_id: str) -> int:
    kind = pack(pack_id).kind
    if kind == "glossary":
        return len(terms(pack_id))
    if kind == "rules":
        return len(rules(pack_id))
    return len(phrases(pack_id))


def packs_of(kind: PackKind) -> tuple[PackInfo, ...]:
    return tuple(p for p in PACKS if p.kind == kind)


def kit_packs(kits: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """The ids of every pack in these kits, in library order."""
    unknown = sorted(set(kits) - set(KITS))
    if unknown:
        raise KeyError(unknown[0])
    return tuple(p.id for p in PACKS if p.kit in kits)


__all__ = [
    "KITS",
    "PACKS",
    "PACK_IDS",
    "STARTER_VERSION",
    "Kit",
    "PackInfo",
    "StarterDataError",
    "StarterPhrase",
    "StarterRule",
    "StarterTerm",
    "entry_count",
    "kit_packs",
    "pack",
    "packs_of",
    "phrases",
    "rules",
    "terms",
]
