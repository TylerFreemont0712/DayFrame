"""Pattern rules: slotted regex → target template.

Slot resolvers, tried left to right (``termbase(category=item) | number | placeholder``):

* ``termbase`` / ``termbase(category=X)`` — the slot text is a whole glossary term;
  ``termbase(min_scope=franchise)`` takes only terms from franchise-, game- or DLC-level
  glossaries (names, not generic vocabulary);
* ``number`` — digits (full-width folded to ASCII; well-formed thousands separators such as
  ``1,500`` are kept, stray ones dropped);
* ``placeholder`` — the slot is made only of placeholders/markup;
* ``punct`` — closing punctuation, carried across (``。`` → ``.``, ``！`` → ``!``, empty → empty);
* ``copy`` — the text is copied unchanged;
* ``month`` / ``month(form=short)`` — a month: ``4`` → ``April`` (``Apr``) into English,
  ``April`` / ``Apr.`` → ``4`` into Japanese;
* ``weekday`` / ``weekday(form=short)`` — ``水`` / ``水曜日`` → ``Wednesday`` (``Wed``) into
  English, ``Wednesday`` / ``Wed`` → ``水`` into Japanese;
* ``year`` — a four-digit year, or a Japanese era year turned into the Western one
  (``令和8`` → ``2026``, ``平成元`` → ``1989``);
* ``ordinal`` — ``3`` → ``3rd`` into English, ``3rd`` → ``3`` into Japanese.

Digits may be full-width. A rule fires only if every slot resolves.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from ..values import SCOPE_LEVELS
from ..errors import ValidationError
from ..termbase.matcher import TermMatcher
from ..text.placeholders import PlaceholderProfile, extract

DEFAULT_RESOLVERS: Final = "termbase | number | placeholder"
_RESOLVER_RE: Final = re.compile(
    r"^(?P<name>termbase|number|placeholder|punct|copy|month|"
    r"weekday|year|ordinal)(?:\((?P<args>[^)]*)\))?$"
)
_SLOT_REF: Final = re.compile(r"\{(\w+)\}")
#: Japanese → English punctuation for the ``punct`` resolver.
_PUNCT: Final = {
    "。": ".",
    "．": ".",
    ".": ".",
    "！": "!",
    "!": "!",
    "？": "?",
    "?": "?",
    "…": "...",
    "‥": "..",
    "、": ",",
    "，": ",",
    ",": ",",
    "～": "~",
    "〜": "~",
    "~": "~",
}
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_WEEKDAYS_JA: Final = "月火水木金土日"
#: Era → the Western year before its first year, and the era's last year (None: current).
_ERAS: Final[dict[str, tuple[int, int | None]]] = {
    "令和": (2018, None),
    "平成": (1988, 31),
    "昭和": (1925, 64),
    "大正": (1911, 15),
}
_ERA_YEAR: Final = re.compile(r"^(?P<era>令和|平成|昭和|大正)\s*(?P<n>元|\d{1,2})$")
_FORM_ARGS: Final = {"month", "weekday"}


@dataclass(frozen=True, slots=True)
class RuleSpec:
    id: int
    name: str
    direction: str
    source_regex: str
    target_template: str
    slots: dict[str, str] = field(default_factory=dict)
    priority: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "direction": self.direction,
            "source_regex": self.source_regex,
            "target_template": self.target_template,
            "slots": dict(sorted(self.slots.items())),
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RuleSpec:
        return cls(
            int(d["id"]),
            str(d["name"]),
            str(d["direction"]),
            str(d["source_regex"]),
            str(d["target_template"]),
            dict(d.get("slots") or {}),
            int(d.get("priority", 0)),
        )


@dataclass(frozen=True, slots=True)
class PatternHit:
    rule_id: int
    rule_name: str
    target: str
    slots: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_name": self.rule_name,
            "target": self.target,
            "slots": self.slots,
        }


def validate_rule(source_regex: str, target_template: str, slots: dict[str, str]) -> None:
    try:
        compiled = re.compile(source_regex)
    except re.error as exc:
        raise ValidationError(f"invalid source regex: {exc}") from exc
    groups = set(compiled.groupindex)
    refs = set(_SLOT_REF.findall(target_template))
    unknown = refs - groups
    if unknown:
        raise ValidationError(f"template refers to unknown groups: {sorted(unknown)}")
    for name, spec in slots.items():
        if name not in groups:
            raise ValidationError(f"slot {name!r} is not a named group of the regex")
        _parse_resolvers(spec)


def _parse_resolvers(spec: str) -> list[tuple[str, dict[str, str]]]:
    out = []
    for part in spec.split("|"):
        part = part.strip()
        m = _RESOLVER_RE.match(part)
        if not m:
            raise ValidationError(f"unknown slot resolver {part!r}")
        args: dict[str, str] = {}
        if m.group("args"):
            for item in m.group("args").split(","):
                if "=" not in item:
                    raise ValidationError(f"bad resolver argument {item!r}")
                k, v = item.split("=", 1)
                args[k.strip()] = v.strip()
        if m.group("name") in _FORM_ARGS:
            extra = sorted(set(args) - {"form"})
            if extra or args.get("form", "long") not in ("long", "short"):
                raise ValidationError(f"{m.group('name')} takes only form=long or form=short")
        if m.group("name") == "termbase":
            extra = sorted(set(args) - {"category", "min_scope"})
            if extra:
                raise ValidationError(f"unknown termbase argument(s) {extra}; expected category, min_scope")
            if "min_scope" in args and args["min_scope"] not in SCOPE_LEVELS:
                raise ValidationError(
                    f"unknown scope {args['min_scope']!r}; expected one of {list(SCOPE_LEVELS)}"
                )
        out.append((m.group("name"), args))
    return out


def _resolve(
    value: str,
    spec: str,
    matcher: TermMatcher | None,
    source_lang: str,
    target_lang: str,
    profiles: Sequence[PlaceholderProfile],
) -> tuple[str, str] | None:
    for name, args in _parse_resolvers(spec):
        if name == "termbase" and matcher is not None:
            candidates = matcher.concepts_by_text(value, source_lang)  # type: ignore[arg-type]
            category = args.get("category")
            min_level = SCOPE_LEVELS.get(args.get("min_scope", ""), 0)
            for concept in candidates:
                if category and concept.category != category:
                    continue
                if concept.scope_level < min_level:
                    continue
                target = concept.target_text(target_lang)  # type: ignore[arg-type]
                if target:
                    return target, f"termbase:{concept.concept_id}"
        elif name == "number":
            folded = unicodedata.normalize("NFKC", value)
            if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", folded):
                return folded, "number"  # "1,500" stays "1,500"
            folded = folded.replace(",", "")
            if re.fullmatch(r"\d+(?:\.\d+)?", folded):
                return folded, "number"
        elif name == "placeholder":
            phs = extract(value, profiles)
            covered = sum(p.end - p.start for p in phs)
            if phs and covered == len(value.strip()) and value == value.strip():
                return value, "placeholder"
        elif name == "punct":
            if all(ch in _PUNCT for ch in value):
                return "".join(_PUNCT[ch] for ch in value), "punct"
        elif name == "copy":
            return value, "copy"
        elif name in ("month", "weekday", "year", "ordinal"):
            converted = _convert(name, value, target_lang, args.get("form") == "short")
            if converted is not None:
                return converted, name
    return None


def _digits(value: str) -> int | None:
    folded = unicodedata.normalize("NFKC", value).strip()
    return int(folded) if re.fullmatch(r"[0-9]{1,9}", folded) else None


def _english_index(value: str, names: Sequence[str], extra: dict[str, int]) -> int | None:
    """Position of an English month or weekday name, full or abbreviated (any case)."""
    word = unicodedata.normalize("NFKC", value).strip().rstrip(".").lower()
    if word in extra:
        return extra[word]
    for i, name in enumerate(names):
        if word == name.lower() or (len(word) == 3 and name.lower().startswith(word)):
            return i
    return None


def _convert(kind: str, value: str, target_lang: str, short: bool) -> str | None:
    if kind == "month":
        n = _digits(value)
        if target_lang == "en":
            if n is None or not 1 <= n <= 12:
                return None
            return _MONTHS[n - 1][:3] if short else _MONTHS[n - 1]
        if n is not None:
            return str(n) if 1 <= n <= 12 else None
        i = _english_index(value, _MONTHS, {"sept": 8})
        return str(i + 1) if i is not None else None
    if kind == "weekday":
        if target_lang == "en":
            day = unicodedata.normalize("NFKC", value).strip()
            day = day.removesuffix("曜日") if day.endswith("曜日") else day.removesuffix("曜")
            if len(day) != 1 or day not in _WEEKDAYS_JA:
                return None
            name = _WEEKDAYS[_WEEKDAYS_JA.index(day)]
            return name[:3] if short else name
        i = _english_index(value, _WEEKDAYS, {"tues": 1, "thur": 3, "thurs": 3})
        return _WEEKDAYS_JA[i] if i is not None else None
    if kind == "year":
        n = _digits(value)
        if n is not None:
            return str(n) if 1000 <= n <= 9999 else None
        m = _ERA_YEAR.match(unicodedata.normalize("NFKC", value).strip())
        if m is None:
            return None
        base, last = _ERAS[m.group("era")]
        year = 1 if m.group("n") == "元" else int(m.group("n"))
        if year < 1 or (last is not None and year > last):
            return None
        return str(base + year)
    # ordinal
    if target_lang == "en":
        n = _digits(value)
        if n is None:
            return None
        suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return f"{n}{suffix}"
    m2 = re.fullmatch(r"([0-9]+)(?:st|nd|rd|th)", unicodedata.normalize("NFKC", value).strip())
    return m2.group(1) if m2 else None


def _fill_template(template: str, resolved: dict[str, dict[str, Any]]) -> str:
    def sub(m: re.Match[str]) -> str:
        slot = resolved.get(m.group(1))
        return str(slot["target"]) if slot is not None else m.group(0)

    return _SLOT_REF.sub(sub, template)


def apply_rules(
    rules: Sequence[RuleSpec],
    text: str,
    matcher: TermMatcher | None,
    source_lang: str,
    target_lang: str,
    profiles: Sequence[PlaceholderProfile] = (),
) -> PatternHit | None:
    direction = f"{source_lang}>{target_lang}"
    for rule in sorted(rules, key=lambda r: (-r.priority, r.id)):
        if rule.direction != direction:
            continue
        try:
            m = re.fullmatch(rule.source_regex, text)
        except re.error:
            continue
        if not m:
            continue
        resolved: dict[str, dict[str, Any]] = {}
        ok = True
        for name, value in m.groupdict().items():
            if value is None:
                ok = False
                break
            spec = rule.slots.get(name, DEFAULT_RESOLVERS)
            result = _resolve(value, spec, matcher, source_lang, target_lang, profiles)
            if result is None:
                ok = False
                break
            resolved[name] = {"source": value, "target": result[0], "via": result[1]}
        if not ok:
            continue
        target = _fill_template(rule.target_template, resolved)
        return PatternHit(rule.id, rule.name, target, resolved)
    return None
