"""SQL scripts: CREATE TABLE (DDL) and INSERT statements (DML) for generated rows or an existing flat file."""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .file_writer import _cell
from .flatfile import FlatFileFormat, file_columns, infer_columns, read_rows
from .model import Column, TableSpec

DIALECTS = ("oracle", "sqlserver", "db2")
_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")
_NUMERIC_TYPES = ("INTEGER", "DECIMAL", "FLOAT")
_FILE_SCHEMA = "FILES"  # the schema a flat file connection shows; it means nothing in a database


def _check_dialect(dialect: str) -> None:
    if dialect not in DIALECTS:
        raise ConfigError(f"SQL dialect must be one of {DIALECTS}")


def quote_name(name: str, dialect: str) -> str:
    """Oracle and Db2 keep unquoted names in upper case; quoting avoids clashes with reserved words."""
    if dialect == "sqlserver":
        return "[" + name.replace("]", "]]") + "]"
    return '"' + name.upper().replace('"', '""') + '"'


def table_name(name: str, dialect: str, schema: str = "") -> str:
    known, _, table = name.rpartition(".")
    if not schema and known.upper() != _FILE_SCHEMA:
        schema = known
    return f"{quote_name(schema, dialect)}.{quote_name(table, dialect)}" if schema else quote_name(table, dialect)


def column_type(column: Column, dialect: str) -> str:
    kind, length = column.type, column.length
    precision, scale = column.precision, column.scale or 0
    if kind == "DECIMAL":
        precision = max(precision or 0, 18 if scale <= 8 else scale + 10)
    if dialect == "oracle":
        return {
            "STRING": f"VARCHAR2({length} CHAR)" if length and length <= 4000 else "CLOB",
            "INTEGER": f"NUMBER({max(precision or 0, 19)})", "DECIMAL": f"NUMBER({precision},{scale})",
            "FLOAT": "BINARY_DOUBLE", "DATE": "DATE", "TIME": "VARCHAR2(16)", "TIMESTAMP": "TIMESTAMP",
            "TIMESTAMP_TZ": "TIMESTAMP WITH TIME ZONE", "BOOLEAN": "NUMBER(1)", "UUID": "VARCHAR2(36)",
            "BINARY": f"RAW({length})" if length and length <= 2000 else "BLOB"}[kind]
    if dialect == "sqlserver":
        return {
            "STRING": f"NVARCHAR({length})" if length and length <= 4000 else "NVARCHAR(MAX)",
            "INTEGER": "BIGINT", "DECIMAL": f"DECIMAL({precision},{scale})", "FLOAT": "FLOAT", "DATE": "DATE",
            "TIME": "TIME", "TIMESTAMP": "DATETIME2", "TIMESTAMP_TZ": "DATETIMEOFFSET", "BOOLEAN": "BIT",
            "UUID": "UNIQUEIDENTIFIER",
            "BINARY": f"VARBINARY({length})" if length and length <= 8000 else "VARBINARY(MAX)"}[kind]
    return {
        "STRING": f"VARCHAR({length})" if length and length <= 32672 else "CLOB",
        "INTEGER": "BIGINT", "DECIMAL": f"DECIMAL({min(precision or 18, 31)},{scale})", "FLOAT": "DOUBLE", "DATE": "DATE",
        "TIME": "TIME", "TIMESTAMP": "TIMESTAMP", "TIMESTAMP_TZ": "TIMESTAMP WITH TIME ZONE", "BOOLEAN": "SMALLINT",
        "UUID": "CHAR(36)", "BINARY": f"VARBINARY({length})" if length and length <= 32672 else "BLOB"}[kind]


def create_table_sql(spec: TableSpec, dialect: str, schema: str = "") -> str:
    _check_dialect(dialect)
    lines = []
    for c in spec.columns:
        lines.append(f"    {quote_name(c.name, dialect)} {column_type(c, dialect)}" + ("" if c.nullable else " NOT NULL"))
    if spec.primary_key:
        lines.append("    PRIMARY KEY (" + ", ".join(quote_name(k, dialect) for k in spec.primary_key) + ")")
    return f"CREATE TABLE {table_name(spec.name, dialect, schema)} (\n" + ",\n".join(lines) + "\n)"


def _text(value: Any, dialect: str) -> str:
    text = "'" + str(value).replace("'", "''") + "'"
    return "N" + text if dialect == "sqlserver" else text


def sql_literal(value: Any, column: Column, dialect: str) -> str:
    """A value as SQL text. Values are Python objects (generated rows) or text (rows read from a file)."""
    if value is None:
        return "NULL"
    kind = column.type
    if isinstance(value, bool) or kind == "BOOLEAN":
        if isinstance(value, str):
            return "1" if value.strip().lower() in ("1", "y", "yes", "t", "true") else "0"
        return "1" if value else "0"
    if isinstance(value, (int, float, Decimal)):
        return _cell(value)
    if kind in _NUMERIC_TYPES and _NUMBER.fullmatch(str(value).strip()):
        return str(value).strip()
    if isinstance(value, (bytes, bytearray)) or kind == "BINARY":
        data = value.hex() if isinstance(value, (bytes, bytearray)) else str(value)
        return {"oracle": f"HEXTORAW('{data}')", "sqlserver": f"0x{data}", "db2": f"X'{data}'"}[dialect]
    if isinstance(value, (datetime, date, time)) or kind in ("DATE", "TIMESTAMP"):
        text = _cell(value).replace("T", " ")
        if dialect == "oracle" and kind == "DATE":
            # Oracle DATE holds a time as well; a date literal only takes the date part
            return f"DATE '{text}'" if len(text) == 10 else f"TO_DATE('{text[:19]}', 'YYYY-MM-DD HH24:MI:SS')"
        if dialect == "oracle" and kind == "TIMESTAMP":
            return f"TIMESTAMP '{text if len(text) > 10 else text + ' 00:00:00'}'"
        return f"'{text}'"
    return _text(value, dialect)


