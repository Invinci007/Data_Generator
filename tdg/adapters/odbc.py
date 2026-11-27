"""Any database reached through an ODBC data source (DSN or connection string), using pyodbc's catalog calls.
Check constraints and triggers are not visible through ODBC, so they are not validated before a load."""
from __future__ import annotations

import fnmatch

from ..engine.model import Column, ForeignKey
from ..prereq import GUIDES
from .base import AdapterError, CheckConstraint, DatabaseAdapter

_TEXT = {1, 12, -1, -8, -9, -10}  # CHAR, VARCHAR, LONGVARCHAR, WCHAR, WVARCHAR, WLONGVARCHAR
_LONG = {-1, -10, -4}  # the LONG types; not generated
_INTEGERS = {4, 5, -5, -6}  # INTEGER, SMALLINT, BIGINT, TINYINT
_DECIMALS = {2, 3}
_FLOATS = {6, 7, 8}
_DATES = {9, 91}
_TIMES = {10, 92}
_TIMESTAMPS = {11, 93}
_BINARY = {-2, -3, -4}


def canonical_type(data_type: int, type_name: str = "") -> str:
    if data_type in _TEXT:
        return "STRING"
    if data_type in _INTEGERS:
        return "INTEGER"
    if data_type in _DECIMALS:
        return "DECIMAL"
    if data_type in _FLOATS:
        return "FLOAT"
    if data_type in _DATES:
        return "DATE"
    if data_type in _TIMES:
        return "TIME"
    if data_type in _TIMESTAMPS:
        return "TIMESTAMP"
    if data_type == -7:
        return "BOOLEAN"
    if data_type == -11:
        return "UUID"
    if data_type in _BINARY:
        return "BINARY"
    return "STRING"


