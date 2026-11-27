"""Microsoft SQL Server adapter (pyodbc + the best installed Microsoft ODBC driver)."""
from __future__ import annotations

import re
from collections import OrderedDict

from ..engine.model import Column, ForeignKey, TableSpec
from ..prereq import GUIDES, best_odbc_driver, connection_hint
from .base import AdapterError, CheckConstraint, DatabaseAdapter, LoadResult
from .type_map import sqlserver_column


def _brace(value: str) -> str:
    """ODBC connection-string value that may contain ; or }."""
    return "{" + str(value).replace("}", "}}") + "}"


class SqlServerAdapter(DatabaseAdapter):
    db_type = "sqlserver"
    label = "SQL Server"
    default_port = 1433

    def __init__(self, profile) -> None:
        super().__init__(profile)
        self._schema: str | None = None
        self._identity_on: str | None = None

    def connect(self) -> None:
        try:
            import pyodbc
        except ImportError as exc:
            raise AdapterError(f"pyodbc could not be loaded ({exc})", GUIDES["sqlserver_driver"]) from exc
        p, o = self.profile, self.profile.options
        driver = o.get("odbc_driver") or best_odbc_driver(list(pyodbc.drivers()))
        if not driver:
            raise AdapterError("No Microsoft ODBC driver for SQL Server is installed", GUIDES["sqlserver_odbc"])
        parts = [f"DRIVER={_brace(driver)}", f"SERVER={p.host},{p.port or self.default_port}",
                 f"DATABASE={_brace(p.database)}"]
        if o.get("trusted_connection"):
            parts.append("Trusted_Connection=yes")
        else:
            parts += [f"UID={_brace(p.user)}", f"PWD={_brace(p.password)}"]
        parts.append(f"Encrypt={'yes' if o.get('encrypt', True) else 'no'}")
        if o.get("trust_server_certificate"):
            parts.append("TrustServerCertificate=yes")
        try:
            self.conn = pyodbc.connect(";".join(parts) + ";", autocommit=False)
        except pyodbc.Error as exc:
            raise AdapterError(f"SQL Server connection failed: {exc}", connection_hint("sqlserver", exc)) from exc
        self.mode = f"ODBC driver: {driver}"

    def server_version(self) -> str:
        return self.query("SELECT @@VERSION")[0][0].splitlines()[0] + f" ({self.mode})"

    def quote(self, identifier: str) -> str:
        return "[" + identifier.replace("]", "]]") + "]"

    def current_schema(self) -> str:
        if self._schema is None:
            self._schema = self.query("SELECT SCHEMA_NAME()")[0][0]
        return self._schema

    def limit_sql(self, select: str, n: int) -> str:
        m = re.match(r"\s*SELECT\s+(DISTINCT\s+)?", select, re.IGNORECASE)
        return f"SELECT {m.group(1) or ''}TOP ({int(n)}) {select[m.end():]}"

    def delete_batch_sql(self, schema, table, n) -> str:
        return f"DELETE TOP ({int(n)}) FROM {self.qualified(schema, table)}"

    def _oid(self, schema, table) -> str:
        return self.qualified(schema, table)

    def reseed_identity(self, schema, table, column) -> bool:
        name = self.qualified(schema, table).replace("'", "''")
        self.execute(f"DBCC CHECKIDENT ('{name}', RESEED, 0)")
        self.commit()
        return True

    # --- catalog --------------------------------------------------------------------------------

    def table_exists(self, schema, table) -> bool:
        return bool(self.query("SELECT 1 FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id "
                               "WHERE s.name = ? AND t.name = ?", (schema, table)))

    def list_schemas(self):
        return [r[0] for r in self.query("SELECT name FROM sys.schemas ORDER BY name")]

    def list_tables(self, schema, pattern="%"):
        return self.query(
            "SELECT s.name, t.name, SUM(p.rows) FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "LEFT JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0, 1) "
            "WHERE s.name = ? AND t.name LIKE ? GROUP BY s.name, t.name ORDER BY t.name", (schema, pattern))

    def get_columns(self, schema, table) -> list[Column]:
        rows = self.query(
            "SELECT c.name, TYPE_NAME(c.system_type_id), c.max_length, c.precision, c.scale, c.is_nullable, "
            "dc.definition, c.is_identity, c.is_computed, c.collation_name "
            "FROM sys.columns c LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id "
            "WHERE c.object_id = OBJECT_ID(?) ORDER BY c.column_id", (self._oid(schema, table),))
        identity_insert = bool(self.profile.options.get("identity_insert"))
        return [sqlserver_column(*r, identity_insert=identity_insert) for r in rows]

    def get_keys(self, schema, table):
        pk: list[str] = []
        groups: "OrderedDict[str, list[str]]" = OrderedDict()
        for name, is_pk, col in self.query(
                "SELECT i.name, i.is_primary_key, c.name FROM sys.indexes i "
                "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
                "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
                "WHERE i.object_id = OBJECT_ID(?) AND i.is_unique = 1 AND ic.is_included_column = 0 "
                "AND i.has_filter = 0 ORDER BY i.name, ic.key_ordinal", (self._oid(schema, table),)):
            if is_pk:
                pk.append(col)
            else:
                groups.setdefault(name, []).append(col)
        return pk, list(groups.values())

    def get_foreign_keys(self, schema, table):
        fks: "OrderedDict[str, ForeignKey]" = OrderedDict()
        for name, col, r_schema, r_table, r_col in self.query(
                "SELECT fk.name, pc.name, SCHEMA_NAME(rt.schema_id), rt.name, rc.name FROM sys.foreign_keys fk "
                "JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id "
                "JOIN sys.columns pc ON pc.object_id = fkc.parent_object_id AND pc.column_id = fkc.parent_column_id "
                "JOIN sys.tables rt ON rt.object_id = fkc.referenced_object_id "
                "JOIN sys.columns rc ON rc.object_id = fkc.referenced_object_id "
                "AND rc.column_id = fkc.referenced_column_id "
                "WHERE fk.parent_object_id = OBJECT_ID(?) AND fk.is_disabled = 0 "
                "ORDER BY fk.name, fkc.constraint_column_id", (self._oid(schema, table),)):
            fk = fks.setdefault(name, ForeignKey([], f"{r_schema}.{r_table}", []))
            fk.columns.append(col)
            fk.ref_columns.append(r_col)
        return list(fks.values())

    def get_dependents(self, schema, table):
        rows = self.query("SELECT DISTINCT SCHEMA_NAME(t.schema_id), t.name FROM sys.foreign_keys fk "
                          "JOIN sys.tables t ON t.object_id = fk.parent_object_id "
                          "WHERE fk.referenced_object_id = OBJECT_ID(?)", (self._oid(schema, table),))
        return [(s, t) for s, t in rows if (s, t) != (schema, table)]

    def get_check_constraints(self, schema, table):
        return [CheckConstraint(n, str(d)) for n, d in self.query(
            "SELECT name, definition FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(?) "
            "AND is_disabled = 0", (self._oid(schema, table),))]

    def get_triggers(self, schema, table):
        return [r[0] for r in self.query("SELECT name FROM sys.triggers WHERE parent_id = OBJECT_ID(?) "
                                         "AND is_disabled = 0", (self._oid(schema, table),))]

    # --- insert -----------------------------------------------------------------------------------

    def before_insert(self, schema, table, columns, spec: TableSpec) -> None:
        identity = [c.name for c in spec.columns if c.identity == "by_default" and c.native_type]
        if any(c in identity for c in columns):
            self.execute(f"SET IDENTITY_INSERT {self.qualified(schema, table)} ON")
            self._identity_on = self.qualified(schema, table)

    def after_insert(self, schema, table, columns, spec) -> None:
        if self._identity_on:
            self.execute(f"SET IDENTITY_INSERT {self._identity_on} OFF")
            self._identity_on = None

    def executemany(self, cursor, sql, params) -> LoadResult:
        cursor.fast_executemany = True
        cursor.executemany(sql, params)
        return LoadResult(inserted=len(params))
