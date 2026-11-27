"""Repository tables in a database: run history (machine, user, status, row counts, error, log file), inserted
keys (purge from any machine), saved jobs with versions, and shared connection profiles (never passwords).

Tables (prefix configurable, default TDG_):
    <P>RUN        one row per run; RUN_SEQ comes from the <P>SEQ sequence, so it is unique across machines
    <P>RUN_TABLE  per run and table: inserted / rejected / cleared rows, reject file
    <P>RUN_KEY    primary-key values inserted by a run (Purge run, "only TDG rows" clearing)
    <P>JOB        saved jobs; JOB_NAME + VERSION is unique, saving again adds a version
    <P>TEXT       long text (job JSON) split into 3000-character parts, so no LOB types are needed
    <P>CONNECTION shared connection profiles without passwords

Every write is committed at once on the repository's own connection, independent of the data load.
"""
from __future__ import annotations

import getpass
import json
import platform
import socket
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.base import ConnectionProfile, DatabaseAdapter
from .engine.errors import ConfigError

TEXT_PART = 3000
DB_TYPES = ("oracle", "db2", "sqlserver")

_TYPES = {
    "oracle": {"id": "NUMBER(19)", "int": "NUMBER(19)", "num": "NUMBER(12,1)", "ts": "TIMESTAMP", "str": "VARCHAR2({n})"},
    "db2": {"id": "BIGINT", "int": "BIGINT", "num": "DECIMAL(12,1)", "ts": "TIMESTAMP", "str": "VARCHAR({n})"},
    "sqlserver": {"id": "BIGINT", "int": "BIGINT", "num": "DECIMAL(12,1)", "ts": "DATETIME2", "str": "NVARCHAR({n})"},
}
# table -> [(column, type, size, nullable)]
COLUMNS: dict[str, list[tuple[str, str, int | None, bool]]] = {
    "RUN": [
        ("RUN_SEQ", "id", None, False), ("RUN_ID", "str", 40, False), ("JOB_NAME", "str", 200, True),
        ("JOB_VERSION", "int", None, True), ("JOB_FILE", "str", 500, True), ("MACHINE", "str", 128, True),
        ("OS_USER", "str", 128, True), ("DB_USER", "str", 128, True), ("TOOL_VERSION", "str", 20, True),
        ("TARGET_PROFILE", "str", 128, True), ("TARGET_ID", "str", 400, True), ("SEED", "int", None, True),
        ("STARTED", "ts", None, True), ("FINISHED", "ts", None, True), ("STATUS", "str", 20, False),
        ("ROWS_INSERTED", "int", None, True), ("ROWS_REJECTED", "int", None, True),
        ("ROWS_CLEARED", "int", None, True), ("ERROR_MESSAGE", "str", 2000, True), ("LOG_FILE", "str", 500, True),
    ],
    "RUN_TABLE": [
        ("RUN_SEQ", "id", None, False), ("TABLE_NAME", "str", 257, False), ("ROWS_INSERTED", "int", None, True),
        ("ROWS_REJECTED", "int", None, True), ("ROWS_CLEARED", "int", None, True),
        ("CLEAR_METHOD", "str", 40, True), ("SECONDS", "num", None, True), ("REJECT_FILE", "str", 500, True),
    ],
    "RUN_KEY": [
        ("RUN_SEQ", "id", None, False), ("TABLE_NAME", "str", 257, False), ("KEY_COLUMNS", "str", 1000, False),
        ("KEY_VALUE", "str", 2000, False),
    ],
    "JOB": [
        ("JOB_ID", "id", None, False), ("JOB_NAME", "str", 200, False), ("VERSION", "int", None, False),
        ("DESCRIPTION", "str", 1000, True), ("TABLES", "str", 1000, True), ("SEED", "int", None, True),
        ("ROWS_ESTIMATE", "int", None, True), ("CREATED_BY", "str", 128, True),
        ("CREATED_MACHINE", "str", 128, True), ("CREATED_ON", "ts", None, True),
    ],
    "TEXT": [
        ("OWNER_KIND", "str", 10, False), ("OWNER_ID", "id", None, False), ("PART_NO", "int", None, False),
        ("TEXT_PART", "str", TEXT_PART, False),
    ],
    "CONNECTION": [
        ("NAME", "str", 128, False), ("DB_TYPE", "str", 20, False), ("HOST", "str", 255, True),
        ("PORT", "int", None, True), ("DATABASE_NAME", "str", 255, True), ("USER_NAME", "str", 128, True),
        ("OPTIONS", "str", 2000, True), ("PRODUCTION", "int", None, True), ("UPDATED_BY", "str", 128, True),
        ("UPDATED_MACHINE", "str", 128, True), ("UPDATED_ON", "ts", None, True),
    ],
}
PRIMARY = {"RUN": ["RUN_SEQ"], "RUN_TABLE": ["RUN_SEQ", "TABLE_NAME"], "JOB": ["JOB_ID"],
           "TEXT": ["OWNER_KIND", "OWNER_ID", "PART_NO"], "CONNECTION": ["NAME"]}
