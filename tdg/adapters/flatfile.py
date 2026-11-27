"""A folder of delimited files used like a database: each file is a table in the schema FILES.
Rows written since the last commit are held in memory, so rollback works as it does on a database."""
from __future__ import annotations

import csv
import fnmatch
import shutil
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Sequence

from ..engine.errors import TdgError
from ..engine.file_writer import _cell
from ..engine.flatfile import FILE_EXTENSIONS, FlatFileFormat, file_columns, infer_columns, read_rows
from ..engine.model import Column, ForeignKey
from .base import AdapterError, CheckConstraint, DatabaseAdapter, LoadResult

SCHEMA = "FILES"
MIN_TEXT_LENGTH = 100  # a file has no column size: leave room beyond the longest value seen


class FlatFileAdapter(DatabaseAdapter):
    db_type = "flatfile"
    label = "Flat files"
    supports_parallel = False  # two writers appending to one file would mix their rows

    def __init__(self, profile) -> None:
        super().__init__(profile)
        self.folder = Path(profile.database or ".")
        self.out_dir = Path(profile.host) if profile.host else self.folder
        try:
            self.fmt = FlatFileFormat.from_options(profile.options)
        except TdgError as exc:
            raise AdapterError(f"Flat file format: {exc}") from exc
        self._pending: dict[str, list[list[str]]] = {}

    # --- connection -------------------------------------------------------------------------------

    def connect(self) -> None:
        if not self.profile.database:
            raise AdapterError("Choose the folder that holds the flat files")
        if not self.folder.is_dir():
            raise AdapterError(f"Folder not found: {self.folder}")
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AdapterError(f"Cannot create the output folder {self.out_dir}: {exc}") from exc
        self.conn = self
        self.mode = "flat files"

    def server_version(self) -> str:
        written = "" if self.out_dir == self.folder else f", written to {self.out_dir}"
        return f"{len(self._files())} flat file(s) in {self.folder}{written}"

    def close(self) -> None:
        self._pending.clear()
        self.conn = None

    def commit(self) -> None:
        for table, rows in self._pending.items():
            self._append(table, rows)
        self._pending.clear()

    def rollback(self) -> None:
        self._pending.clear()

    # --- files --------------------------------------------------------------------------------------

    def _files(self) -> dict[str, Path]:
        """Table name -> file. Dots become underscores, because a dot separates schema and table."""
        found: dict[str, Path] = {}
        if self.folder.is_dir():
            for path in sorted(self.folder.iterdir()):
                if path.is_file() and path.suffix.lower() in FILE_EXTENSIONS:
                    found.setdefault(path.stem.replace(".", "_"), path)
        return found

    def _source(self, table: str) -> Path:
        files = self._files()
        for name, path in files.items():
            if name.upper() == table.upper():
                return path
        raise AdapterError(f"No flat file for table {table} in {self.folder}")

    def _target(self, table: str) -> Path:
        return self.out_dir / self._source(table).name

    def current_schema(self) -> str:
        return SCHEMA

    def resolve(self, table: str) -> tuple[str, str]:
        _, _, name = table.rpartition(".")
        for known in self._files():
            if known.upper() == name.upper():
                return SCHEMA, known
        raise AdapterError(f"No flat file for table {table} in {self.folder}")

    def table_exists(self, schema, table) -> bool:
        return any(known.upper() == table.upper() for known in self._files())

    # --- catalog -----------------------------------------------------------------------------------

    def list_schemas(self) -> list[str]:
        return [SCHEMA]

    def list_tables(self, schema, pattern="%"):
        wanted = pattern.replace("%", "*").replace("_", "?").upper()
        return [(SCHEMA, name, None) for name in self._files() if fnmatch.fnmatchcase(name.upper(), wanted)]

    def get_columns(self, schema, table) -> list[Column]:
        try:
            columns = infer_columns(self._source(table), self.fmt)
        except AdapterError:
            raise
        except TdgError as exc:
            raise AdapterError(str(exc)) from exc
        for column in columns:  # a file enforces nothing: only the kind of value matters
            column.nullable = True
            column.precision = None
            if column.type == "STRING":
                column.length = max(column.length or 0, MIN_TEXT_LENGTH)
        return columns

    def get_keys(self, schema, table):
        return [], []

    def get_foreign_keys(self, schema, table) -> list[ForeignKey]:
        return []

    def get_dependents(self, schema, table):
        return []

    def get_check_constraints(self, schema, table) -> list[CheckConstraint]:
        return []

    def get_triggers(self, schema, table) -> list[str]:
        return []

    def limit_sql(self, select: str, n: int) -> str:
        return select

    def delete_batch_sql(self, schema, table, n) -> str:
        raise AdapterError("Flat files have no SQL")

    # --- reading ------------------------------------------------------------------------------------

    def _readable(self, table: str) -> Path:
        """The rows written so far when generating into another folder, else the source file."""
        target = self._target(table)
        if target.exists() and target.stat().st_size > 0:
            return target
        return self._source(table)

    def _data(self, table: str) -> tuple[list[str], list[list[str | None]]]:
        path = self._readable(table)
        columns = file_columns(path, self.fmt)
        return columns, list(read_rows(path, self.fmt, len(columns)))

    def row_count(self, schema, table) -> int:
        path = self._readable(table)
        return sum(1 for _ in read_rows(path, self.fmt))

    def has_rows(self, schema, table) -> bool:
        return next(read_rows(self._readable(table), self.fmt), None) is not None

    def _index(self, columns: list[str], name: str) -> int:
        for i, known in enumerate(columns):
            if known.upper() == name.upper():
                return i
        raise AdapterError(f"The file has no column {name}")

    def max_value(self, schema, table, column):
        columns, rows = self._data(table)
        i = self._index(columns, column)
        best = None
        for row in rows:
            if row[i] is None:
                continue
            try:
                value = Decimal(row[i])
            except InvalidOperation:
                raise AdapterError(f"{table}.{column} holds {row[i]!r}, which is not a number") from None
            best = value if best is None or value > best else best
        return best

    def fetch_existing_values(self, schema, table, columns: Sequence[str], limit=None) -> list[tuple]:
        names, rows = self._data(table)
        idx = [self._index(names, c) for c in columns]
        values = {tuple(row[i] for i in idx) for row in rows}
        values = sorted(v for v in values if all(p is not None for p in v))
        return values[:limit] if limit else values

    # --- writing -------------------------------------------------------------------------------------

    def _out_columns(self, table: str) -> list[str]:
        target = self._target(table)
        if target.exists() and target.stat().st_size > 0:
            return file_columns(target, self.fmt)
        return file_columns(self._source(table), self.fmt)

    def insert_batch(self, schema, table, columns, params) -> LoadResult:
        out = self._out_columns(table)
        idx = [self._index(columns, c) if any(k.upper() == c.upper() for k in columns) else None for c in out]
        missing = [c for c in columns if not any(k.upper() == c.upper() for k in out)]
        if missing:
            raise AdapterError(f"The file has no column {', '.join(missing)}")
        null = self.fmt.null_text
        rows = self._pending.setdefault(table, [])
        for row in params:
            rows.append([null if i is None or row[i] is None else _cell(row[i]) for i in idx])
        return LoadResult(inserted=len(params))

    def insert_rows_one_by_one(self, schema, table, columns, params) -> LoadResult:
        return self.insert_batch(schema, table, columns, params)

    def _append(self, table: str, rows: list[list[str]]) -> None:
        target = self._target(table)
        columns = self._out_columns(table)
        new = not target.exists() or target.stat().st_size == 0
        try:
            with open(target, "a", newline="", encoding=self.fmt.encoding) as f:
                writer = csv.writer(f, **self.fmt.writer_args())
                if new and self.fmt.header:
                    writer.writerow(columns)
                writer.writerows(rows)
        except (OSError, csv.Error) as exc:
            raise AdapterError(f"Cannot write {target}: {exc}") from exc

    def _rewrite(self, table: str, columns: list[str], rows: list[list[str | None]]) -> None:
        """Replace the target file; the previous content stays in <file>.bak."""
        target = self._target(table)
        null = self.fmt.null_text
        try:
            if target.exists():
                shutil.copy2(target, target.with_name(target.name + ".bak"))
            with open(target, "w", newline="", encoding=self.fmt.encoding) as f:
                writer = csv.writer(f, **self.fmt.writer_args())
                if self.fmt.header:
                    writer.writerow(columns)
                writer.writerows([null if v is None else v for v in row] for row in rows)
        except (OSError, csv.Error) as exc:
            raise AdapterError(f"Cannot write {target}: {exc}") from exc

    def truncate_allowed(self, schema, table) -> bool:
        return True

    def clear_table(self, schema, table, method="auto") -> tuple[int | None, str]:
        target = self._target(table)
        if not target.exists():
            return 0, "new file"
        before = sum(1 for _ in read_rows(target, self.fmt))
        self._rewrite(table, file_columns(target, self.fmt), [])
        return before, f"emptied (copy in {target.name}.bak)"

    def delete_keys(self, schema, table, key_columns, keys, batch=1000) -> int:
        columns, rows = self._data(table)
        idx = [self._index(columns, c) for c in key_columns]
        gone = {tuple(_cell(p) for p in key) for key in keys}
        kept = [row for row in rows if tuple(row[i] or "" for i in idx) not in gone]
        self._rewrite(table, columns, kept)
        return len(rows) - len(kept)
