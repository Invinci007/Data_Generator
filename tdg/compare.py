"""Compare two sources row by row on key columns: table vs table, file vs file or file vs table.

Values are compared in a neutral text form, so 12.50 in a file equals the number 12.5 in a table and a date equals
the same date with a midnight time. Rows are held in memory on the left side only, up to the row limit."""
from __future__ import annotations

import csv
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterator

from .adapters.base import DatabaseAdapter
from .engine.errors import ConfigError
from .engine.expr import SafeExpression
from .engine.flatfile import FlatFileFormat, file_columns, read_rows

SAMPLE_LIMIT = 1000  # difference lines kept for the screen and the report
_PLAIN_NUMBER = re.compile(r"[+-]?(0|[1-9]\d*)(\.\d+)?")
_MIDNIGHT = re.compile(r"(\d{4}-\d{2}-\d{2})[ T]00:00:00(\.0+)?")
_TIMESTAMP = re.compile(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2}.*)")
_FETCH = 5000


def _number_text(number: Decimal) -> str:
    if not number.is_finite():
        return str(number)
    text = format(number.normalize(), "f")
    return "0" if text in ("-0", "") else text


def normalise(value: Any, trim: bool = True, ignore_case: bool = False, empty_is_null: bool = True) -> str | None:
    """The form two values are compared in. NULL stays None."""
    if value is None:
        return None
    if hasattr(value, "read"):  # a LOB from the driver
        value = value.read()
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, Decimal)):
        return _number_text(Decimal(str(value)))
    if isinstance(value, datetime):
        text = value.isoformat(sep=" ")
    elif isinstance(value, (date, time)):
        text = value.isoformat()
    elif isinstance(value, (bytes, bytearray)):
        text = bytes(value).hex()
    else:
        text = str(value)
    if trim:
        text = text.strip()
    if empty_is_null and text == "":
        return None
    if _PLAIN_NUMBER.fullmatch(text):
        try:
            return _number_text(Decimal(text))
        except InvalidOperation:
            return text
    midnight = _MIDNIGHT.fullmatch(text)
    if midnight:
        return midnight.group(1)
    stamp = _TIMESTAMP.fullmatch(text)
    if stamp:
        text = f"{stamp.group(1)} {stamp.group(2)}"
    return text.upper() if ignore_case else text


class TableSide:
    """A database table. The filter is a SQL WHERE condition."""

    def __init__(self, adapter: DatabaseAdapter, table: str, where: str = "") -> None:
        self.adapter = adapter
        self.schema, self.table = adapter.resolve(table)
        self.where = where.strip()
        if ";" in self.where:
            raise ConfigError("The filter is one WHERE condition; it may not contain ;")
        self.label = f"{adapter.profile.name}: {self.schema}.{self.table}" if self.schema else \
            f"{adapter.profile.name}: {self.table}"
        self._columns: list | None = None

    def _column_specs(self) -> list:
        if self._columns is None:
            self._columns = self.adapter.get_columns(self.schema, self.table)
        return self._columns

    def columns(self) -> list[str]:
        return [c.name for c in self._column_specs()]

    def primary_key(self) -> list[str]:
        return self.adapter.get_keys(self.schema, self.table)[0]

    def _select_item(self, name: str) -> str:
        quoted = self.adapter.quote(name)
        native = next((c.native_type for c in self._column_specs() if c.name == name), "")
        if self.adapter.db_type == "oracle" and native in ("NCHAR", "NVARCHAR2", "NCLOB"):
            return f"TO_CHAR({quoted}) AS {quoted}"  # thin mode cannot read every national character set
        return quoted

    def rows(self, columns: list[str], key: list[str], limit: int | None) -> Iterator[tuple]:
        """Ordered by the key, so a row limit takes the same range of keys on both sides."""
        items = ", ".join(self._select_item(c) for c in columns)
        sql = f"SELECT {items} FROM {self.adapter.qualified(self.schema, self.table)}"
        if self.where:
            sql += f" WHERE {self.where}"
        if key:
            sql += " ORDER BY " + ", ".join(self.adapter.quote(c) for c in key)
        if limit:
            sql = self.adapter.limit_sql(sql, limit)
        cur = self.adapter.conn.cursor()
        try:
            cur.execute(sql)
            while True:
                batch = cur.fetchmany(_FETCH)
                if not batch:
                    break
                for row in batch:
                    yield tuple(row)
        finally:
            cur.close()


