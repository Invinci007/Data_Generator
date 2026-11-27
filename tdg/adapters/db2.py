"""IBM Db2 LUW adapter (ibm_db / ibm_db_dbi). Uses ibm_db's bundled CLI driver, or an installed
Db2 server/client when IBM_DB_HOME pointed at it when ibm_db was installed."""
from __future__ import annotations

import os
from collections import OrderedDict

from ..engine.model import Column, ForeignKey
from ..prereq import GUIDES, connection_hint
from .base import AdapterError, CheckConstraint, DatabaseAdapter
from .type_map import db2_column


class Db2Adapter(DatabaseAdapter):
    db_type = "db2"
    label = "IBM Db2 (LUW)"
    default_port = 50000

    def __init__(self, profile) -> None:
        super().__init__(profile)
        self._schema: str | None = None

    def connect_string(self) -> str:
        p, o = self.profile, self.profile.options
        def val(v) -> str:  # CLI keyword values containing ';' must be wrapped in braces
            v = str(v)
            return "{" + v + "}" if ";" in v else v

        parts = [f"DATABASE={val(p.database)}", f"HOSTNAME={p.host}", f"PORT={p.port or self.default_port}",
                 "PROTOCOL=TCPIP", f"UID={val(p.user)}", f"PWD={val(p.password)}"]
        if o.get("ssl"):
            parts.append("SECURITY=SSL")
            if o.get("ssl_server_certificate"):
                parts.append(f"SSLServerCertificate={o['ssl_server_certificate']}")
        return ";".join(parts) + ";"

    def connect(self) -> None:
        try:
            import ibm_db_dbi
        except (ImportError, OSError) as exc:
            raise AdapterError(f"ibm_db could not be loaded ({exc})", GUIDES["db2_driver"]) from exc
        try:
            self.conn = ibm_db_dbi.connect(self.connect_string(), "", "")
        except Exception as exc:  # ibm_db raises plain Exception subclasses
            raise AdapterError(f"Db2 connection failed: {exc}", connection_hint("db2", exc)) from exc
        try:
            self.conn.set_autocommit(False)
        except AttributeError:
            pass
        home = os.environ.get("IBM_DB_HOME")
        self.mode = f"Db2 client at {home}" if home else "bundled CLI driver"

    def server_version(self) -> str:
        try:
            info = self.conn.server_info()
            return f"{info[0]} {info[1]} ({self.mode})"
        except Exception:
            return f"Db2 ({self.mode})"

    def current_schema(self) -> str:
        if self._schema is None:
            self._schema = self.query("SELECT RTRIM(CURRENT SCHEMA) FROM SYSIBM.SYSDUMMY1")[0][0]
        return self._schema

    def limit_sql(self, select: str, n: int) -> str:
        return f"{select} FETCH FIRST {int(n)} ROWS ONLY"

    def delete_batch_sql(self, schema, table, n) -> str:
        return f"DELETE FROM (SELECT * FROM {self.qualified(schema, table)} FETCH FIRST {int(n)} ROWS ONLY)"

    def truncate_sql(self, schema, table) -> str:
        return f"TRUNCATE TABLE {self.qualified(schema, table)} IMMEDIATE"  # must start its unit of work

    def reseed_identity(self, schema, table, column) -> bool:
        self.execute(f"ALTER TABLE {self.qualified(schema, table)} ALTER COLUMN {self.quote(column)} RESTART")
        self.commit()
        return True

    # --- catalog --------------------------------------------------------------------------------

    def table_exists(self, schema, table) -> bool:
        return bool(self.query("SELECT 1 FROM SYSCAT.TABLES WHERE TABSCHEMA = ? AND TABNAME = ? AND TYPE = 'T'",
                               (schema, table)))

    def list_schemas(self):
        return [r[0] for r in self.query("SELECT RTRIM(SCHEMANAME) FROM SYSCAT.SCHEMATA ORDER BY 1")]

    def list_tables(self, schema, pattern="%"):
        rows = self.query("SELECT RTRIM(TABSCHEMA), TABNAME, CARD FROM SYSCAT.TABLES "
                          "WHERE TYPE = 'T' AND TABSCHEMA = ? AND TABNAME LIKE ? ORDER BY TABNAME", (schema, pattern))
        return [(s, t, (c if c is not None and c >= 0 else None)) for s, t, c in rows]

    def get_columns(self, schema, table) -> list[Column]:
        rows = self.query(
            "SELECT COLNAME, TYPENAME, LENGTH, SCALE, NULLS, DEFAULT, IDENTITY, GENERATED, ROWCHANGETIMESTAMP, "
            "CODEPAGE FROM SYSCAT.COLUMNS WHERE TABSCHEMA = ? AND TABNAME = ? AND HIDDEN <> 'I' ORDER BY COLNO",
            (schema, table))
        return [db2_column(*r) for r in rows]

    def get_keys(self, schema, table):
        pk: list[str] = []
        groups: "OrderedDict[str, list[str]]" = OrderedDict()
        for name, ctype, col in self.query(
                "SELECT k.CONSTNAME, t.TYPE, k.COLNAME FROM SYSCAT.KEYCOLUSE k JOIN SYSCAT.TABCONST t "
                "ON t.CONSTNAME = k.CONSTNAME AND t.TABSCHEMA = k.TABSCHEMA AND t.TABNAME = k.TABNAME "
                "WHERE k.TABSCHEMA = ? AND k.TABNAME = ? AND t.TYPE IN ('P', 'U') ORDER BY k.CONSTNAME, k.COLSEQ",
                (schema, table)):
            if ctype.strip() == "P":
                pk.append(col)
            else:
                groups.setdefault(name, []).append(col)
        for name, col in self.query(
                "SELECT i.INDNAME, c.COLNAME FROM SYSCAT.INDEXES i JOIN SYSCAT.INDEXCOLUSE c "
                "ON c.INDSCHEMA = i.INDSCHEMA AND c.INDNAME = i.INDNAME "
                "WHERE i.TABSCHEMA = ? AND i.TABNAME = ? AND i.UNIQUERULE IN ('U', 'P') ORDER BY i.INDNAME, c.COLSEQ",
                (schema, table)):
            groups.setdefault("IDX:" + name, []).append(col)
        return pk, list(groups.values())

    def get_foreign_keys(self, schema, table):
        fks: "OrderedDict[str, ForeignKey]" = OrderedDict()
        for name, col, r_schema, r_table, r_col in self.query(
                "SELECT r.CONSTNAME, k.COLNAME, RTRIM(r.REFTABSCHEMA), r.REFTABNAME, pk.COLNAME "
                "FROM SYSCAT.REFERENCES r "
                "JOIN SYSCAT.KEYCOLUSE k ON k.CONSTNAME = r.CONSTNAME AND k.TABSCHEMA = r.TABSCHEMA "
                "AND k.TABNAME = r.TABNAME "
                "JOIN SYSCAT.KEYCOLUSE pk ON pk.CONSTNAME = r.REFKEYNAME AND pk.TABSCHEMA = r.REFTABSCHEMA "
                "AND pk.TABNAME = r.REFTABNAME AND pk.COLSEQ = k.COLSEQ "
                "WHERE r.TABSCHEMA = ? AND r.TABNAME = ? ORDER BY r.CONSTNAME, k.COLSEQ", (schema, table)):
            fk = fks.setdefault(name, ForeignKey([], f"{r_schema}.{r_table}", []))
            fk.columns.append(col)
            fk.ref_columns.append(r_col)
        return list(fks.values())

    def get_dependents(self, schema, table):
        rows = self.query("SELECT DISTINCT RTRIM(TABSCHEMA), TABNAME FROM SYSCAT.REFERENCES "
                          "WHERE REFTABSCHEMA = ? AND REFTABNAME = ?", (schema, table))
        return [(s, t) for s, t in rows if (s, t) != (schema, table)]

    def get_check_constraints(self, schema, table):
        return [CheckConstraint(n, str(t)) for n, t in self.query(
            "SELECT CONSTNAME, TEXT FROM SYSCAT.CHECKS WHERE TABSCHEMA = ? AND TABNAME = ? AND TYPE = 'C'",
            (schema, table))]

    def get_triggers(self, schema, table):
        return [r[0] for r in self.query("SELECT TRIGNAME FROM SYSCAT.TRIGGERS WHERE TABSCHEMA = ? AND TABNAME = ? "
                                         "AND VALID = 'Y'", (schema, table))]
