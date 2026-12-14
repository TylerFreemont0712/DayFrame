"""Errors of the translation workbench. Their messages are shown to the owner as they are."""

from __future__ import annotations


class TranslateError(Exception):
    """Base class for every expected, user-facing translation error."""


class ValidationError(TranslateError):
    """Input failed validation (bad actor id, unknown project, invalid config...)."""


class NotFoundError(TranslateError):
    """A requested entity does not exist."""


class ConflictError(TranslateError):
    """Optimistic-locking conflict: the entity changed since the caller last read it."""

    def __init__(self, message: str, *, current_revision: int | None = None) -> None:
        super().__init__(message)
        self.current_revision = current_revision


class WorkspaceError(TranslateError):
    """The translation database is missing, unreadable or inconsistent."""


class SchemaTooNewError(WorkspaceError):
    """The database was written by a newer DayFrame than this one."""


class EncodingDetectionError(TranslateError):
    """No supported encoding could decode the given bytes."""


class PlaceholderError(TranslateError):
    """Placeholder protection or restoration failed."""
