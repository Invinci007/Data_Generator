"""Data profile of generated rows: nulls, distinct, unique and duplicate values, ranges, lengths, patterns."""
from __future__ import annotations

import csv
import math
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from .file_writer import _cell

MAX_DISTINCT = 200_000  # per column, to bound memory on large runs; beyond this counts are lower limits
MAX_PATTERN_VALUES = 20_000
TOP_VALUES = 5
PROFILE_COLUMNS = ("Column", "Type", "Rows", "Nulls", "Null %", "Distinct", "Unique", "Duplicates", "Min", "Max",
                   "Mean", "Std dev", "Min len", "Max len", "Avg len", "Top pattern", "Top values")


def _pattern(text: str) -> str:
    """A1-b_2 -> A9-a_9: the shape of a value."""
    out = []
    for ch in text[:40]:
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("A" if ch.isupper() else "a")
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class ColumnProfile:
    name: str
    type: str = ""
    rows: int = 0
    nulls: int = 0
    distinct: int = 0
    unique: int | None = 0  # values that occur exactly once; None when the distinct limit was reached
    duplicates: int | None = 0  # rows repeating an earlier value; None when the distinct limit was reached
    capped: bool = False
    minimum: Any = None
    maximum: Any = None
    mean: float | None = None
    stddev: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    avg_length: float | None = None
    top_pattern: str = ""
    top_values: list[tuple[str, int]] = field(default_factory=list)

    @property
    def null_pct(self) -> float:
        return 100.0 * self.nulls / self.rows if self.rows else 0.0

    def cells(self) -> list[str]:
        """Text for one line of the profile, in the order of PROFILE_COLUMNS."""
        def number(value, digits=2):
            return "" if value is None else f"{value:,.{digits}f}"

        def count(value):
            return "?" if value is None else f"{value:,}"

        distinct = f"{self.distinct:,}+" if self.capped else f"{self.distinct:,}"
        return [self.name, self.type, f"{self.rows:,}", f"{self.nulls:,}", f"{self.null_pct:.1f}", distinct,
                count(self.unique), count(self.duplicates),
                "" if self.minimum is None else _cell(self.minimum), "" if self.maximum is None else _cell(self.maximum),
                number(self.mean), number(self.stddev),
                "" if self.min_length is None else str(self.min_length),
                "" if self.max_length is None else str(self.max_length), number(self.avg_length, 1), self.top_pattern,
                ", ".join(f"{value} ({n:,})" for value, n in self.top_values)]


@dataclass
class TableProfile:
    table: str
    rows: int = 0
    duplicate_rows: int | None = 0
    columns: list[ColumnProfile] = field(default_factory=list)


class _ColumnStats:
    __slots__ = ("name", "type", "rows", "nulls", "counts", "capped", "minimum", "maximum", "n", "mean", "m2",
                 "len_min", "len_max", "len_sum", "len_n", "patterns", "pattern_seen", "comparable")

    def __init__(self, name: str, kind: str) -> None:
        self.name, self.type = name, kind
        self.rows = self.nulls = self.n = self.len_sum = self.len_n = self.pattern_seen = 0
        self.counts: Counter = Counter()
        self.capped = False
        self.minimum = self.maximum = None
        self.mean = self.m2 = 0.0
        self.len_min = self.len_max = None
        self.patterns: Counter = Counter()
        self.comparable = True

    def add(self, value: Any) -> None:
        self.rows += 1
        if value is None:
            self.nulls += 1
            return
        if not self.capped:
            if value in self.counts or len(self.counts) < MAX_DISTINCT:
                self.counts[value] += 1
            else:
                self.capped = True
        if self.comparable:
            try:
                if self.minimum is None or value < self.minimum:
                    self.minimum = value
                if self.maximum is None or value > self.maximum:
                    self.maximum = value
            except TypeError:  # mixed kinds of value: no meaningful range
                self.comparable = False
                self.minimum = self.maximum = None
        if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            self.n += 1
            number = float(value)
            delta = number - self.mean
            self.mean += delta / self.n
            self.m2 += delta * (number - self.mean)
        elif isinstance(value, str):
            length = len(value)
            self.len_min = length if self.len_min is None else min(self.len_min, length)
            self.len_max = length if self.len_max is None else max(self.len_max, length)
            self.len_sum += length
            self.len_n += 1
            if self.pattern_seen < MAX_PATTERN_VALUES:
                self.pattern_seen += 1
                self.patterns[_pattern(value)] += 1

    def result(self) -> ColumnProfile:
        filled = self.rows - self.nulls
        profile = ColumnProfile(self.name, self.type, self.rows, self.nulls, len(self.counts), capped=self.capped,
                                minimum=self.minimum, maximum=self.maximum)
        if self.capped:
            profile.unique = profile.duplicates = None
        else:
            profile.unique = sum(1 for n in self.counts.values() if n == 1)
            profile.duplicates = filled - len(self.counts)
        if self.n:
            profile.mean = self.mean
            profile.stddev = math.sqrt(self.m2 / self.n)
        if self.len_n:
            profile.min_length, profile.max_length = self.len_min, self.len_max
            profile.avg_length = self.len_sum / self.len_n
        if self.patterns:
            pattern, n = self.patterns.most_common(1)[0]
            profile.top_pattern = f"{pattern} ({100.0 * n / self.pattern_seen:.0f}%)"
        profile.top_values = [(_cell(v), n) for v, n in self.counts.most_common(TOP_VALUES)]
        return profile


class TableProfiler:
    """Feed batches of rows (dicts) with add(); result() gives the profile."""

    def __init__(self, table: str, columns: Iterable[tuple[str, str]]) -> None:
        self.table = table
        self.stats = [_ColumnStats(name, kind) for name, kind in columns]
        self.rows = 0
        self._row_hashes: set[int] = set()
        self._duplicates: int | None = 0

    def add(self, rows: Iterable[dict]) -> None:
        stats, hashes = self.stats, self._row_hashes
        for row in rows:
            self.rows += 1
            values = [row.get(s.name) for s in stats]
            for s, value in zip(stats, values):
                s.add(value)
            if self._duplicates is not None:
                h = hash(tuple(values))
                if h in hashes:
                    self._duplicates += 1
                elif len(hashes) >= MAX_DISTINCT * 5:
                    self._duplicates = None
                else:
                    hashes.add(h)

    def result(self) -> TableProfile:
        return TableProfile(self.table, self.rows, self._duplicates, [s.result() for s in self.stats])


def profile_rows(table: str, rows: list[dict], kinds: dict[str, str] | None = None) -> TableProfile:
    names = list(rows[0].keys()) if rows else []
    profiler = TableProfiler(table, [(n, (kinds or {}).get(n, "")) for n in names])
    profiler.add(rows)
    return profiler.result()


def write_profile_csv(path: Path, profiles: Iterable[TableProfile]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(("Table", "Table rows", "Duplicate rows") + PROFILE_COLUMNS)
        for t in profiles:
            duplicates = "?" if t.duplicate_rows is None else t.duplicate_rows
            for c in t.columns:
                writer.writerow([t.table, t.rows, duplicates] + c.cells())