class FileSide:
    """A flat file. The filter is an expression over the columns, e.g. CITY = 'Chennai' AND AMOUNT > 100."""

    def __init__(self, path: Path, fmt: FlatFileFormat, where: str = "") -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise ConfigError(f"File not found: {self.path}")
        self.fmt = fmt
        self.label = str(self.path)
        self.where = SafeExpression(where) if where.strip() else None
        self._names = file_columns(self.path, fmt)
        if not self._names:
            raise ConfigError(f"{self.path} is empty")
        if self.where is not None:
            unknown = self.where.names - {n.upper() for n in self._names}
            if unknown:
                raise ConfigError(f"Filter: the file has no column {', '.join(sorted(unknown))}")

    def columns(self) -> list[str]:
        return list(self._names)

    def primary_key(self) -> list[str]:
        return []

    def rows(self, columns: list[str], key: list[str], limit: int | None) -> Iterator[tuple]:
        upper = [n.upper() for n in self._names]
        idx = [self._names.index(c) for c in columns]
        count = 0
        for row in read_rows(self.path, self.fmt, len(self._names)):
            if self.where is not None and not self.where.evaluate(dict(zip(upper, row))):
                continue
            yield tuple(row[i] for i in idx)
            count += 1
            if limit and count >= limit:
                return


@dataclass
class Difference:
    kind: str  # different | only left | only right | duplicate left | duplicate right
    key: str
    column: str = ""
    left: str = ""
    right: str = ""


@dataclass
class CompareResult:
    left_label: str = ""
    right_label: str = ""
    key: list[str] = field(default_factory=list)
    compared_columns: list[str] = field(default_factory=list)
    only_left_columns: list[str] = field(default_factory=list)
    only_right_columns: list[str] = field(default_factory=list)
    left_rows: int = 0
    right_rows: int = 0
    matched: int = 0
    different: int = 0
    only_left: int = 0
    only_right: int = 0
    duplicate_left: int = 0
    duplicate_right: int = 0
    left_limited: bool = False
    right_limited: bool = False
    cancelled: bool = False
    column_differences: Counter = field(default_factory=Counter)
    samples: list[Difference] = field(default_factory=list)

    @property
    def identical(self) -> bool:
        return not (self.different or self.only_left or self.only_right or self.duplicate_left or self.duplicate_right)

    def summary(self) -> str:
        lines = [f"Left: {self.left_label} - {self.left_rows:,} rows read",
                 f"Right: {self.right_label} - {self.right_rows:,} rows read",
                 f"Key: {', '.join(self.key)}.  Compared columns: {len(self.compared_columns)}",
                 f"Same: {self.matched:,}   Different: {self.different:,}   Only left: {self.only_left:,}   "
                 f"Only right: {self.only_right:,}   Duplicate keys left: {self.duplicate_left:,}, "
                 f"right: {self.duplicate_right:,}"]
        if self.only_left_columns:
            lines.append(f"Columns only on the left (not compared): {', '.join(self.only_left_columns)}")
        if self.only_right_columns:
            lines.append(f"Columns only on the right (not compared): {', '.join(self.only_right_columns)}")
        if self.left_limited or self.right_limited:
            which = " and ".join(s for s, on in (("left", self.left_limited), ("right", self.right_limited)) if on)
            lines.append(f"The row limit was reached on the {which}, so some 'only' rows may exist on the other side "
                         f"beyond the limit. Raise the limit or narrow the filter to be sure.")
        if self.cancelled:
            lines.append("Cancelled: the counts are partial.")
        elif self.identical:
            lines.append("No differences found in the rows read.")
        return "\n".join(lines)


def write_report(path: Path, result: CompareResult) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        for line in result.summary().splitlines():
            writer.writerow([line])
        writer.writerow([])
        writer.writerow(["Column", "Rows that differ"])
        for column, n in result.column_differences.most_common():
            writer.writerow([column, n])
        writer.writerow([])
        writer.writerow(["Kind", "Key", "Column", "Left", "Right"])
        for d in result.samples:
            writer.writerow([d.kind, d.key, d.column, d.left, d.right])