UNIQUE = {"JOB": [["JOB_NAME", "VERSION"]]}
INDEXES = {"RUN_KEY": [["RUN_SEQ", "TABLE_NAME"]], "RUN": [["JOB_NAME"]]}


def fit(text: str | None, size: int) -> str | None:
    """Cut text so its UTF-8 form fits size bytes (Oracle / Db2 VARCHAR lengths are bytes by default)."""
    if text is None:
        return None
    text = text[:size]
    while len(text.encode("utf-8")) > size:
        text = text[:-1]
    return text


def machine() -> str:
    return socket.gethostname() or platform.node() or "?"


def os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # no login name available (service accounts, containers)
        return "?"


def target_id(profile: ConnectionProfile) -> str:
    """Identifies the target database independent of the profile name used on a machine."""
    return f"{profile.db_type}://{(profile.host or '').lower()}:{profile.port or ''}/{(profile.database or '').upper()}"


REPOSITORY_PROFILE = "REPOSITORY"  # profile name; TDG_PASSWORD_REPOSITORY can also supply the password


@dataclass
class RepoSettings:
    """One named repository: its own connection (another database, or the one being loaded, any schema),
    schema and table prefix. All repositories live in config/repositories.json with one of them active
    (`enabled` = this is the active repository). Passwords are encrypted with config/repository.key; copy both
    files to use the repositories on another machine straight away."""
    enabled: bool = False
    db_type: str = "oracle"
    host: str = ""
    port: int | None = None
    database: str = ""  # Oracle service name, Db2 database, SQL Server database
    user: str = ""
    options: dict = field(default_factory=dict)
    password_enc: str = ""
    schema: str = ""
    prefix: str = "TDG_"
    name: str = ""

    @staticmethod
    def path(base_dir: Path) -> Path:
        return RepoStore.path(base_dir)

    @staticmethod
    def key_path(base_dir: Path) -> Path:
        return Path(base_dir) / "config" / "repository.key"

    @classmethod
    def from_dict(cls, data: dict, name: str = "") -> "RepoSettings":
        values = {k: data[k] for k in cls.__dataclass_fields__ if k in data}  # ignores unknown/old keys
        values["name"] = name or values.get("name", "")
        try:
            values["port"] = int(values["port"]) if values.get("port") not in (None, "") else None
            return cls(**values)
        except (TypeError, ValueError):
            return cls(name=values["name"])

    @classmethod
    def load(cls, base_dir: Path, name: str | None = None) -> "RepoSettings":
        """The named repository, or the active one. Not enabled when there is none."""
        store = RepoStore(base_dir)
        wanted = name or store.active
        if wanted and wanted in store.items:
            settings = store.get(wanted)
            settings.enabled = settings.enabled or bool(name)  # an explicitly named repository is used
            return settings
        return cls()

    def save(self, base_dir: Path) -> None:
        """Store under self.name (DEFAULT if empty); enabled makes it the active repository."""
        store = RepoStore(base_dir)
        self.name = self.name or "DEFAULT"
        store.put(self)
        store.save()

    @property
    def configured(self) -> bool:
        return self.db_type in DB_TYPES and bool(self.database or self.options.get("dsn")) and bool(
            self.host or self.options.get("dsn"))

    def set_password(self, password: str, base_dir: Path) -> None:
        from .secret_box import encrypt
        self.password_enc = encrypt(password, self.key_path(base_dir)) if password else ""

    def profile(self, base_dir: Path, with_password: bool = True) -> ConnectionProfile:
        """The repository connection; the password is decrypted when one is saved."""
        if not self.configured:
            raise ConfigError("The repository connection is not set up: Tools > Repository")
        password = ""
        if with_password and self.password_enc:
            from .secret_box import decrypt
            password = decrypt(self.password_enc, self.key_path(base_dir))
        return ConnectionProfile(name=REPOSITORY_PROFILE, db_type=self.db_type, host=self.host, port=self.port,
                                 database=self.database, user=self.user, password=password,
                                 options=dict(self.options))


