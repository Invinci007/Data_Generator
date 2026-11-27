"""In-memory SQLite adapter so the loader can be tested without Oracle/Db2/SQL Server."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from decimal import Decimal

from tdg.adapters.base import CheckConstraint, ConnectionProfile, DatabaseAdapter
from tdg.engine.model import TableSpec

sqlite3.register_adapter(Decimal, str)
sqlite3.register_adapter(date, lambda d: d.isoformat())
sqlite3.register_adapter(datetime, lambda d: d.isoformat(sep=" "))

_SQLITE_TYPES = {"STRING": "TEXT", "INTEGER": "INTEGER", "DECIMAL": "NUMERIC", "FLOAT": "REAL", "DATE": "TEXT",
                 "TIME": "TEXT", "TIMESTAMP": "TEXT", "TIMESTAMP_TZ": "TEXT", "BOOLEAN": "INTEGER", "UUID": "TEXT",
                 "BINARY": "BLOB"}


class SqliteAdapter(DatabaseAdapter):
    db_type = "sqlite"

    def __init__(self, specs: dict[str, TableSpec], checks: dict[str, list[str]] | None = None,
                 production: bool = False) -> None:
        super().__init__(ConnectionProfile("TEST_SQLITE", "sqlite", production=production))
        self.specs = {s.name.upper(): s for s in specs.values()} if isinstance(specs, dict) else specs
        self.checks = {k.upper(): v for k, v in (checks or {}).items()}

    def connect(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("PRAGMA foreign_keys = ON")
        for spec in self.specs.values():
            self.conn.execute(self._ddl(spec))
        self.conn.commit()
        self.mode = "sqlite"

    def _ddl(self, spec: TableSpec) -> str:
        s, t = spec.name.split(".")
        parts = []
        for c in spec.columns:
            parts.append(f"{self.quote(c.name)} {_SQLITE_TYPES[c.type]}" + ("" if c.nullable else " NOT NULL")
                         + ((f" DEFAULT {c.default}" if c.default.isdigit() else " DEFAULT CURRENT_TIMESTAMP")
                            if c.default else ""))
        if spec.primary_key:
            parts.append("PRIMARY KEY (" + ", ".join(self.quote(c) for c in spec.primary_key) + ")")
        for key in spec.unique_keys:
            parts.append("UNIQUE (" + ", ".join(self.quote(c) for c in key) + ")")
        for fk in spec.foreign_keys:
            rs, rt = fk.ref_table.split(".")
            parts.append("FOREIGN KEY (" + ", ".join(self.quote(c) for c in fk.columns) + ") REFERENCES "
                         + self.qualified(rs, rt) + " (" + ", ".join(self.quote(c) for c in fk.ref_columns) + ")")
        for text in self.checks.get(spec.name.upper(), []):
            parts.append(f"CHECK ({text})")
        return f"CREATE TABLE {self.qualified(s, t)} ({', '.join(parts)})"

    def qualified(self, schema, table):
        return self.quote(f"{schema}_{table}".upper())

    def server_version(self):
        return "sqlite " + sqlite3.sqlite_version

    def current_schema(self):
        return "MAIN"

    def table_exists(self, schema, table):
        return f"{schema}.{table}".upper() in self.specs

    def list_schemas(self):
        return sorted({k.split(".")[0] for k in self.specs})

    def list_tables(self, schema, pattern="%"):
        return [(k.split(".")[0], k.split(".")[1], None) for k in self.specs if k.startswith(schema.upper() + ".")]

    def _spec(self, schema, table) -> TableSpec:
        return self.specs[f"{schema}.{table}".upper()]

    def get_columns(self, schema, table):
        return list(self._spec(schema, table).columns)

    def get_keys(self, schema, table):
        spec = self._spec(schema, table)
        return list(spec.primary_key), [list(k) for k in spec.unique_keys]

    def get_foreign_keys(self, schema, table):
        return list(self._spec(schema, table).foreign_keys)

    def get_dependents(self, schema, table):
        me = f"{schema}.{table}".upper()
        return [tuple(name.split(".")) for name, spec in self.specs.items()
                if name != me and any(fk.ref_table.upper() == me for fk in spec.foreign_keys)]

    def get_check_constraints(self, schema, table):
        return [CheckConstraint(f"CK_{i}", text)
                for i, text in enumerate(self.checks.get(f"{schema}.{table}".upper(), []), start=1)]

    def get_triggers(self, schema, table):
        return []

    def limit_sql(self, select, n):
        return f"{select} LIMIT {int(n)}"

    def delete_batch_sql(self, schema, table, n):
        q = self.qualified(schema, table)
        return f"DELETE FROM {q} WHERE rowid IN (SELECT rowid FROM {q} LIMIT {int(n)})"

    def truncate_sql(self, schema, table):
        return f"DELETE FROM {self.qualified(schema, table)}"

    def count(self, table: str) -> int:
        s, t = table.split(".")
        return self.row_count(s, t)
