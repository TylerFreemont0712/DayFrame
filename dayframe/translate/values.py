"""Stored values of the translation workbench: statuses, scopes, flags and proposal kinds.

They are written to the translation database and were written by LocForge, whose workspaces
are migrated as they are, so they must not change.
"""

TRANSLATION_STATUSES = ("draft", "needs_review", "approved", "stale", "blocked")
LANGS = ("ja", "en")
SCOPE_LEVELS = {"platform": 0, "studio": 1, "franchise": 2, "game": 3, "dlc": 4}
CONCEPT_STATUSES = ("candidate", "approved", "deprecated")
FORM_USAGES = ("preferred", "allowed", "forbidden")
MATCH_MODES = ("exact", "lemma", "regex")
FLAG_KINDS = (
    "needs_translation", "mixed_language", "partial", "source_changed", "stale",
    "needs_context", "query_open", "needs_review", "blocked",
)  # fmt: skip
PROPOSAL_STATUSES = ("pending", "accepted", "rejected", "superseded")
PROPOSAL_KINDS = ("translation", "term", "term_change", "pattern_rule", "context", "substitution")
QUERY_STATUSES = ("open", "answered", "closed")