def _resolve(names: list[str], side_columns: list[str], side: str) -> list[str]:
    by_upper = {c.upper(): c for c in side_columns}
    missing = [n for n in names if n.upper() not in by_upper]
    if missing:
        raise ConfigError(f"The {side} side has no column {', '.join(missing)}")
    return [by_upper[n.upper()] for n in names]


def compare(left, right, key: list[str], columns: list[str] | None = None, max_rows: int | None = 100_000,
            trim: bool = True, ignore_case: bool = False, empty_is_null: bool = True,
            cancel: threading.Event | None = None, progress: Callable[[str], None] | None = None,
            sample_limit: int = SAMPLE_LIMIT) -> CompareResult:
    """key: column names on both sides (any case). columns: the columns to compare; default all in common."""
    if not key:
        raise ConfigError("Choose at least one key column")
    left_all, right_all = left.columns(), right.columns()
    right_upper = {c.upper() for c in right_all}
    left_upper = {c.upper() for c in left_all}
    common = [c for c in left_all if c.upper() in right_upper]
    if columns is not None:
        wanted = {c.upper() for c in columns} | {k.upper() for k in key}
        common = [c for c in common if c.upper() in wanted]
    result = CompareResult(left.label, right.label, list(key), [c for c in common if c.upper() not in
                                                               {k.upper() for k in key}])
    result.only_left_columns = [c for c in left_all if c.upper() not in right_upper]
    result.only_right_columns = [c for c in right_all if c.upper() not in left_upper]
    left_key = _resolve(key, left_all, "left")
    right_key = _resolve(key, right_all, "right")
    value_names = result.compared_columns
    left_read = left_key + _resolve(value_names, left_all, "left")
    right_read = right_key + _resolve(value_names, right_all, "right")
    width = len(key)
    limit = (max_rows + 1) if max_rows else None  # one extra row shows whether the limit cut anything off
    cancel = cancel or threading.Event()

    def clean(row: tuple) -> tuple:
        return tuple(normalise(v, trim, ignore_case, empty_is_null) for v in row)

    def key_text(values: tuple) -> str:
        return " | ".join("<NULL>" if v is None else v for v in values)

    def sample(*args) -> None:
        if len(result.samples) < sample_limit:
            result.samples.append(Difference(*args))

    held: dict[tuple, tuple] = {}
    for row in left.rows(left_read, left_key, limit):
        if cancel.is_set():
            result.cancelled = True
            return result
        if max_rows and result.left_rows >= max_rows:
            result.left_limited = True
            break
        result.left_rows += 1
        values = clean(row)
        k = values[:width]
        if k in held:
            result.duplicate_left += 1
            sample("duplicate left", key_text(k))
        else:
            held[k] = values[width:]
        if progress and result.left_rows % _FETCH == 0:
            progress(f"Read {result.left_rows:,} rows on the left")

    seen_right: set[tuple] = set()
    for row in right.rows(right_read, right_key, limit):
        if cancel.is_set():
            result.cancelled = True
            return result
        if max_rows and result.right_rows >= max_rows:
            result.right_limited = True
            break
        result.right_rows += 1
        values = clean(row)
        k = values[:width]
        if k in seen_right:
            result.duplicate_right += 1
            sample("duplicate right", key_text(k))
            continue
        seen_right.add(k)
        other = held.pop(k, None)
        if other is None:
            result.only_right += 1
            sample("only right", key_text(k))
            continue
        differs = False
        for name, a, b in zip(value_names, other, values[width:]):
            if a != b:
                differs = True
                result.column_differences[name] += 1
                sample("different", key_text(k), name, "<NULL>" if a is None else a, "<NULL>" if b is None else b)
        if differs:
            result.different += 1
        else:
            result.matched += 1
        if progress and result.right_rows % _FETCH == 0:
            progress(f"Compared {result.right_rows:,} rows")

    result.only_left = len(held)
    for k in held:
        if len(result.samples) >= sample_limit:
            break
        sample("only left", key_text(k))
    return result
