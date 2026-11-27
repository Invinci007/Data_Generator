"""Pattern library (config/patterns.csv) and the pattern tester behind the regex editor."""
from __future__ import annotations

import csv
import random
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from .dictionaries import read_csv_rows
from .errors import ConfigError, TdgError
from .tokens import TokenContext, TokenPattern

FIELDS = ("pattern_id", "organisation", "description", "pattern", "sample")
TOKEN_SNIPPETS = (
    ("Sequence", "{{SEQ:6}}"), ("Date", "{{DATE:YYYYMMDD}}"), ("Year", "{{YEAR}}"),
    ("Current year", "{{YEAR:current}}"), ("Column", "{{COL:COLUMN_NAME}}"), ("List", "{{LIST:branches.csv}}"),
    ("Luhn", "{{CHECK:luhn}}"), ("Mod 97", "{{CHECK:mod97}}"), ("Mod 11", "{{CHECK:mod11}}"),
)


@dataclass
class PatternEntry:
    pattern_id: str
    organisation: str = ""
    description: str = ""
    pattern: str = ""
    sample: str = ""


class PatternLibrary:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.entries: list[PatternEntry] = []
        if self.path.exists():
            rows, _ = read_csv_rows(self.path, ("pattern_id", "pattern"))
            self.entries = [PatternEntry(**{k: r.get(k, "") for k in FIELDS}) for r in rows]

    def get(self, pattern_id: str) -> PatternEntry | None:
        return next((e for e in self.entries if e.pattern_id == pattern_id), None)

    def put(self, entry: PatternEntry) -> None:
        """Add, or replace the entry with the same id."""
        if not entry.pattern_id.strip() or not entry.pattern:
            raise ConfigError("A library pattern needs an id and a pattern")
        for i, e in enumerate(self.entries):
            if e.pattern_id == entry.pattern_id:
                self.entries[i] = entry
                return
        self.entries.append(entry)

    def remove(self, pattern_id: str) -> None:
        self.entries = [e for e in self.entries if e.pattern_id != pattern_id]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            for e in self.entries:
                writer.writerow([getattr(e, k) for k in FIELDS])


class _SampleRow(dict):
    """Stands in for the row while testing: {{COL:X}} shows as <X>."""

    def get(self, key, default=None):
        return f"<{key}>"


@dataclass
class PatternTrial:
    pattern: str
    ok: bool = False
    error: str = ""
    samples: list[str] = field(default_factory=list)
    min_len: int | None = None
    max_len: int | None = None  # None: depends on {{COL}} / data
    value_space: int | None = None  # None when a {{SEQ}} keeps values unique
    dependencies: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def try_pattern(text: str, *, list_loader: Callable[[str], list[str]] | None = None,
                 date_range: tuple[date, date] = (date(2020, 1, 1), date(2026, 12, 31)),
                 reference_date: date | None = None, column_length: int | None = None,
                 rows: int | None = None, count: int = 10, seed: int = 1) -> PatternTrial:
    """Parse, generate `count` samples, and report length, value space and fit (spec 8.3).
    (Not named test_*: pytest would collect it when a test module imports it.)"""
    result = PatternTrial(text)
    try:
        pattern = TokenPattern(text, list_loader=list_loader, date_range=date_range)
        result.min_len, result.max_len = pattern.length_range()
        result.dependencies = sorted(pattern.dependencies())
        result.value_space = None if pattern.has_sequence else pattern.value_space()
        counter = iter(range(1, 10 ** 9))
        ctx = TokenContext(rng=random.Random(seed), row=_SampleRow(), next_sequence=lambda: next(counter),
                           date_min=date_range[0], date_max=date_range[1],
                           reference_date=reference_date or date_range[1], list_loader=list_loader)
        result.samples = [pattern.generate(ctx) for _ in range(count)]
    except TdgError as exc:
        result.error = str(exc)
        return result
    result.ok = True
    if column_length and result.max_len is not None and result.max_len > column_length:
        result.warnings.append(f"values up to {result.max_len} characters do not fit length {column_length}")
    if rows and result.value_space is not None and result.value_space < rows:
        result.warnings.append(f"only {result.value_space:,} distinct values for {rows:,} unique rows")
    if result.dependencies:
        result.warnings.append("reads column(s) " + ", ".join(result.dependencies) + "; shown as <NAME> here")
    return result
