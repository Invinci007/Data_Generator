"""DatabaseAdapter: the only code that talks to a database. One subclass per vendor."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Sequence

from ..engine.errors import TdgError
from ..engine.model import Column, ForeignKey, TableSpec

# Errors about the database itself, not about a row: every row after them fails the same way, so retrying each row
# would only fill the reject file. Space (tablespace, quota, archive or transaction log) and lost connections.
_WHOLE_DATABASE = re.compile(
    r"ORA-0165[1-4]\b|ORA-0168[38]\b|ORA-0169[01]\b|ORA-01652\b|ORA-30036\b|ORA-01536\b|ORA-00257\b"
    r"|ORA-0311[34]\b|ORA-03135\b|ORA-12541\b|DPY-1001\b|DPY-4011\b"
    r"|\(1105\)|\(9002\)|Could not allocate space|transaction log for database .* is full"
    r"|Communication link failure|\b08S01\b|TCP Provider"
    r"|SQL0289N|SQL0968C|SQL0964C|SQL30081N|SQL1224N", re.IGNORECASE)


def whole_database_problem(message: str) -> bool:
    """True when the error stops every insert, e.g. a full tablespace or a lost connection."""
    return bool(_WHOLE_DATABASE.search(message or ""))


class DatabaseStopped(TdgError):
    """The database cannot take more rows, whatever the rows hold. The run stops instead of rejecting each row."""


class AdapterError(TdgError):
    """A database operation failed. `hint` carries installation/fix guidance when known."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message + (f"\n\n{hint}" if hint else ""))
        self.hint = hint


@dataclass
class ConnectionProfile:
    name: str
    db_type: str  # oracle | db2 | sqlserver
    host: str = ""
    port: int | None = None
    database: str = ""  # Oracle service name, Db2 database, SQL Server database
    user: str = ""
    password: str = field(default="", repr=False)  # never saved
    production: bool = False
    options: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "ConnectionProfile":
        return cls(name=name, db_type=str(d.get("db_type", "")).lower(), host=d.get("host", ""),
                   port=int(d["port"]) if d.get("port") else None, database=d.get("database", ""),
                   user=d.get("user", ""), production=bool(d.get("production", False)),
                   options=dict(d.get("options") or {}))

    def to_dict(self) -> dict:
        """Everything except the password."""
        return {"db_type": self.db_type, "host": self.host, "port": self.port, "database": self.database,
                "user": self.user, "production": self.production, "options": self.options}


@dataclass
class LoadResult:
    inserted: int = 0
    rejected: list[tuple[int, str]] = field(default_factory=list)  # (row index in batch, error message)


@dataclass
class CheckConstraint:
    name: str
    text: str


