from __future__ import annotations

from dataclasses import dataclass


class TdgError(Exception):
    """Base class for all tool errors."""


class ConfigError(TdgError):
    """The job, template or metadata is invalid. Raised at configuration/preview time."""


class PatternError(ConfigError):
    """A regex or token pattern is invalid or cannot be satisfied."""


class DictionaryError(ConfigError):
    """A dictionary CSV file is missing or malformed."""


class ExpressionError(TdgError):
    """A safe expression is invalid or failed to evaluate."""


class ValueSpaceExhausted(TdgError):
    """No new unique value could be generated within the retry limit."""


@dataclass
class Issue:
    level: str  # "error" or "warning"
    message: str
    table: str | None = None
    column: str | None = None

    @property
    def is_error(self) -> bool:
        return self.level == "error"

    def __str__(self) -> str:
        where = ".".join(p for p in (self.table, self.column) if p)
        return f"[{self.level.upper()}] {where + ': ' if where else ''}{self.message}"
