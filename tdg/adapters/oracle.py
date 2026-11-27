"""Oracle adapter (python-oracledb). Thin mode first; thick mode with an installed client when needed."""
from __future__ import annotations

import json
import platform
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path

from ..engine.model import Column, ForeignKey
from ..paths import is_frozen
from ..prereq import GUIDES, connection_hint, find_oracle_client
from .base import AdapterError, CheckConstraint, DatabaseAdapter, LoadResult
from .type_map import is_system_not_null_check, oracle_column

THIN_LIMITATIONS = ("DPY-3010", "DPY-3001", "DPY-3015", "DPY-4011", "DPY-3012")
NCHAR_TYPES = ("NCHAR", "NVARCHAR2", "NCLOB")

# Runs in a separate process so the main process can still choose thick mode afterwards
# (python-oracledb fixes the mode when the first connection is created).
_PROBE = r"""
import json, sys
p = json.load(sys.stdin)
try:
    import oracledb
    oracledb.connect(user=p["user"], password=p["password"], dsn=p["dsn"]).close()
    print("OK")
except Exception as exc:
    print("ERR " + " ".join(str(exc).split()))
"""

_thick_lib: str | None = None  # set once thick mode is initialised in this process


def run_probe() -> int:
    """Entry point for `tdg --oracle-probe` (frozen builds): same as _PROBE, reading JSON from stdin."""
    exec(compile(_PROBE, "<oracle-probe>", "exec"), {"__name__": "__probe__"})
    return 0


