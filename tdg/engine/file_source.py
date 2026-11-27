"""Rows read back from the files a run has just written, so that the Loader can insert them like generated rows."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .coerce import coerce
from .errors import ConfigError, Issue
from .flatfile import FlatFileFormat, _raw_rows as raw_rows, file_columns
from .generator import JobRunner
from .model import Column, TableSpec
from .planner import TablePlan, table_order


def _value(text: str, column: Column, null_text: str):
    if text == null_text or text == "":
        return None
    if column.type == "BINARY":
        return bytes.fromhex(text)  # how file_writer writes binary values
    return coerce(text, column)


@dataclass
class FilePlan:
    """What the Loader needs to know about a table loaded from a file: no policies, as nothing is generated."""
    name: str  # job table name, upper case
    spec: TableSpec
    output: list[Column]  # the table columns that receive values
    job: Any = None


def match_columns(file_columns_: list[str], table_columns: list[str], has_header: bool) -> dict[str, str]:
    """File column -> table column: by name, ignoring case and spaces; by position when the file has no header.
    '' means the file column is not loaded."""
    if not has_header:
        return {f: (table_columns[i] if i < len(table_columns) else "") for i, f in enumerate(file_columns_)}
    by_name = {t.strip().upper(): t for t in table_columns}
    return {f: by_name.get(f.strip().upper(), "") for f in file_columns_}


def _loose_value(text: str, column: Column, fmt: FlatFileFormat) -> Any:
    """A value from someone's file. What cannot be converted goes to the database as text, so that the database decides
    and the row reaches the reject file with its reason, instead of one bad value stopping the whole load."""
    if fmt.trim:
        text = text.strip()
    if text == fmt.null_text or text == "":
        return None
    try:
        return bytes.fromhex(text) if column.type == "BINARY" else coerce(text, column)
    except (ValueError, TypeError, ArithmeticError):
        return text


class ExistingFileRows:
    """Rows of files the user already has, in the (plan, batch) form the Loader takes."""

    def __init__(self, plan: FilePlan, files: list[Path], fmt: FlatFileFormat, mapping: dict[str, str],
                 batch_size: int = 2000, max_rows: int | None = None) -> None:
        self.plan, self.files, self.fmt = plan, [Path(p) for p in files], fmt
        self.columns = file_columns(self.files[0], fmt) if self.files else []
        by_name = {c.name: c for c in plan.output}
        self.pairs = [(i, by_name[mapping[f]]) for i, f in enumerate(self.columns) if mapping.get(f) in by_name]
        self.batch_size, self.max_rows = batch_size, max_rows
        self.plans = {plan.name: plan}
        self.uneven = 0  # rows with more or fewer values than columns
        self.first_uneven = ""

    @property
    def notes(self) -> list[Issue]:
        if not self.uneven:
            return []
        return [Issue("warning", f"{self.uneven:,} rows had a different number of values from the {len(self.columns)} "
                                 f"columns, the first in {self.first_uneven}. Missing values were loaded as NULL, and "
                                 f"extra values were ignored. Check the delimiter and text qualifier.", self.plan.name)]

    def _rows(self, path: Path) -> Iterator[list[str]]:
        if file_columns(path, self.fmt) != self.columns:
            raise ConfigError(f"{path}: its columns differ from those of {self.files[0]}, so the files cannot be loaded "
                              f"together. Load them apart.")
        rows = raw_rows(path, self.fmt)
        if self.fmt.header:
            next(rows, None)
        return rows

    def run(self, limit=None, stop_after=None, skip=None) -> Iterator[tuple[FilePlan, list[dict]]]:
        width, total, batch = len(self.columns), 0, []
        for path in self.files:
            for number, cells in enumerate(self._rows(path), start=1):
                if len(cells) != width:
                    self.uneven += 1
                    self.first_uneven = self.first_uneven or f"{path.name}, row {number:,}"
                row = {}
                for index, column in self.pairs:
                    row[column.name] = _loose_value(cells[index], column, self.fmt) if index < len(cells) else None
                batch.append(row)
                total += 1
                if self.max_rows is not None and total > self.max_rows:
                    raise ConfigError(f"The files hold more than {self.max_rows:,} rows, the most one run may load "
                                      f"(max_rows_per_run in config/policy.json). Rows up to the last commit stay in "
                                      f"the table.")
                if len(batch) >= self.batch_size:
                    yield self.plan, batch
                    batch = []
        if batch:
            yield self.plan, batch


class FileRows:
    """Stands in for JobRunner in the Loader: run() yields (plan, batch) in the same order and form."""

    def __init__(self, runner: JobRunner, files: dict[str, list[Path]], fmt: FlatFileFormat) -> None:
        self.runner = runner
        self.files = files
        self.fmt = fmt

    def __getattr__(self, name):  # plans, stats, issues and so on come from the job's plan
        return getattr(self.runner, name)

    def _rows(self, plan: TablePlan, path: Path) -> Iterator[dict]:
        fmt = self.fmt
        args = {k: v for k, v in fmt.writer_args().items() if k != "lineterminator"}  # exactly how it was written
        names = [c.name for c in plan.output]
        try:
            with open(path, newline="", encoding=fmt.read_encoding()) as handle:
                reader = csv.reader(handle, **args)
                if fmt.header and next(reader, None) != names:
                    raise ConfigError(f"{path}: the header does not match the columns of {plan.spec.name}. The file "
                                      f"may have changed after it was written.")
                for line, cells in enumerate(reader, start=2 if fmt.header else 1):
                    if not cells:
                        continue
                    if len(cells) != len(names):
                        raise ConfigError(f"{path}, line {line}: {len(cells)} values, but {plan.spec.name} has "
                                          f"{len(names)} columns. Check the delimiter and text qualifier.")
                    row = {}
                    for column, text in zip(plan.output, cells):
                        try:
                            row[column.name] = _value(text, column, fmt.null_text)
                        except (ValueError, TypeError) as exc:
                            raise ConfigError(f"{path}, line {line}: {plan.spec.name}.{column.name}: the value cannot "
                                              f"be stored as {column.type}: {exc}") from exc
                    yield row
        except OSError as exc:
            raise ConfigError(f"Cannot read {path}: {exc}") from exc
        except csv.Error as exc:
            raise ConfigError(f"Cannot read {path}: {exc}. Check the delimiter and text qualifier.") from exc

    def run(self, limit=None, stop_after=None, skip=None) -> Iterator[tuple[TablePlan, list[dict]]]:
        size = self.runner.job.batch_size
        for tjob in table_order(self.runner.job, self.runner.specs):
            plan = self.runner.plans[tjob.name.upper()]
            batch: list[dict] = []
            for path in self.files.get(plan.name, ()):
                for row in self._rows(plan, Path(path)):
                    batch.append(row)
                    if len(batch) >= size:
                        yield plan, batch
                        batch = []
            if batch:
                yield plan, batch