class RepoStore:
    """config/repositories.json: {"active": NAME or "", "repositories": {NAME: settings}}."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.active = ""
        self.items: dict[str, dict] = {}
        path = self.path(base_dir)
        try:
            if path.exists():
                with open(path, encoding="utf-8-sig") as f:
                    data = json.load(f)
                self.active = data.get("active") or ""
                self.items = dict(data.get("repositories") or {})
            else:
                self._import_single_file()
        except (OSError, ValueError, AttributeError):
            self.active, self.items = "", {}

    def _import_single_file(self) -> None:
        """Revision 2.4 kept one repository in config/repository.json: import it as DEFAULT."""
        legacy = self.base_dir / "config" / "repository.json"
        if not legacy.exists():
            return
        with open(legacy, encoding="utf-8-sig") as f:
            data = json.load(f)
        if data.get("host") or (data.get("options") or {}).get("dsn"):
            self.items["DEFAULT"] = data
            if data.get("enabled"):
                self.active = "DEFAULT"

    @staticmethod
    def path(base_dir: Path) -> Path:
        return Path(base_dir) / "config" / "repositories.json"

    def names(self) -> list[str]:
        return sorted(self.items)

    def get(self, name: str) -> RepoSettings:
        settings = RepoSettings.from_dict(self.items[name], name)
        settings.enabled = name == self.active
        return settings

    def put(self, settings: RepoSettings) -> None:
        if not settings.name:
            raise ConfigError("A repository needs a name")
        data = asdict(settings)
        data.pop("name")
        data.pop("enabled")
        self.items[settings.name] = data
        if settings.enabled:
            self.active = settings.name
        elif self.active == settings.name:
            self.active = ""

    def rename(self, old: str, new: str) -> None:
        new = new.strip()
        if not new or new in self.items:
            raise ConfigError(f"Repository name {new!r} is empty or already used")
        self.items[new] = self.items.pop(old)
        if self.active == old:
            self.active = new

    def remove(self, name: str) -> None:
        self.items.pop(name, None)
        if self.active == name:
            self.active = ""

    def set_active(self, name: str) -> None:
        if name and name not in self.items:
            raise ConfigError(f"No repository {name!r}")
        self.active = name

    def save(self) -> None:
        path = self.path(self.base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"active": self.active, "repositories": self.items}, f, indent=2)
            f.write("\n")


# --- DDL ---------------------------------------------------------------------------------------------

def _quote(db_type: str, name: str) -> str:
    return f"[{name}]" if db_type == "sqlserver" else f'"{name}"'


def _qualified(db_type: str, schema: str, name: str) -> str:
    return f"{_quote(db_type, schema)}.{_quote(db_type, name)}" if schema else _quote(db_type, name)


def ddl_statements(db_type: str, schema: str, prefix: str = "TDG_") -> list[tuple[str, str, str]]:
    """[(kind, object name, SQL)] in creation order; kind is 'sequence', 'table' or 'index'."""
    if db_type not in _TYPES:
        raise ConfigError(f"Repository tables can be created on {', '.join(DB_TYPES)}")
    types, q = _TYPES[db_type], (lambda n: _quote(db_type, n))
    out = []
    seq = f"{prefix}SEQ"
    seq_sql = {"oracle": f"CREATE SEQUENCE {_qualified(db_type, schema, seq)} START WITH 1 INCREMENT BY 1",
               "db2": f"CREATE SEQUENCE {_qualified(db_type, schema, seq)} AS BIGINT START WITH 1 INCREMENT BY 1 "
                      f"NO CYCLE",
               "sqlserver": f"CREATE SEQUENCE {_qualified(db_type, schema, seq)} AS BIGINT START WITH 1 "
                            f"INCREMENT BY 1"}[db_type]
    out.append(("sequence", seq, seq_sql))
    for table, columns in COLUMNS.items():
        name = prefix + table
        parts = []
        for col, kind, size, nullable in columns:
            sql_type = types[kind].format(n=size) if kind == "str" else types[kind]
            parts.append(f"{q(col)} {sql_type}{'' if nullable else ' NOT NULL'}")
        if table in PRIMARY:
            parts.append(f"CONSTRAINT {q(name + '_PK')} PRIMARY KEY ({', '.join(q(c) for c in PRIMARY[table])})")
        for i, cols in enumerate(UNIQUE.get(table, []), start=1):
            parts.append(f"CONSTRAINT {q(f'{name}_UK{i}')} UNIQUE ({', '.join(q(c) for c in cols)})")
        out.append(("table", name, f"CREATE TABLE {_qualified(db_type, schema, name)} ({', '.join(parts)})"))
        for i, cols in enumerate(INDEXES.get(table, []), start=1):
            index = f"{name}_IX{i}"
            index_name = q(index) if db_type == "sqlserver" else _qualified(db_type, schema, index)
            out.append(("index", index, f"CREATE INDEX {index_name} ON {_qualified(db_type, schema, name)} "
                                        f"({', '.join(q(c) for c in cols)})"))
    return out


def ddl_script(db_type: str, schema: str, prefix: str = "TDG_") -> str:
    lines = [f"-- Repository tables for the synthetic test data tool ({db_type}), schema {schema or '<default>'}"]
    lines += [sql + ";" for _, _, sql in ddl_statements(db_type, schema, prefix)]
    return "\n\n".join(lines) + "\n"


def repository_owner(db_type: str, schema: str = "", login: str = "") -> str:
    """Schema that holds the repository tables in the scripts: the Schema field, else the login's own schema
    (Oracle / Db2: the user name; SQL Server: the default schema the setup script gives the login, TDG)."""
    if db_type == "sqlserver":
        return schema or "TDG"
    return (schema or login or "TDG_REPO").upper()


def setup_script(db_type: str, schema: str = "", login: str = "", prefix: str = "TDG_", database: str = "") -> str:
    """Commands for a DBA: the owner (schema) of the repository tables, what it needs to create them, and, when
    the tool logs in as another user, the grants that user needs to use them. Passwords are placeholders."""
    if db_type not in DB_TYPES:
        raise ConfigError(f"Repository tables can be created on {', '.join(DB_TYPES)}")
    owner = repository_owner(db_type, schema, login)
    app = (login or "TDG_APP") if db_type == "sqlserver" else (login or "TDG_APP").upper()
    separate = bool(login and schema) and schema.upper() != login.upper()  # tool logs in as another user
    q = lambda n: _qualified(db_type, owner, n)  # noqa: E731
    tables = [prefix + t for t in COLUMNS]
    seq = prefix + "SEQ"
    head = ["-- Synthetic test data tool: repository setup for " + {"oracle": "Oracle", "db2": "IBM Db2",
                                                                   "sqlserver": "SQL Server"}[db_type],
            "-- Run as a DBA. Replace every <...> placeholder (passwords are never filled in by the tool).",
            f"-- Owner of the repository tables (Schema field): {owner}.  Tool login (User field): "
            f"{app if separate else owner}" + ("" if separate else " (the owner itself)")]
    if db_type == "oracle":
        out = head + [
            "-- Connect to the PDB / service the repository uses" + (f" ({database})" if database else "")
            + ", e.g. as SYSTEM.", "",
            "-- 1. The owner of the repository tables",
            f'CREATE USER {owner} IDENTIFIED BY "<password>"',
            "  DEFAULT TABLESPACE USERS QUOTA UNLIMITED ON USERS;  -- or another tablespace with a quota",
            f"GRANT CREATE SESSION, CREATE TABLE, CREATE SEQUENCE TO {owner};", "",
            f"-- 2. Create the tables: log in as {owner} and use 'Create repository tables' (or run the CREATE "
            f"statements as {owner}).", ""]
        if separate:
            out += [f"-- 3. The login the tool uses ({app}) works on {owner}'s tables",
                    f'CREATE USER {app} IDENTIFIED BY "<password>";  -- skip if it exists',
                    f"GRANT CREATE SESSION TO {app};",
                    "-- run these after the tables exist:"]
            out += [f"GRANT SELECT, INSERT, UPDATE, DELETE ON {q(t)} TO {app};" for t in tables]
            out += [f"GRANT SELECT ON {q(seq)} TO {app};"]
    elif db_type == "sqlserver":
        db = database or "<repository database>"
        holder = "tdg_repo" if separate or not login else login  # the login that owns the schema
        head[-1] = (f"-- Repository schema: {owner}, owned by login {holder}.  Tool login (User field): "
                    f"{app if separate else holder}")
        out = head + [
            "-- Connect to the instance as sysadmin (SSMS, sqlcmd or Azure Data Studio). Run batch by batch.", "",
            "-- 1. The repository database (skip if it exists)",
            f"CREATE DATABASE [{db}];", "GO", "",
            "-- 2. The login and user that own the repository schema",
            f"CREATE LOGIN [{holder}] WITH PASSWORD = '<password>', CHECK_POLICY = ON;", "GO",
            f"USE [{db}];", "GO",
            f"CREATE USER [{holder}] FOR LOGIN [{holder}] WITH DEFAULT_SCHEMA = [{owner}];", "GO",
            f"CREATE SCHEMA [{owner}] AUTHORIZATION [{holder}];", "GO",
            f"GRANT CREATE TABLE, CREATE SEQUENCE TO [{holder}];", "GO", "",
            f"-- 3. Create the tables: log in as {holder} and use 'Create repository tables' (or run the CREATE "
            f"statements).", ""]
        if separate:
            out += [f"-- 4. The login the tool uses ({app}) works on schema {owner}",
                    f"CREATE LOGIN [{app}] WITH PASSWORD = '<password>', CHECK_POLICY = ON;  -- skip if it exists",
                    "GO", f"USE [{db}];", "GO",
                    f"CREATE USER [{app}] FOR LOGIN [{app}] WITH DEFAULT_SCHEMA = [{owner}];", "GO",
                    f"-- SELECT/INSERT/UPDATE/DELETE on the tables; UPDATE also covers NEXT VALUE FOR {seq}",
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::[{owner}] TO [{app}];", "GO"]
    else:  # db2
        db = database or "<repository database>"
        out = head + [
            "-- Db2 users are operating-system (or LDAP) users: create them there first, e.g.",
            f"--   Linux (root):   useradd {owner.lower()} && passwd {owner.lower()}",
            f"--   Windows (admin): net user {owner.lower()} <password> /add",
            "-- Then run as the instance owner (e.g. db2inst1) in the Db2 command line: db2 -tvf setup.sql", "",
            "-- 1. The repository database (skip if it exists; this takes a minute)",
            f"-- CREATE DATABASE {db};",
            f"CONNECT TO {db};", "",
            "-- 2. The owner of the repository tables",
            f"GRANT CONNECT, CREATETAB ON DATABASE TO USER {owner};",
            f"CREATE SCHEMA {_quote(db_type, owner)} AUTHORIZATION {owner};",
            f"GRANT USE OF TABLESPACE USERSPACE1 TO USER {owner};  -- or the tablespace the tables should use", "",
            f"-- 3. Create the tables: log in as {owner} and use 'Create repository tables' (or run the CREATE "
            f"statements as {owner}).", ""]
        if separate:
            out += [f"-- 4. The login the tool uses ({app}) works on {owner}'s tables (create the OS user first)",
                    f"GRANT CONNECT ON DATABASE TO USER {app};",
                    "-- run these after the tables exist:"]
            out += [f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {q(t)} TO USER {app};" for t in tables]
            out += [f"GRANT USAGE ON SEQUENCE {q(seq)} TO USER {app};"]
        out += ["", "CONNECT RESET;"]
    return "\n".join(out) + "\n"


# --- repository ---------------------------------------------------------------------------------------

class Repository:
    def __init__(self, adapter: DatabaseAdapter, schema: str = "", prefix: str = "TDG_") -> None:
        self.a = adapter
        self.db_type = adapter.profile.db_type
        if schema and self.db_type in ("oracle", "db2"):
            schema = schema.upper()  # unquoted names are upper case there; 'tdg_repo' typed means TDG_REPO
        self.schema = schema or adapter.current_schema()
        self.prefix = prefix

    # --- helpers ----------------------------------------------------------------------------------

    def t(self, table: str) -> str:
        return self.a.qualified(self.schema, self.prefix + table)

    def _q(self, sql: str, params=()) -> list[tuple]:
        return self.a.query(self.a.positional(sql), tuple(params))

    def _x(self, sql: str, params=()) -> int:
        return self.a.execute(self.a.positional(sql), tuple(params))

    def _insert(self, table: str, row: dict) -> None:
        sizes = {c: size for c, kind, size, _ in COLUMNS[table] if kind == "str"}
        row = {k: fit(v, sizes[k]) if isinstance(v, str) and k in sizes else v for k, v in row.items()}
        cols = ", ".join(self.a.quote(c) for c in row)
        marks = ", ".join("?" for _ in row)
        self._x(f"INSERT INTO {self.t(table)} ({cols}) VALUES ({marks})", list(row.values()))

    @staticmethod
    def _text(value: Any) -> str:
        if value is None:
            return ""
        return value.read() if hasattr(value, "read") else str(value)

    # --- setup --------------------------------------------------------------------------------------

    def missing_objects(self) -> list[str]:
        missing = []
        for kind, name, _ in ddl_statements(self.db_type, self.schema, self.prefix):
            if kind == "table" and not self.a.table_exists(self.schema, name):
                missing.append(name)
            elif kind == "sequence" and not self._sequence_exists(name):
                missing.append(name)
        return missing

    def _sequence_exists(self, name: str) -> bool:
        sql = {"oracle": "SELECT 1 FROM all_sequences WHERE sequence_owner = ? AND sequence_name = ?",
               "db2": "SELECT 1 FROM SYSCAT.SEQUENCES WHERE SEQSCHEMA = ? AND SEQNAME = ?",
               "sqlserver": "SELECT 1 FROM sys.sequences s JOIN sys.schemas c ON c.schema_id = s.schema_id "
                            "WHERE c.name = ? AND s.name = ?"}[self.db_type]
        return bool(self._q(sql, (self.schema, name)))

    def create(self) -> list[str]:
        """Create every missing object (with its indexes). Returns the objects created."""
        missing = set(self.missing_objects())
        created = []
        table = None
        for kind, name, sql in ddl_statements(self.db_type, self.schema, self.prefix):
            if kind in ("sequence", "table"):
                table = name if name in missing else None
                if table is None:
                    continue
            elif table is None:  # index of a table that already existed
                continue
            self.a.execute(sql)
            created.append(name)
        self.a.commit()
        return created

    def next_id(self) -> int:
        seq = self.a.qualified(self.schema, self.prefix + "SEQ")
        sql = {"oracle": f"SELECT {seq}.NEXTVAL FROM DUAL",
               "db2": f"SELECT NEXT VALUE FOR {seq} FROM SYSIBM.SYSDUMMY1",
               "sqlserver": f"SELECT NEXT VALUE FOR {seq}"}[self.db_type]
        return int(self.a.query(sql)[0][0])

    # --- long text -------------------------------------------------------------------------------------

    def save_text(self, kind: str, owner_id: int, text: str) -> None:
        self._x(f"DELETE FROM {self.t('TEXT')} WHERE OWNER_KIND = ? AND OWNER_ID = ?", (kind, owner_id))
        for part, start in enumerate(range(0, max(len(text), 1), TEXT_PART), start=1):
            self._insert("TEXT", {"OWNER_KIND": kind, "OWNER_ID": owner_id, "PART_NO": part,
                                  "TEXT_PART": text[start:start + TEXT_PART] or " "})

    def load_text(self, kind: str, owner_id: int) -> str:
        rows = self._q(f"SELECT TEXT_PART FROM {self.t('TEXT')} WHERE OWNER_KIND = ? AND OWNER_ID = ? "
                       f"ORDER BY PART_NO", (kind, owner_id))
        return "".join(self._text(r[0]) for r in rows).strip()

    # --- runs ---------------------------------------------------------------------------------------------

    def start_run(self, run_id: str, job_name: str, job_version: int | None, job_file: str,
                  target: ConnectionProfile, seed: int | None, job: dict, log_file: str) -> int:
        seq = self.next_id()
        self._insert("RUN", {
            "RUN_SEQ": seq, "RUN_ID": run_id, "JOB_NAME": (job_name or "")[:200], "JOB_VERSION": job_version,
            "JOB_FILE": (job_file or "")[:500], "MACHINE": machine()[:128], "OS_USER": os_user()[:128],
            "DB_USER": (target.user or "")[:128], "TOOL_VERSION": __version__, "TARGET_PROFILE": target.name[:128],
            "TARGET_ID": target_id(target)[:400], "SEED": seed, "STARTED": datetime.now(), "STATUS": "running",
            "LOG_FILE": (log_file or "")[:500]})
        self.save_text("RUN", seq, json.dumps(job))
        self.a.commit()
        return seq

    def finish_run(self, seq: int, status: str, tables: list[dict], error: str = "") -> None:
        inserted = sum(int(t.get("inserted") or 0) for t in tables)
        rejected = sum(int(t.get("rejected") or 0) for t in tables)
        cleared = sum(int(t.get("cleared") or 0) for t in tables)
        self._x(f"UPDATE {self.t('RUN')} SET FINISHED = ?, STATUS = ?, ROWS_INSERTED = ?, ROWS_REJECTED = ?, "
                f"ROWS_CLEARED = ?, ERROR_MESSAGE = ? WHERE RUN_SEQ = ?",
                (datetime.now(), status, inserted, rejected, cleared, fit(error, 2000) or None, seq))
        for t in tables:
            self._insert("RUN_TABLE", {
                "RUN_SEQ": seq, "TABLE_NAME": str(t.get("table"))[:257], "ROWS_INSERTED": int(t.get("inserted") or 0),
                "ROWS_REJECTED": int(t.get("rejected") or 0), "ROWS_CLEARED": t.get("cleared"),
                "CLEAR_METHOD": (t.get("clear_method") or None), "SECONDS": round(float(t.get("seconds") or 0), 1),
                "REJECT_FILE": (t.get("reject_file") or None)})
        self.a.commit()

    def record_keys(self, seq: int, table: str, key_columns: list[str], keys: list[tuple]) -> None:
        if not keys:
            return
        cols = json.dumps(key_columns)
        sql = self.a.positional(f"INSERT INTO {self.t('RUN_KEY')} (RUN_SEQ, TABLE_NAME, KEY_COLUMNS, KEY_VALUE) "
                                f"VALUES (?, ?, ?, ?)")
        params = [(seq, table.upper(), cols, json.dumps([v if isinstance(v, (int, float, str)) or v is None
                                                          else str(v) for v in key])) for key in keys]
        cur = self.a.conn.cursor()
        try:
            for start in range(0, len(params), 1000):
                cur.executemany(sql, params[start:start + 1000])
        finally:
            cur.close()
        self.a.commit()

    def keys(self, target: str, table: str, run_seq: int | None = None) -> tuple[list[str], list[tuple]]:
        sql = (f"SELECT k.KEY_COLUMNS, k.KEY_VALUE FROM {self.t('RUN_KEY')} k JOIN {self.t('RUN')} r "
               f"ON r.RUN_SEQ = k.RUN_SEQ WHERE r.TARGET_ID = ? AND k.TABLE_NAME = ?")
        params: list = [target, table.upper()]
        if run_seq is not None:
            sql += " AND k.RUN_SEQ = ?"
            params.append(run_seq)
        rows = self._q(sql, params)
        if not rows:
            return [], []
        return json.loads(self._text(rows[0][0])), [tuple(json.loads(self._text(v))) for _, v in rows]

    def forget(self, target: str, table: str, run_seq: int | None = None) -> None:
        sql = (f"DELETE FROM {self.t('RUN_KEY')} WHERE TABLE_NAME = ? AND RUN_SEQ IN "
               f"(SELECT RUN_SEQ FROM {self.t('RUN')} WHERE TARGET_ID = ?)")
        params: list = [table.upper(), target]
        if run_seq is not None:
            sql += " AND RUN_SEQ = ?"
            params.append(run_seq)
        self._x(sql, params)
        self.a.commit()

    def tables_for_run(self, run_seq: int) -> list[str]:
        return [r[0] for r in self._q(f"SELECT DISTINCT TABLE_NAME FROM {self.t('RUN_KEY')} WHERE RUN_SEQ = ?",
                                      (run_seq,))]

    RUN_FIELDS = ("RUN_SEQ", "RUN_ID", "JOB_NAME", "JOB_VERSION", "MACHINE", "OS_USER", "DB_USER", "TARGET_PROFILE",
                  "TARGET_ID", "SEED", "STARTED", "FINISHED", "STATUS", "ROWS_INSERTED", "ROWS_REJECTED",
                  "ROWS_CLEARED", "ERROR_MESSAGE", "LOG_FILE", "JOB_FILE")

    def runs(self, job_name: str | None = None, limit: int = 300) -> list[dict]:
        sql = f"SELECT {', '.join(self.RUN_FIELDS)} FROM {self.t('RUN')}"
        params: list = []
        if job_name:
            sql += " WHERE JOB_NAME = ?"
            params.append(job_name)
        sql += " ORDER BY RUN_SEQ DESC"
        return [dict(zip(self.RUN_FIELDS, r)) for r in self._q(self.a.limit_sql(sql, limit), params)]

    def run_tables(self, run_seq: int) -> list[dict]:
        fields = ("TABLE_NAME", "ROWS_INSERTED", "ROWS_REJECTED", "ROWS_CLEARED", "CLEAR_METHOD", "SECONDS",
                  "REJECT_FILE")
        return [dict(zip(fields, r)) for r in self._q(
            f"SELECT {', '.join(fields)} FROM {self.t('RUN_TABLE')} WHERE RUN_SEQ = ? ORDER BY TABLE_NAME",
            (run_seq,))]

    def run_job(self, run_seq: int) -> dict:
        text = self.load_text("RUN", run_seq)
        if not text:
            raise ConfigError(f"Run {run_seq} has no saved job")
        return json.loads(text)

    def last_runs_by_job(self, limit: int = 1000) -> dict[str, dict]:
        latest: dict[str, dict] = {}
        for run in self.runs(limit=limit):
            name = run.get("JOB_NAME") or ""
            if name and name not in latest:
                latest[name] = run
        return latest

    # --- jobs ------------------------------------------------------------------------------------------------

    JOB_FIELDS = ("JOB_ID", "JOB_NAME", "VERSION", "DESCRIPTION", "TABLES", "SEED", "ROWS_ESTIMATE", "CREATED_BY",
                  "CREATED_MACHINE", "CREATED_ON")

    def list_jobs(self) -> list[dict]:
        """Latest version of every job."""
        rows = self._q(f"SELECT {', '.join(self.JOB_FIELDS)} FROM {self.t('JOB')} ORDER BY JOB_NAME, VERSION DESC")
        latest: dict[str, dict] = {}
        for r in rows:
            job = dict(zip(self.JOB_FIELDS, r))
            latest.setdefault(job["JOB_NAME"], job)
        return list(latest.values())

    def job_versions(self, name: str) -> list[dict]:
        return [dict(zip(self.JOB_FIELDS, r)) for r in self._q(
            f"SELECT {', '.join(self.JOB_FIELDS)} FROM {self.t('JOB')} WHERE JOB_NAME = ? ORDER BY VERSION DESC",
            (name,))]

    def latest_version(self, name: str) -> int | None:
        rows = self._q(f"SELECT MAX(VERSION) FROM {self.t('JOB')} WHERE JOB_NAME = ?", (name,))
        return int(rows[0][0]) if rows and rows[0][0] is not None else None

    def save_job(self, name: str, template: dict, description: str = "", expected_version: int | None = None,
                 rows_estimate: int | None = None) -> int:
        """Store a new version. expected_version: the version this edit started from (None = new job)."""
        name = name.strip()
        if not name:
            raise ConfigError("A repository job needs a name")
        latest = self.latest_version(name)
        if latest is not None and latest != expected_version:
            who = self.job_versions(name)[0]
            raise ConfigError(f"Job {name!r} already has version {latest} (saved by {who['CREATED_BY']} on "
                              f"{who['CREATED_MACHINE']}). Open the latest version first, or save under a new name.")
        version = (latest or 0) + 1
        job_id = self.next_id()
        tables = ", ".join(t.get("name", "?") for t in template.get("tables", []))
        self._insert("JOB", {
            "JOB_ID": job_id, "JOB_NAME": name[:200], "VERSION": version, "DESCRIPTION": (description or None),
            "TABLES": tables[:1000] or None, "SEED": template.get("seed"), "ROWS_ESTIMATE": rows_estimate,
            "CREATED_BY": os_user()[:128], "CREATED_MACHINE": machine()[:128], "CREATED_ON": datetime.now()})
        self.save_text("JOB", job_id, json.dumps(template))
        self.a.commit()
        return version

    def load_job(self, name: str, version: int | None = None) -> tuple[dict, int]:
        versions = self.job_versions(name)
        if version is not None:
            versions = [v for v in versions if v["VERSION"] == version]
        if not versions:
            raise ConfigError(f"No job {name!r}" + (f" version {version}" if version is not None else ""))
        job = versions[0]
        return json.loads(self.load_text("JOB", job["JOB_ID"])), int(job["VERSION"])

    # --- shared connection profiles ------------------------------------------------------------------------------

    def publish_connection(self, profile: ConnectionProfile) -> None:
        self._x(f"DELETE FROM {self.t('CONNECTION')} WHERE NAME = ?", (profile.name,))
        self._insert("CONNECTION", {
            "NAME": profile.name[:128], "DB_TYPE": profile.db_type, "HOST": profile.host or None, "PORT": profile.port,
            "DATABASE_NAME": profile.database or None, "USER_NAME": profile.user or None,
            "OPTIONS": json.dumps(profile.options)[:2000], "PRODUCTION": 1 if profile.production else 0,
            "UPDATED_BY": os_user()[:128], "UPDATED_MACHINE": machine()[:128], "UPDATED_ON": datetime.now()})
        self.a.commit()

    def list_connections(self) -> dict[str, ConnectionProfile]:
        out = {}
        for name, db_type, host, port, database, user, options, production in self._q(
                f"SELECT NAME, DB_TYPE, HOST, PORT, DATABASE_NAME, USER_NAME, OPTIONS, PRODUCTION "
                f"FROM {self.t('CONNECTION')} ORDER BY NAME"):
            try:
                opts = json.loads(self._text(options) or "{}")
            except ValueError:
                opts = {}
            out[name] = ConnectionProfile(name=name, db_type=db_type, host=host or "",
                                          port=int(port) if port is not None else None, database=database or "",
                                          user=user or "", production=bool(production), options=opts)
        return out


def open_repository(settings: RepoSettings, base_dir: Path, password_for=None) -> Repository:
    """Connect to the repository with its own connection (any database and schema, also the one being loaded).
    password_for(profile) supplies a password that is not saved."""
    from .adapters import create_adapter
    profile = settings.profile(base_dir)
    if not profile.password and not profile.options.get("trusted_connection"):
        if password_for is None:
            raise ConfigError("No repository password saved; enter it in Tools > Repository")
        profile.password = password_for(profile)
    adapter = create_adapter(profile)
    adapter.connect()
    return Repository(adapter, settings.schema, settings.prefix)
