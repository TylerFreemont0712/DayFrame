"""Frozen settings records built from and written to plain JSON-shaped dicts.

Project settings and format profiles are stored as JSON and hashed, so they need a strict,
stable shape: unknown keys are refused, nested records and tuples are rebuilt, enum and
literal values are checked. Each record class lists its own range checks in `checks`.
"""

from __future__ import annotations

import dataclasses
import enum
import types
import typing
from functools import cache
from typing import Any, Literal

from .errors import ValidationError


@cache
def _hints(cls):
    return typing.get_type_hints(cls)


def _convert(kind, value, where):
    origin = typing.get_origin(kind)
    args = typing.get_args(kind)
    if origin in (typing.Union, types.UnionType):
        if value is None and type(None) in args:
            return None
        options = [a for a in args if a is not type(None)]
        errors = []
        for option in options:
            try:
                return _convert(option, value, where)
            except ValidationError as exc:
                errors.append(str(exc))
        raise ValidationError(errors[0] if errors else f"{where}: unexpected value {value!r}")
    if origin is Literal:
        if value not in args:
            raise ValidationError(f"{where}: {value!r} is not one of {', '.join(map(repr, args))}")
        return value
    if origin is tuple:
        if not isinstance(value, (list, tuple)):
            raise ValidationError(f"{where}: expected a list")
        item = args[0] if args else Any
        return tuple(_convert(item, v, f"{where}[{i}]") for i, v in enumerate(value))
    if isinstance(kind, type) and dataclasses.is_dataclass(kind):
        if isinstance(value, kind):
            return value
        if not isinstance(value, dict):
            raise ValidationError(f"{where}: expected an object")
        return kind.from_dict(value, where=where)
    if isinstance(kind, type) and issubclass(kind, enum.Enum):
        try:
            return kind(value)
        except ValueError:
            raise ValidationError(f"{where}: unknown value {value!r}") from None
    if kind is bool:
        if not isinstance(value, bool):
            raise ValidationError(f"{where}: expected true or false")
        return value
    if kind is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(f"{where}: expected a whole number")
        return value
    if kind is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError(f"{where}: expected a number")
        return float(value)
    if kind is str:
        if not isinstance(value, str):
            raise ValidationError(f"{where}: expected text")
        return value
    return value


def _plain(value):
    if isinstance(value, Record):
        return value.to_dict()
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


class Record:
    """Mixin for `@dataclass(frozen=True)` settings records."""

    @classmethod
    def from_dict(cls, data, where=""):
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ValidationError(f"{where or cls.__name__}: expected an object")
        hints = _hints(cls)
        names = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(data) - names)
        if unknown:
            raise ValidationError(f"{where or cls.__name__}: unknown setting {unknown[0]!r}")
        values = {}
        for name, value in data.items():
            values[name] = _convert(hints[name], value, f"{where}.{name}" if where else name)
        record = cls(**values)
        record.check()
        return record

    def check(self):
        """Raise ValidationError when a value is out of range."""

    def to_dict(self):
        return {f.name: _plain(getattr(self, f.name)) for f in dataclasses.fields(self)}

    def replace(self, **changes):
        record = dataclasses.replace(self, **changes)
        record.check()
        return record

    @classmethod
    def field_names(cls):
        return tuple(f.name for f in dataclasses.fields(cls))


def in_range(value, low, high, name):
    if value is not None and not low <= value <= high:
        raise ValidationError(f"{name} must be between {low} and {high}")