class DatabaseAdapter(ABC):
    db_type: ClassVar[str] = ""
    label: ClassVar[str] = ""
    default_port: ClassVar[int | None] = None
    supports_parallel: ClassVar[bool] = True  # False when several connections cannot write at the same time

    def __init__(self, profile: ConnectionProfile) -> None:
        self.profile = profile
        self.conn = None
        self.mode = ""  # how we connected, e.g. "thin", "thick (C:\\oracle\\...)", "ODBC Driver 18"

    # --- connection --------------------------------------------------------------------------

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def server_version(self) -> str: ...

    def test_connection(self) -> str:
        if self.conn is None:
            self.connect()
        return self.server_version()

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def __enter__(self) -> "DatabaseAdapter":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- SQL helpers -------------------------------------------------------------------------

    def quote(self, identifier: str) -> str:
        return '"' + identifier.replace('"', '""') + '"'

    def qualified(self, schema: str, table: str) -> str:
        return f"{self.quote(schema)}.{self.quote(table)}" if schema else self.quote(table)

    def placeholders(self, n: int) -> str:
        return ", ".join("?" for _ in range(n))

    def query(self, sql: str, params: Sequence | dict = ()) -> list[tuple]:
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params if isinstance(params, dict) else tuple(params))
            return [tuple(r) for r in cur.fetchall()]
        finally:
            cur.close()

    def execute(self, sql: str, params: Sequence | dict = ()) -> int:
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params if isinstance(params, dict) else tuple(params))
            return cur.rowcount if cur.rowcount is not None else -1
        finally:
            cur.close()

    # --- names -----------------------------------------------------------------------------------

    @abstractmethod
    def current_schema(self) -> str: ...

    def split_name(self, table: str) -> tuple[str, str]:
        schema, _, name = table.rpartition(".")
        return (schema or self.current_schema()), name

    def resolve(self, table: str) -> tuple[str, str]:
        """(schema, table) as stored in the catalog; tries the name as given, then upper case."""
        schema, name = self.split_name(table)
        for s, n in ((schema, name), (schema.upper(), name.upper())):
            if self.table_exists(s, n):
                return s, n
        raise AdapterError(f"Table {table} not found in {self.profile.name}")

    @abstractmethod
    def table_exists(self, schema: str, table: str) -> bool: ...

    # --- catalog ---------------------------------------------------------------------------------

    @abstractmethod
    def list_schemas(self) -> list[str]: ...

    @abstractmethod
    def list_tables(self, schema: str, pattern: str = "%") -> list[tuple[str, str, int | None]]:
        """[(schema, table, approximate row count or None)]"""

    @abstractmethod
    def get_columns(self, schema: str, table: str) -> list[Column]: ...

    @abstractmethod
    def get_keys(self, schema: str, table: str) -> tuple[list[str], list[list[str]]]:
        """(primary key columns, [unique key columns from constraints and unique indexes])"""

    @abstractmethod
    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKey]: ...

    @abstractmethod
    def get_dependents(self, schema: str, table: str) -> list[tuple[str, str]]:
        """Tables with a foreign key referencing this one (enabled or not), excluding itself."""

    @abstractmethod
    def get_check_constraints(self, schema: str, table: str) -> list[CheckConstraint]: ...

    @abstractmethod
    def get_triggers(self, schema: str, table: str) -> list[str]: ...

    def get_table_spec(self, table: str) -> TableSpec:
        schema, name = self.resolve(table)
        columns = self.get_columns(schema, name)
        names = {c.name for c in columns}
        pk, uniques = self.get_keys(schema, name)
        keys: list[list[str]] = []
        for key in uniques:  # drop function-based index keys and duplicates of the PK / other keys
            if all(c in names for c in key) and key != pk and key not in keys:
                keys.append(key)
        return TableSpec(name=f"{schema}.{name}", columns=columns, primary_key=pk,
                         unique_keys=keys, foreign_keys=self.get_foreign_keys(schema, name))

    def row_count(self, schema: str, table: str) -> int:
        return int(self.query(f"SELECT COUNT(*) FROM {self.qualified(schema, table)}")[0][0])

    def has_rows(self, schema: str, table: str) -> bool:
        return bool(self.query(self.limit_sql(f"SELECT 1 FROM {self.qualified(schema, table)}", 1)))

    @abstractmethod
    def limit_sql(self, select: str, n: int) -> str: ...

    def max_value(self, schema: str, table: str, column: str):
        return self.query(f"SELECT MAX({self.quote(column)}) FROM {self.qualified(schema, table)}")[0][0]

    def fetch_existing_values(self, schema: str, table: str, columns: Sequence[str],
                              limit: int | None = None) -> list[tuple]:
        """Distinct non-null values, ordered so draws are reproducible."""
        cols = ", ".join(self.quote(c) for c in columns)
        not_null = " AND ".join(f"{self.quote(c)} IS NOT NULL" for c in columns)
        sql = f"SELECT DISTINCT {cols} FROM {self.qualified(schema, table)} WHERE {not_null} ORDER BY {cols}"
        return self.query(self.limit_sql(sql, limit) if limit else sql)

    # --- insert -----------------------------------------------------------------------------------

    def insert_sql(self, schema: str, table: str, columns: Sequence[str]) -> str:
        cols = ", ".join(self.quote(c) for c in columns)
        return f"INSERT INTO {self.qualified(schema, table)} ({cols}) VALUES ({self.placeholders(len(columns))})"

    def before_insert(self, schema: str, table: str, columns: Sequence[str], spec: TableSpec) -> None:
        """Hook, e.g. SQL Server SET IDENTITY_INSERT ON."""

    def after_insert(self, schema: str, table: str, columns: Sequence[str], spec: TableSpec) -> None:
        """Hook, e.g. SQL Server SET IDENTITY_INSERT OFF."""

    def executemany(self, cursor, sql: str, params: list[tuple]) -> LoadResult:
        """Insert all rows or raise. Vendors override for fast paths / per-row errors."""
        cursor.executemany(sql, params)
        return LoadResult(inserted=len(params))

    def insert_batch(self, schema: str, table: str, columns: Sequence[str], params: list[tuple]) -> LoadResult:
        """Fast path; raises the driver error if the batch fails (the loader then rolls back and retries)."""
        cur = self.conn.cursor()
        try:
            return self.executemany(cur, self.insert_sql(schema, table, columns), params)
        finally:
            cur.close()

    def insert_rows_one_by_one(self, schema: str, table: str, columns: Sequence[str],
                               params: list[tuple]) -> LoadResult:
        """Slow path to isolate bad rows; each failure is recorded and the rest continue."""
        sql = self.insert_sql(schema, table, columns)
        result = LoadResult()
        cur = self.conn.cursor()
        try:
            for i, row in enumerate(params):
                try:
                    cur.execute(sql, row)
                    result.inserted += 1
                except Exception as exc:  # driver-specific error classes
                    result.rejected.append((i, self.error_text(exc)))
                    if whole_database_problem(result.rejected[-1][1]):
                        break  # the other rows would fail the same way; the loader stops the run
        finally:
            cur.close()
        return result

    def error_text(self, exc: Exception) -> str:
        return " ".join(str(exc).split())

    # --- clear ------------------------------------------------------------------------------------

    def truncate_allowed(self, schema: str, table: str) -> bool:
        """Oracle and SQL Server refuse TRUNCATE on any table referenced by a foreign key."""
        return not self.get_dependents(schema, table)

    def truncate_sql(self, schema: str, table: str) -> str:
        return f"TRUNCATE TABLE {self.qualified(schema, table)}"

    def truncate(self, schema: str, table: str) -> None:
        self.commit()
        self.execute(self.truncate_sql(schema, table))
        self.commit()

    @abstractmethod
    def delete_batch_sql(self, schema: str, table: str, n: int) -> str:
        """DELETE at most n rows."""

    def delete_all(self, schema: str, table: str, batch: int = 10_000) -> int:
        total = 0
        sql = self.delete_batch_sql(schema, table, batch)
        while True:
            n = self.execute(sql)
            self.commit()
            if n == 0:
                break
            if n < 0:  # driver did not report a count
                if not self.has_rows(schema, table):
                    break
                continue
            total += n
            if n < batch:
                break
        return total

    def delete_keys(self, schema: str, table: str, key_columns: Sequence[str], keys: list[tuple],
                    batch: int = 1000) -> int:
        where = " AND ".join(f"{self.quote(c)} = ?" for c in key_columns)
        sql = f"DELETE FROM {self.qualified(schema, table)} WHERE {where}"
        sql = self.positional(sql)
        total = 0
        cur = self.conn.cursor()
        try:
            for start in range(0, len(keys), batch):
                chunk = keys[start:start + batch]
                for key in chunk:
                    cur.execute(sql, tuple(key))
                    total += max(cur.rowcount or 0, 0)
                self.commit()
        finally:
            cur.close()
        return total

    def positional(self, sql: str) -> str:
        """Turn '?' placeholders into the driver's style (Oracle overrides)."""
        return sql

    def clear_table(self, schema: str, table: str, method: str = "auto") -> tuple[int | None, str]:
        """Remove all rows. Returns (rows removed or None if unknown, method used)."""
        if method == "truncate" or (method == "auto" and self.truncate_allowed(schema, table)):
            if method == "truncate" and not self.truncate_allowed(schema, table):
                raise AdapterError(f"{schema}.{table} is referenced by a foreign key, so TRUNCATE is not "
                                   f"allowed; use method auto or delete")
            before = self.row_count(schema, table)
            self.truncate(schema, table)
            return before, "truncate"
        return self.delete_all(schema, table), "delete"

    def reseed_identity(self, schema: str, table: str, column: str) -> bool:
        """Restart an identity column after clearing. Returns False when not supported."""
        return False


def ensure_connected(adapter: DatabaseAdapter) -> None:
    if adapter.conn is None:
        raise AdapterError("Not connected")


def as_params(rows: list[dict], columns: Sequence[str]) -> list[tuple]:
    return [tuple(r[c] for c in columns) for r in rows]


def first(rows: list[tuple], default: Any = None) -> Any:
    return rows[0][0] if rows else default