class OracleAdapter(DatabaseAdapter):
    db_type = "oracle"
    label = "Oracle"
    default_port = 1521

    def __init__(self, profile) -> None:
        super().__init__(profile)
        self._schema: str | None = None
        self._columns: dict[tuple[str, str], dict[str, Column]] = {}

    # --- connection ---------------------------------------------------------------------------

    def dsn(self) -> str:
        o = self.profile.options
        if o.get("dsn"):
            return o["dsn"]
        port = self.profile.port or self.default_port
        prefix = "tcps://" if o.get("tcps") else ""
        return f"{prefix}{self.profile.host}:{port}/{self.profile.database}"

    def _probe_thin(self) -> str:
        payload = json.dumps({"user": self.profile.user, "password": self.profile.password, "dsn": self.dsn()})
        # A frozen .exe has no "python -c": use the console build (tdg.exe) with the hidden --oracle-probe
        # option; the windowed UI build has no usable stdout, so it calls its console sibling.
        if is_frozen():
            console = Path(sys.executable).with_name("tdg.exe" if platform.system() == "Windows" else "tdg")
            command = [str(console if console.exists() else sys.executable), "--oracle-probe"]
        else:
            command = [sys.executable, "-c", _PROBE]
        try:
            out = subprocess.run(command, input=payload, capture_output=True, text=True, timeout=120,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console flash
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"ERR probe failed: {exc}"
        return (out.stdout or out.stderr or "").strip()

    def _init_thick(self, oracledb, lib_dir: str | None) -> None:
        global _thick_lib
        if _thick_lib is not None or not oracledb.is_thin_mode():
            return
        try:
            # lib_dir works on Windows/macOS; on Linux the client must be on the loader path (ldconfig).
            if lib_dir and platform.system() != "Linux":
                oracledb.init_oracle_client(lib_dir=lib_dir)
            else:
                oracledb.init_oracle_client()
        except oracledb.Error as exc:
            raise AdapterError(f"Oracle thick mode could not start: {exc}", GUIDES["oracle_client"]) from exc
        _thick_lib = lib_dir or "system library path"

    def connect(self) -> None:
        try:
            import oracledb
        except ImportError as exc:
            raise AdapterError(f"oracledb is not installed ({exc})", GUIDES["oracle_driver"]) from exc
        o = self.profile.options
        wanted = str(o.get("mode", "auto")).lower()  # auto | thin | thick
        client = o.get("lib_dir")
        if not client:
            found = find_oracle_client()
            client = str(found) if found else None

        use_thick = wanted == "thick" or _thick_lib is not None
        if wanted == "auto" and not use_thick and client and oracledb.is_thin_mode():
            probe = self._probe_thin()
            if any(code in probe for code in THIN_LIMITATIONS):
                use_thick = True
        if use_thick:
            self._init_thick(oracledb, client)

        try:
            self.conn = oracledb.connect(user=self.profile.user, password=self.profile.password, dsn=self.dsn())
        except oracledb.Error as exc:
            hint = connection_hint("oracle", exc)
            if not use_thick and any(code in str(exc) for code in THIN_LIMITATIONS):
                hint = (f"Thin mode cannot connect to this database. "
                        + (f"An Oracle client was found at {client}; set \"mode\": \"thick\" in the connection "
                           f"profile options and run again." if client else GUIDES["oracle_client"]))
            raise AdapterError(f"Oracle connection failed: {exc}", hint) from exc
        self.conn.autocommit = False
        self.mode = "thin" if oracledb.is_thin_mode() else f"thick ({_thick_lib})"

    def server_version(self) -> str:
        return f"Oracle {self.conn.version} ({self.mode})"

    # --- SQL style ----------------------------------------------------------------------------

    def placeholders(self, n: int) -> str:
        return ", ".join(f":{i}" for i in range(1, n + 1))

    def positional(self, sql: str) -> str:
        parts = sql.split("?")
        return "".join(p + (f":{i}" if i < len(parts) else "") for i, p in enumerate(parts, start=1))

    def limit_sql(self, select: str, n: int) -> str:
        return f"SELECT * FROM ({select}) WHERE ROWNUM <= {int(n)}"

    def delete_batch_sql(self, schema: str, table: str, n: int) -> str:
        return f"DELETE FROM {self.qualified(schema, table)} WHERE ROWNUM <= {int(n)}"

    def current_schema(self) -> str:
        if self._schema is None:
            self._schema = self.query("SELECT SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') FROM DUAL")[0][0]
        return self._schema

    # --- catalog --------------------------------------------------------------------------------

    def table_exists(self, schema, table) -> bool:
        return bool(self.query("SELECT 1 FROM all_tables WHERE owner = :own AND table_name = :tab",
                               {"own": schema, "tab": table}))

    def list_schemas(self) -> list[str]:
        return [r[0] for r in self.query("SELECT username FROM all_users ORDER BY username")]

    def list_tables(self, schema, pattern="%"):
        return self.query("SELECT owner, table_name, num_rows FROM all_tables "
                          "WHERE owner = :own AND table_name LIKE :pat ORDER BY table_name",
                          {"own": schema, "pat": pattern})

    def get_columns(self, schema, table) -> list[Column]:
        binds = {"own": schema, "tab": table}
        try:
            rows = self.query(
                "SELECT c.column_name, c.data_type, c.data_length, c.char_length, c.char_used, c.data_precision, "
                "c.data_scale, c.nullable, c.data_default, i.generation_type, c.virtual_column "
                "FROM all_tab_cols c LEFT JOIN all_tab_identity_cols i ON i.owner = c.owner "
                "AND i.table_name = c.table_name AND i.column_name = c.column_name "
                "WHERE c.owner = :own AND c.table_name = :tab AND c.hidden_column = 'NO' ORDER BY c.column_id", binds)
        except Exception:  # Oracle 11g: no identity columns
            rows = self.query(
                "SELECT column_name, data_type, data_length, char_length, char_used, data_precision, data_scale, "
                "nullable, data_default, NULL, virtual_column FROM all_tab_cols "
                "WHERE owner = :own AND table_name = :tab AND hidden_column = 'NO' ORDER BY column_id", binds)
        columns = [oracle_column(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10]) for r in rows]
        self._columns[(schema, table)] = {c.name: c for c in columns}
        return columns

    # --- reading values -------------------------------------------------------------------------
    # Thin mode cannot read NCHAR/NVARCHAR2/NCLOB data when the national character set is not AL16UTF16
    # (DPY-3012, e.g. NLS_NCHAR_CHARACTERSET = UTF8, id 871). TO_CHAR returns the value in the database
    # character set, which thin mode reads fine. Inserts into such columns are not affected.

    def _value_expr(self, schema: str, table: str, column: str) -> str:
        cols = self._columns.get((schema, table))
        if cols is None:
            self.get_columns(schema, table)
            cols = self._columns.get((schema, table), {})
        col = cols.get(column)
        quoted = self.quote(column)
        if col is not None and col.native_type in NCHAR_TYPES:
            return f"TO_CHAR({quoted})"
        return quoted

    def fetch_existing_values(self, schema, table, columns, limit=None):
        exprs = [f"{self._value_expr(schema, table, c)} AS {self.quote(f'V{i}')}" for i, c in enumerate(columns)]
        aliases = ", ".join(self.quote(f"V{i}") for i in range(len(columns)))
        not_null = " AND ".join(f"{self.quote(c)} IS NOT NULL" for c in columns)
        sql = (f"SELECT DISTINCT {', '.join(exprs)} FROM {self.qualified(schema, table)} "
               f"WHERE {not_null} ORDER BY {aliases}")
        return self.query(self.limit_sql(sql, limit) if limit else sql)

    def max_value(self, schema, table, column):
        expr = self._value_expr(schema, table, column)
        return self.query(f"SELECT MAX({expr}) FROM {self.qualified(schema, table)}")[0][0]

    def get_keys(self, schema, table):
        binds = {"own": schema, "tab": table}
        pk: list[str] = []
        groups: "OrderedDict[str, list[str]]" = OrderedDict()
        for name, ctype, col in self.query(
                "SELECT c.constraint_name, c.constraint_type, cc.column_name FROM all_constraints c "
                "JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name "
                "AND cc.table_name = c.table_name WHERE c.owner = :own AND c.table_name = :tab "
                "AND c.constraint_type IN ('P', 'U') ORDER BY c.constraint_name, cc.position", binds):
            if ctype == "P":
                pk.append(col)
            else:
                groups.setdefault(name, []).append(col)
        for name, col in self.query(
                "SELECT ic.index_name, ic.column_name FROM all_indexes i JOIN all_ind_columns ic "
                "ON ic.index_owner = i.owner AND ic.index_name = i.index_name "
                "WHERE i.table_owner = :own AND i.table_name = :tab AND i.uniqueness = 'UNIQUE' "
                "ORDER BY ic.index_name, ic.column_position", binds):
            groups.setdefault("IDX:" + name, []).append(col)
        return pk, list(groups.values())

    def get_foreign_keys(self, schema, table) -> list[ForeignKey]:
        fks: "OrderedDict[str, ForeignKey]" = OrderedDict()
        for name, col, r_owner, r_table, r_col in self.query(
                "SELECT c.constraint_name, cc.column_name, rc.owner, rc.table_name, rcc.column_name "
                "FROM all_constraints c "
                "JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name "
                "JOIN all_constraints rc ON rc.owner = c.r_owner AND rc.constraint_name = c.r_constraint_name "
                "JOIN all_cons_columns rcc ON rcc.owner = rc.owner AND rcc.constraint_name = rc.constraint_name "
                "AND rcc.position = cc.position "
                "WHERE c.owner = :own AND c.table_name = :tab AND c.constraint_type = 'R' AND c.status = 'ENABLED' "
                "ORDER BY c.constraint_name, cc.position", {"own": schema, "tab": table}):
            fk = fks.setdefault(name, ForeignKey([], f"{r_owner}.{r_table}", []))
            fk.columns.append(col)
            fk.ref_columns.append(r_col)
        return list(fks.values())

    def get_dependents(self, schema, table):
        rows = self.query(
            "SELECT DISTINCT c.owner, c.table_name FROM all_constraints c JOIN all_constraints p "
            "ON p.owner = c.r_owner AND p.constraint_name = c.r_constraint_name "
            "WHERE c.constraint_type = 'R' AND p.owner = :own AND p.table_name = :tab",
            {"own": schema, "tab": table})
        return [(o, t) for o, t in rows if (o, t) != (schema, table)]

    def get_check_constraints(self, schema, table):
        binds = {"own": schema, "tab": table}
        try:
            rows = self.query("SELECT constraint_name, search_condition_vc FROM all_constraints WHERE owner = :own "
                              "AND table_name = :tab AND constraint_type = 'C' AND status = 'ENABLED'", binds)
        except Exception:  # before 12.2: SEARCH_CONDITION (LONG) only
            rows = self.query("SELECT constraint_name, search_condition FROM all_constraints WHERE owner = :own "
                              "AND table_name = :tab AND constraint_type = 'C' AND status = 'ENABLED'", binds)
        return [CheckConstraint(n, str(t)) for n, t in rows if t and not is_system_not_null_check(str(t))]

    def get_triggers(self, schema, table):
        return [r[0] for r in self.query("SELECT trigger_name FROM all_triggers WHERE table_owner = :own "
                                         "AND table_name = :tab AND status = 'ENABLED'",
                                         {"own": schema, "tab": table})]

    # --- insert -----------------------------------------------------------------------------------

    def executemany(self, cursor, sql, params) -> LoadResult:
        """batcherrors=True: bad rows are reported individually and the rest of the batch is kept."""
        cursor.executemany(sql, params, batcherrors=True)
        errors = cursor.getbatcherrors()
        return LoadResult(inserted=len(params) - len(errors),
                          rejected=[(e.offset, " ".join(str(e.message).split())) for e in errors])