class OdbcAdapter(DatabaseAdapter):
    db_type = "odbc"
    label = "ODBC"

    def __init__(self, profile) -> None:
        super().__init__(profile)
        self._dbms = ""

    def connect(self) -> None:
        try:
            import pyodbc
        except ImportError as exc:
            raise AdapterError(f"pyodbc could not be loaded ({exc})", GUIDES["sqlserver_driver"]) from exc
        p, o = self.profile, self.profile.options
        text = (p.host or o.get("connection_string") or "").strip().rstrip(";")
        dsn = (p.database or o.get("dsn") or "").strip()
        if not text and not dsn:
            raise AdapterError("Enter an ODBC data source name (DSN) or a connection string")
        parts = [text] if text else [f"DSN={dsn}"]
        if p.user:
            parts.append(f"UID={{{p.user}}}")
        if p.password:
            parts.append("PWD={" + p.password.replace("}", "}}") + "}")
        try:
            self.conn = pyodbc.connect(";".join(parts) + ";", autocommit=False)
        except pyodbc.Error as exc:
            raise AdapterError(f"ODBC connection failed: {exc}", "Check the data source in the Windows ODBC Data "
                               "Sources tool (odbcad32) and that its driver is installed.") from exc

        def info(code) -> str:
            try:
                return str(self.conn.getinfo(code) or "")
            except pyodbc.Error:
                return ""

        self._dbms = info(pyodbc.SQL_DBMS_NAME)
        self._version = info(pyodbc.SQL_DBMS_VER)
        self._quote = info(pyodbc.SQL_IDENTIFIER_QUOTE_CHAR).strip()
        self._user = info(pyodbc.SQL_USER_NAME)
        self.mode = f"ODBC ({dsn or 'connection string'})"

    def server_version(self) -> str:
        return f"{self._dbms} {self._version} ({self.mode})"

    def quote(self, identifier: str) -> str:
        q = getattr(self, "_quote", '"')
        return f"{q}{identifier.replace(q, q + q)}{q}" if q else identifier

    def current_schema(self) -> str:
        return self.profile.options.get("schema") or self._user

    def split_name(self, table: str) -> tuple[str, str]:
        schema, _, name = table.rpartition(".")
        return (schema if "." in table else self.current_schema()), name

    def resolve(self, table: str) -> tuple[str, str]:
        schema, name = self.split_name(table)
        for s, n in ((schema, name), (schema.upper(), name.upper()), ("", name)):
            if self.table_exists(s, n):
                return s, n
        raise AdapterError(f"Table {table} not found in {self.profile.name}")

    # --- catalog -----------------------------------------------------------------------------------

    def _catalog(self, call: str, *args, **kwargs) -> list:
        cur = self.conn.cursor()
        try:
            return getattr(cur, call)(*args, **kwargs).fetchall()
        finally:
            cur.close()

    def _optional(self, call: str, *args, **kwargs) -> list:
        """Not every ODBC driver has every catalog call."""
        try:
            return self._catalog(call, *args, **kwargs)
        except Exception:
            return []

    def table_exists(self, schema, table) -> bool:
        return bool(self._catalog("tables", table=table, schema=schema or None))

    def list_schemas(self) -> list[str]:
        return sorted({r.table_schem or "" for r in self._catalog("tables", tableType="TABLE")})

    def list_tables(self, schema, pattern="%"):
        wanted = pattern.replace("%", "*").replace("_", "?").upper()
        rows = self._catalog("tables", schema=schema or None, tableType="TABLE")
        return sorted((r.table_schem or "", r.table_name, None) for r in rows
                      if fnmatch.fnmatchcase(r.table_name.upper(), wanted))

    def get_columns(self, schema, table) -> list[Column]:
        columns = []
        for r in self._catalog("columns", table=table, schema=schema or None):
            kind = canonical_type(r.data_type, r.type_name or "")
            identity = "identity" in (r.type_name or "").lower() or "autoincrement" in (r.type_name or "").lower()
            column = Column(name=r.column_name, type=kind, nullable=bool(r.nullable),
                            default=r.column_def or None, identity="always" if identity else "none",
                            native_type=(r.type_name or "").upper(), supported=r.data_type not in _LONG)
            if kind == "STRING":
                column.length = r.column_size or None
            elif kind == "BINARY":
                column.length = r.column_size or None
            elif kind == "DECIMAL":
                column.precision, column.scale = r.column_size or None, r.decimal_digits or 0
            columns.append(column)
        return columns

    def get_keys(self, schema, table):
        rows = self._optional("primaryKeys", table, schema=schema or None)
        pk = [r.column_name for r in sorted(rows, key=lambda r: r.key_seq)]
        groups: dict[str, list[str]] = {}
        for r in self._optional("statistics", table, schema=schema or None, unique=True):
            if r.index_name and r.column_name and not r.non_unique:
                groups.setdefault(r.index_name, []).append(r.column_name)
        return pk, [cols for cols in groups.values() if cols != pk]

    def get_foreign_keys(self, schema, table) -> list[ForeignKey]:
        keys: dict[str, ForeignKey] = {}
        rows = self._optional("foreignKeys", foreignTable=table, foreignSchema=schema or None)
        for r in sorted(rows, key=lambda r: (r.fk_name or "", r.key_seq)):
            ref = f"{r.pktable_schem}.{r.pktable_name}" if r.pktable_schem else r.pktable_name
            fk = keys.setdefault(r.fk_name or f"{ref}:{r.fkcolumn_name}", ForeignKey([], ref, []))
            fk.columns.append(r.fkcolumn_name)
            fk.ref_columns.append(r.pkcolumn_name)
        return list(keys.values())

    def get_dependents(self, schema, table):
        rows = self._optional("foreignKeys", table=table, schema=schema or None)
        found = {(r.fktable_schem or "", r.fktable_name) for r in rows}
        return sorted(f for f in found if f != (schema, table))

    def get_check_constraints(self, schema, table) -> list[CheckConstraint]:
        return []

    def get_triggers(self, schema, table) -> list[str]:
        return []

    # --- SQL differs per product ---------------------------------------------------------------------

    def limit_sql(self, select: str, n: int) -> str:
        name = self._dbms.lower()
        if any(k in name for k in ("sql server", "access", "sybase", "adaptive")):
            head, sep, rest = select.partition(" ")
            if rest.upper().startswith("DISTINCT "):
                return f"{head} DISTINCT TOP {int(n)} {rest[9:]}"
            return f"{head} TOP {int(n)} {rest}"
        if "oracle" in name:
            return f"SELECT * FROM ({select}) WHERE ROWNUM <= {int(n)}"
        if "db2" in name or "informix" in name:
            return f"{select} FETCH FIRST {int(n)} ROWS ONLY"
        return f"{select} LIMIT {int(n)}"

    def delete_batch_sql(self, schema, table, n) -> str:
        return f"DELETE FROM {self.qualified(schema, table)}"  # no portable way to limit a DELETE

    def clear_table(self, schema, table, method="auto") -> tuple[int | None, str]:
        """TRUNCATE where the product has it, otherwise DELETE."""
        if method in ("auto", "truncate") and not self.get_dependents(schema, table):
            try:
                before = self.row_count(schema, table)
                self.truncate(schema, table)
                return before, "truncate"
            except Exception:
                self.rollback()
                if method == "truncate":
                    raise
        return self.delete_all(schema, table), "delete"
