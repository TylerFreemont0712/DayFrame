"""Units, joining and word alignment for the editor's Chips and Align modes (D-138).

A line is cut into *units*: words (Sudachi's short units for Japanese), runs of punctuation, and
each placeholder or tag whole, so that Chips can move them and Align can link them without ever
breaking a tag. ``join`` puts reordered English units back together with ordinary spacing.

``propose`` links source spans to target spans in this order, each step using only what the
earlier ones left free: glossary hits (a form the glossary forbids is linked too, as ``avoid``,
so the editor can offer the right one), placeholders and numbers, phrase pairs the owner saved
before, and co-occurrence across the project's approved lines (the Dice coefficient), where the
position in the line breaks ties. Links are character spans, so a saved alignment survives a
tokenizer update.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from ..text.placeholders import TagKind, extract

# Words that carry grammar rather than meaning; Dice links content words only.
EN_FUNCTION_WORDS = frozenset(
    """a an the of to in on at by for from with as into onto than then and or but nor so if
    is are was were be been being am do does did done have has had will would shall should can
    could may might must it its this that these those there here which who whom whose what
    not no""".split()
)
JA_CONTENT = frozenset({"名詞", "動詞", "形容詞", "副詞", "形状詞", "代名詞", "連体詞", "感動詞"})
MAX_PHRASE_UNITS = 4
DICE_FLOOR = 0.3
DICE_MIN_PAIRS = 2
# Before a closing mark, and after an opening one, English puts no space.
_CLOSING = set(".,!?;:)]}…%”’»、。！？」』）")
_OPENING = set("([{“‘«「『（")
_EN_WORD = re.compile(r"[A-Za-z0-9]+(?:[-'’][A-Za-z0-9]+)*|[^\W\d_]+|\d+(?:[.,]\d+)*", re.UNICODE)
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Unit:
    text: str
    start: int
    end: int
    kind: str  # word, punct, number or tag
    key: str | None = None  # the lemma Dice counts; None for grammar words and marks
    tag: str = ""  # open, close or standalone, for tags

    def to_dict(self):
        return {"text": self.text, "start": self.start, "end": self.end, "kind": self.kind}


@dataclass(frozen=True, slots=True)
class Link:
    source: tuple[int, int]  # character span in the source
    target: tuple[int, int]  # character span in the target
    how: str  # term, avoid, same, phrase, dice or owner

    def to_list(self):
        return [self.source[0], self.source[1], self.target[0], self.target[1], self.how]

    @staticmethod
    def from_list(item):
        s0, s1, t0, t1 = (int(v) for v in item[:4])
        return Link((s0, s1), (t0, t1), str(item[4]) if len(item) > 4 else "owner")


@dataclass
class Cooccurrence:
    """Content-word counts over approved line pairs."""

    lines: int = 0
    source: Counter = field(default_factory=Counter)
    target: Counter = field(default_factory=Counter)
    both: Counter = field(default_factory=Counter)

    def dice(self, s, t):
        pair = self.both.get((s, t), 0)
        if pair < DICE_MIN_PAIRS:
            return 0.0
        return 2 * pair / (self.source[s] + self.target[t])


def norm(text: str) -> str:
    """The form phrase pairs and numbers are compared in."""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", text)).strip().casefold()


# ------------------------------------------------------------------------------ units
def units(text: str, lang: str, profiles=None) -> list[Unit]:
    """``text`` cut into words, punctuation runs, numbers and whole tags; spaces are dropped."""
    out: list[Unit] = []
    at = 0
    for ph in extract(text, profiles):
        out.extend(_plain_units(text, at, ph.start, lang))
        out.append(Unit(ph.original, ph.start, ph.end, "tag", None, str(ph.kind)))
        at = ph.end
    out.extend(_plain_units(text, at, len(text), lang))
    return out


def _plain_units(text, start, end, lang):
    part = text[start:end]
    if not part.strip():
        return []
    return _ja_units(part, start) if lang == "ja" else _en_units(part, start)


def _en_units(part, base):
    out = []
    at = 0
    for m in _EN_WORD.finditer(part):
        out.extend(_marks(part, at, m.start(), base))
        word = m.group()
        if word[0].isdigit():
            out.append(Unit(word, base + m.start(), base + m.end(), "number", None))
        else:
            lowered = word.lower()
            key = None if lowered in EN_FUNCTION_WORDS else _en_lemma(word)
            out.append(Unit(word, base + m.start(), base + m.end(), "word", key))
        at = m.end()
    out.extend(_marks(part, at, len(part), base))
    return out


def _marks(part, start, end, base):
    """Runs of punctuation between words, split at spaces."""
    out = []
    for m in re.finditer(r"\S+", part[start:end]):
        out.append(Unit(m.group(), base + start + m.start(), base + start + m.end(), "punct"))
    return out


def _en_lemma(word):
    from ..text.tokenize_en import lemma

    return lemma(word)


def _ja_units(part, base):
    from ..text.tokenize_ja import tokenize

    out = []
    for tok in tokenize(part, "A"):
        if not tok.surface.strip():
            continue
        start, end = base + tok.start, base + tok.end
        head = tok.pos[0] if tok.pos else ""
        if head in ("補助記号", "空白"):
            out.append(Unit(tok.surface, start, end, "punct"))
        elif tok.pos[:2] == ("名詞", "数詞") or tok.surface.isdigit():
            out.append(Unit(tok.surface, start, end, "number"))
        else:
            key = tok.lemma if head in JA_CONTENT else None
            out.append(Unit(tok.surface, start, end, "word", key))
    return _merge_numbers(out)


def _merge_numbers(out):
    """Sudachi splits 120 into 1, 2, 0 in some modes; numbers move and link as one unit."""
    merged = []
    for unit in out:
        last = merged[-1] if merged else None
        if last and last.kind == unit.kind == "number" and last.end == unit.start:
            merged[-1] = Unit(last.text + unit.text, last.start, unit.end, "number")
        else:
            merged.append(unit)
    return merged


def join(pieces: Sequence[str] | Iterable[Unit], lang: str) -> str:
    """Units (or their texts) put back into a line: Japanese runs together, English is spaced
    like prose, with no space inside brackets, quotes or tag pairs, or before closing marks."""
    texts = [p.text if isinstance(p, Unit) else str(p) for p in pieces]
    texts = [t for t in texts if t]
    if lang == "ja":
        out = ""
        for t in texts:
            if out and _ascii_word_end(out) and _ascii_word_start(t):
                out += " "
            out += t
        return out
    out = ""
    quotes_open = False
    for t in texts:
        space = bool(out)
        if t[0] == '"':
            space = space and not quotes_open  # a closing quote sits on the word before it
        elif t[0] in _CLOSING or t.startswith(("'s", "’s", "n't", "n’t")) or _is_close_tag(t):
            space = False
        if out and (out[-1] in _OPENING or _ends_with_open_tag(out) or (out[-1] == '"' and quotes_open)):
            space = False
        out += (" " if space else "") + t
        if t.count('"') % 2:
            quotes_open = not quotes_open
    return out


def _ascii_word_end(text):
    return text[-1].isascii() and text[-1].isalnum()


def _ascii_word_start(text):
    return text[0].isascii() and text[0].isalnum()


def _is_close_tag(text):
    found = extract(text)
    return len(found) == 1 and found[0].kind == TagKind.CLOSE and found[0].original == text


def _ends_with_open_tag(text):
    found = extract(text)
    return bool(found) and found[-1].kind == TagKind.OPEN and found[-1].end == len(text)


# ------------------------------------------------------------------------------ alignment
def cooccurrence(pairs: Iterable[tuple[str, str]], source_lang: str, target_lang: str) -> Cooccurrence:
    """Content-word counts over approved (source, target) pairs, for Dice links."""
    stats = Cooccurrence()
    for source, target in pairs:
        s_keys = {u.key for u in units(source, source_lang) if u.key}
        t_keys = {u.key for u in units(target, target_lang) if u.key}
        if not s_keys or not t_keys:
            continue
        stats.lines += 1
        stats.source.update(s_keys)
        stats.target.update(t_keys)
        stats.both.update((s, t) for s in s_keys for t in t_keys)
    return stats


def propose(
    source: str,
    source_lang: str,
    target: str,
    target_lang: str,
    *,
    terms: Sequence[tuple] = (),
    phrases: Mapping[str, Sequence[tuple[str, int]]] | None = None,
    stats: Cooccurrence | None = None,
    profiles=None,
) -> list[Link]:
    """Links between ``source`` and ``target``. ``terms`` are glossary hits as (start, end,
    target forms with the preferred first[, forms not to use]); ``phrases`` maps a normalized
    source phrase to its saved target phrases with counts."""
    src = units(source, source_lang, profiles)
    tgt = units(target, target_lang, profiles)
    free_s = set(range(len(src)))
    free_t = set(range(len(tgt)))
    links: list[Link] = []

    def take(s_ids, t_ids, how):
        free_s.difference_update(s_ids)
        free_t.difference_update(t_ids)
        links.append(
            Link((src[s_ids[0]].start, src[s_ids[-1]].end), (tgt[t_ids[0]].start, tgt[t_ids[-1]].end), how)
        )

    def covering(us, start, end):
        return [i for i, u in enumerate(us) if u.start < end and u.end > start]

    # 1. Glossary hits.
    for start, end, forms, *rest in terms:
        s_ids = [i for i in covering(src, start, end) if i in free_s]
        if not s_ids:
            continue
        for form, how in [(f, "term") for f in forms] + [(f, "avoid") for f in (rest[0] if rest else ())]:
            t_ids = _find(target, tgt, form, free_t)
            if t_ids:
                take(s_ids, t_ids, how)
                break
    # 2. Placeholders, tags and numbers that appear on both sides.
    for i, unit in enumerate(src):
        if i not in free_s or unit.kind not in ("tag", "number"):
            continue
        wanted = norm(unit.text)
        match = next(
            (j for j in sorted(free_t) if tgt[j].kind == unit.kind and norm(tgt[j].text) == wanted), None
        )
        if match is not None:
            take([i], [match], "same")
    # 3. Phrase pairs saved before, longest source phrase first.
    if phrases:
        for size in range(MAX_PHRASE_UNITS, 0, -1):
            for first in range(len(src) - size + 1):
                s_ids = list(range(first, first + size))
                if not free_s.issuperset(s_ids):
                    continue
                key = norm(source[src[first].start : src[first + size - 1].end])
                for phrase, _count in phrases.get(key, ()):
                    t_ids = _find(target, tgt, phrase, free_t)
                    if t_ids:
                        take(s_ids, t_ids, "phrase")
                        break
    # 4. Co-occurrence, with the position in the line breaking ties.
    if stats is not None and stats.lines:
        scored = []
        for i in free_s:
            if not src[i].key:
                continue
            for j in free_t:
                if not tgt[j].key:
                    continue
                dice = stats.dice(src[i].key, tgt[j].key)
                if dice >= DICE_FLOOR:
                    distance = abs(i / max(len(src), 1) - j / max(len(tgt), 1))
                    scored.append((dice + 0.1 * (1 - distance), i, j))
        for _score, i, j in sorted(scored, reverse=True):
            if i in free_s and j in free_t:
                take([i], [j], "dice")
    return sorted(links, key=lambda link: link.source)


def _find(text, us, phrase, free):
    """Unit indices of the first free occurrence of ``phrase`` in ``text``. It starts where a unit
    starts; the last unit may run on, so "Flame Sword" finds "Flame Swords"."""
    if not phrase:
        return None
    haystack, needle = text.casefold(), phrase.casefold()
    at = haystack.find(needle)
    while at >= 0:
        end = at + len(needle)
        ids = [i for i, u in enumerate(us) if u.start < end and u.end > at]
        if ids and free.issuperset(ids) and us[ids[0]].start == at:
            last = us[ids[-1]]
            if last.end == end or (
                last.kind == "word" and last.end - end <= 3 and text[end : last.end].isalpha()
            ):
                return ids
        at = haystack.find(needle, at + 1)
    return None


def phrase_pairs(source: str, target: str, links: Iterable[Link]) -> list[tuple[str, str]]:
    """(source phrase, target phrase) for each link worth remembering: not placeholders or
    numbers that are the same on both sides, and not forms the glossary forbids."""
    out = []
    for link in links:
        if link.how in ("same", "avoid"):
            continue
        s = source[link.source[0] : link.source[1]].strip()
        t = target[link.target[0] : link.target[1]].strip()
        if s and t and norm(s) != norm(t):
            out.append((s, t))
    return out


def check_links(source: str, target: str, links: Iterable[Link]) -> list[Link]:
    """The links that fit both texts, without overlaps on either side (the first one wins)."""
    kept: list[Link] = []
    for link in links:
        (s0, s1), (t0, t1) = link.source, link.target
        if not (0 <= s0 < s1 <= len(source) and 0 <= t0 < t1 <= len(target)):
            continue
        if any(s0 < k.source[1] and k.source[0] < s1 or t0 < k.target[1] and k.target[0] < t1 for k in kept):
            continue
        kept.append(link)
    return kept


__all__ = [
    "Cooccurrence",
    "Link",
    "Unit",
    "check_links",
    "cooccurrence",
    "join",
    "norm",
    "phrase_pairs",
    "propose",
    "units",
]