def insert_sql(spec_name: str, columns: list[Column], values: list[Any], dialect: str, schema: str = "") -> str:
    names = ", ".join(quote_name(c.name, dialect) for c in columns)
    literals = ", ".join(sql_literal(v, c, dialect) for v, c in zip(values, columns))
    return f"INSERT INTO {table_name(spec_name, dialect, schema)} ({names}) VALUES ({literals});"


def commit_text(dialect: str) -> str:
    return "GO\n" if dialect == "sqlserver" else "COMMIT;\n"


class SqlScriptWriter:
    """One <table>_ddl.sql and <table>_dml.sql per table, written while the rows are generated."""

    def __init__(self, out_dir: Path, dialect: str, ddl: bool = True, dml: bool = True, schema: str = "",
                 commit_every: int = 1000, encoding: str = "utf-8") -> None:
        _check_dialect(dialect)
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.dialect, self.ddl, self.dml, self.schema = dialect, ddl, dml, schema
        self.commit_every = max(1, int(commit_every))
        self.encoding = encoding
        self._dml: dict[str, Any] = {}
        self._counts: dict[str, int] = {}
        self.paths: list[Path] = []

    def _base(self, table: str) -> str:
        return re.sub(r"[^\w-]", "_", table).lower()

    def _commit_text(self) -> str:
        return commit_text(self.dialect)

    def append_dml(self, table: str, spec: TableSpec, path: Path) -> None:
        """Add INSERT statements already written to a file; that file ends with its own commit."""
        self.begin(spec, table)
        if self.dml:
            with open(path, encoding=self.encoding, newline="\n") as part:
                shutil.copyfileobj(part, self._dml[table])

    def _open(self, spec: TableSpec, table: str) -> None:
        if self.ddl:
            path = self.out_dir / f"{self._base(table)}_ddl.sql"
            path.write_text(create_table_sql(spec, self.dialect, self.schema) + ";\n"
                            + ("GO\n" if self.dialect == "sqlserver" else ""), encoding=self.encoding)
            self.paths.append(path)
        if self.dml:
            path = self.out_dir / f"{self._base(table)}_dml.sql"
            handle = open(path, "w", encoding=self.encoding, newline="\n")
            if self.dialect == "oracle":
                handle.write("SET DEFINE OFF;\n")  # so & in the data is not a substitution variable
            self._dml[table] = handle
            self.paths.append(path)
        self._counts[table] = 0

    def begin(self, spec: TableSpec, table: str) -> None:
        if table not in self._counts:
            self._open(spec, table)

    def write_values(self, table: str, spec: TableSpec, columns: list[Column], rows) -> None:
        """rows: value lists in the order of columns."""
        self.begin(spec, table)
        if not self.dml:
            return
        handle = self._dml[table]
        count = self._counts[table]
        for values in rows:
            handle.write(insert_sql(spec.name, columns, values, self.dialect, self.schema) + "\n")
            count += 1
            if count % self.commit_every == 0:
                handle.write(self._commit_text())
        self._counts[table] = count

    def write(self, table: str, spec: TableSpec, columns: list[Column], rows: list[dict]) -> None:
        self.write_values(table, spec, columns, ([row[c.name] for c in columns] for row in rows))

    def close(self) -> None:
        for table, handle in self._dml.items():
            if self._counts[table] % self.commit_every:
                handle.write(self._commit_text())
            handle.close()
        self._dml.clear()

    def __enter__(self) -> "SqlScriptWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


@dataclass
class ConvertResult:
    rows: int = 0
    columns: list[Column] = field(default_factory=list)
    paths: list[Path] = field(default_factory=list)


def convert_file(path: Path, fmt: FlatFileFormat, out_dir: Path, dialect: str, table: str = "", schema: str = "",
                 primary_key: list[str] | None = None, ddl: bool = True, dml: bool = True,
                 commit_every: int = 1000) -> ConvertResult:
    """Turn a flat file into CREATE TABLE and INSERT scripts. Types come from reading the whole file."""
    if not ddl and not dml:
        raise ConfigError("Choose DDL, DML or both")
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"File not found: {path}")
    columns = infer_columns(path, fmt, sample=None)
    names = {c.key: c.name for c in columns}
    key = []
    for k in primary_key or []:
        if k.upper() not in names:
            raise ConfigError(f"The file has no column {k}, so it cannot be the primary key")
        key.append(names[k.upper()])
    name = table or re.sub(r"\W", "_", path.stem)
    for column in columns:
        if column.name in key:
            column.nullable = False
    spec = TableSpec(name=name, columns=columns, primary_key=key)
    result = ConvertResult(columns=columns)
    with SqlScriptWriter(out_dir, dialect, ddl, dml, schema, commit_every, encoding="utf-8") as writer:
        writer.begin(spec, name)
        if dml:
            width = len(file_columns(path, fmt))
            batch: list[list] = []
            for row in read_rows(path, fmt, width):
                batch.append(row)
                result.rows += 1
                if len(batch) >= 2000:
                    writer.write_values(name, spec, columns, batch)
                    batch = []
            writer.write_values(name, spec, columns, batch)
        else:
            result.rows = sum(1 for _ in read_rows(path, fmt))
        result.paths = list(writer.paths)
    return result
