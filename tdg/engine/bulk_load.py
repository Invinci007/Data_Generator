"""Bulk load files: data file, control or format file and a script that runs the database's own loader.
SQL*Loader for Oracle, bcp for SQL Server, LOAD for Db2. The scripts never contain a password: the loader asks."""
from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .errors import ConfigError
from .file_writer import _cell
from .model import Column, TableSpec
from .sql_script import quote_name

BULK_DATABASES = ("oracle", "sqlserver", "db2")
SQLSERVER_FIELD_END = "|~|"  # bcp has no text qualifier, so the separator must be something data does not hold
SQLSERVER_ROW_END = "\r\n"
BCP_FORMAT_VERSION = "11.0"  # bcp reads format files of its own or an older version


@dataclass
class _Table:
    schema: str
    name: str
    base: str
    columns: list[Column]
    spec: TableSpec
    handle: object
    writer: object = None
    rows: int = 0


@dataclass
class BulkResult:
    data_files: dict[str, Path] = field(default_factory=dict)  # "schema.table" -> data file
    paths: list[Path] = field(default_factory=list)  # control files and scripts
    script: Path | None = None
    changed_values: int = 0  # line breaks or separators replaced, because the loaders read one row per line


class BulkWriter:
    def __init__(self, out_dir: Path, db_type: str, profile, commit_rows: int = 20_000, max_errors: int = 1000) -> None:
        if db_type not in BULK_DATABASES:
            raise ConfigError(f"Bulk files are for {', '.join(BULK_DATABASES)}, not {db_type or 'this connection'}")
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.db_type = db_type
        self.profile = profile
        self.commit_rows = max(1, int(commit_rows))
        self.max_errors = max(0, int(max_errors))
        self.tables: dict[str, _Table] = {}  # in load order: parents first
        self.changed_values = 0

    # --- data files ------------------------------------------------------------------------------------

    def _open(self, schema: str, name: str, spec: TableSpec, columns: list[Column]) -> _Table:
        base = re.sub(r"[^\w-]", "_", f"{schema}_{name}" if schema else name).lower()
        handle = open(self.out_dir / f"{base}.dat", "w", newline="", encoding="utf-8")
        table = _Table(schema, name, base, list(columns), spec, handle)
        if self.db_type != "sqlserver":
            table.writer = csv.writer(handle, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL,
                                      lineterminator="\n")
        return table

    def _text(self, value, for_db2: bool) -> str:
        if value is None:
            return ""
        if for_db2 and isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S.%f")  # the LOAD timestamp format needs the fraction
        text = _cell(value)
        if isinstance(value, str):
            if "\n" in text or "\r" in text:
                text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
                self.changed_values += 1
            if self.db_type == "sqlserver" and SQLSERVER_FIELD_END in text:
                text = text.replace(SQLSERVER_FIELD_END, " ")
                self.changed_values += 1
        return text

    def write(self, schema: str, name: str, spec: TableSpec, columns: list[Column], rows: list[dict]) -> None:
        key = f"{schema}.{name}"
        table = self.tables.get(key)
        if table is None:
            table = self.tables[key] = self._open(schema, name, spec, columns)
        names = [c.name for c in table.columns]
        for_db2 = self.db_type == "db2"
        if table.writer is not None:
            for row in rows:
                table.writer.writerow([self._text(row[n], for_db2) for n in names])
        else:
            for row in rows:
                table.handle.write(SQLSERVER_FIELD_END.join(self._text(row[n], False) for n in names) + SQLSERVER_ROW_END)
        table.rows += len(rows)

    # --- control files -----------------------------------------------------------------------------------

    def _oracle_field(self, c: Column) -> str:
        name = quote_name(c.name, "oracle")
        if c.type in ("STRING", "UUID", "BINARY"):
            return f"{name} CHAR({max(1, (c.length or 1000) * 4)})"  # bytes: the longest a UTF-8 value can be
        if c.native_type == "DATE" or c.type == "DATE":
            return f'{name} DATE "YYYY-MM-DD HH24:MI:SS"'
        if c.type == "TIMESTAMP":
            return f'{name} TIMESTAMP "YYYY-MM-DD HH24:MI:SS.FF"'
        if c.type == "TIMESTAMP_TZ":
            return f'{name} TIMESTAMP WITH TIME ZONE "YYYY-MM-DD HH24:MI:SS.FF TZH:TZM"'
        return name

    def _oracle_control(self, t: _Table) -> Path:
        target = f"{quote_name(t.schema, 'oracle')}.{quote_name(t.name, 'oracle')}" if t.schema else \
            quote_name(t.name, "oracle")
        fields = ",\n".join("  " + self._oracle_field(c) for c in t.columns)
        path = self.out_dir / f"{t.base}.ctl"
        path.write_text(f"LOAD DATA\nCHARACTERSET UTF8\nINFILE '{t.base}.dat'\nBADFILE '{t.base}.bad'\n"
                        f"DISCARDFILE '{t.base}.dsc'\nAPPEND\nINTO TABLE {target}\n"
                        f"FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '\"'\nTRAILING NULLCOLS\n(\n{fields}\n)\n",
                        encoding="utf-8")
        return path

    def _bcp_format(self, t: _Table) -> Path:
        ordinals = {c.key: i for i, c in enumerate(t.spec.columns, start=1)}  # bcp maps fields to column positions
        count = len(t.columns)
        lines = [BCP_FORMAT_VERSION, str(count)]
        for i, c in enumerate(t.columns, start=1):
            end = "\\r\\n" if i == count else SQLSERVER_FIELD_END
            lines.append(f'{i}\tSQLCHAR\t0\t0\t"{end}"\t{ordinals[c.key]}\t"{c.name}"\t""')
        path = self.out_dir / f"{t.base}.fmt"
        path.write_text("\n".join(lines) + "\n", encoding="ascii", errors="replace")
        return path

    # --- scripts --------------------------------------------------------------------------------------------

    def _oracle_command(self, t: _Table, direct: str) -> str:
        p = self.profile
        connect = p.options.get("dsn") or f"//{p.host}:{p.port or 1521}/{p.database}"
        return (f"sqlldr userid={p.user}@{connect} control={t.base}.ctl log={t.base}.log direct={direct} "
                f"rows={self.commit_rows} errors={self.max_errors}")

    def _bcp_command(self, t: _Table) -> str:
        p = self.profile
        target = f"[{t.schema}].[{t.name}]" if t.schema else f"[{t.name}]"
        login = "-T" if p.options.get("trusted_connection") else f"-U {p.user}"
        identity = " -E" if any(c.identity != "none" for c in t.columns) else ""
        return (f'bcp "{target}" in {t.base}.dat -f {t.base}.fmt -S {p.host},{p.port or 1433} -d {p.database} {login} '
                f"-C 65001 -k{identity} -b {self.commit_rows} -m {self.max_errors} -e {t.base}.err")

    def _db2_script(self) -> Path:
        p = self.profile
        lines = ["-- Run in a Db2 command window: db2 -tvf load_all.clp",
                 f"-- {p.database} must be catalogued on this machine. Db2 asks for the password.",
                 f"CONNECT TO {p.database} USER {p.user};"]
        for t in self.tables.values():
            target = f"{quote_name(t.schema, 'db2')}.{quote_name(t.name, 'db2')}" if t.schema else \
                quote_name(t.name, "db2")
            names = ", ".join(quote_name(c.name, "db2") for c in t.columns)
            lines.append(f'LOAD CLIENT FROM "{t.base}.dat" OF DEL MODIFIED BY coldel, chardel"" codepage=1208 '
                         f'dateformat="YYYY-MM-DD" timeformat="HH:MM:SS" '
                         f'timestampformat="YYYY-MM-DD HH:MM:SS.UUUUUU" MESSAGES "{t.base}.msg" '
                         f"INSERT INTO {target} ({names}) ALLOW NO ACCESS;")
            lines.append("-- LOAD can leave a table with foreign keys or checks in set integrity pending:")
            lines.append(f"SET INTEGRITY FOR {target} IMMEDIATE CHECKED;")
        lines.append("CONNECT RESET;")
        path = self.out_dir / "load_all.clp"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _scripts(self, result: BulkResult) -> Path:
        tables = list(self.tables.values())
        note = ("Loads the tables parents first. The loader asks for the password; none is stored here.")
        direct_note = ("Conventional path keeps triggers and constraints working. Set it to true for speed; direct "
                       "path skips triggers and disables foreign key and check constraints during the load, so "
                       "re-enable and check them afterwards.")
        bat = ["@echo off", f"rem {note}", 'cd /d "%~dp0"']
        sh = ["#!/bin/sh", f"# {note}", 'cd "$(dirname "$0")"']
        if self.db_type == "oracle":
            bat += [f"rem {direct_note}", "set SQLLDR_DIRECT=false"]
            sh += [f"# {direct_note}", "SQLLDR_DIRECT=false"]
            bat += [self._oracle_command(t, "%SQLLDR_DIRECT%") for t in tables]
            sh += [self._oracle_command(t, "$SQLLDR_DIRECT") for t in tables]
        elif self.db_type == "sqlserver":
            commands = [self._bcp_command(t) for t in tables]
            bat += commands
            sh += commands
        else:
            bat.append("db2cmd /c /w /i db2 -tvf load_all.clp")
            sh.append("db2 -tvf load_all.clp")
        bat.append("pause")
        bat_path, sh_path = self.out_dir / "load_all.bat", self.out_dir / "load_all.sh"
        bat_path.write_bytes(("\r\n".join(bat) + "\r\n").encode("utf-8"))
        sh_path.write_bytes(("\n".join(sh) + "\n").encode("utf-8"))
        try:
            os.chmod(sh_path, 0o755)
        except OSError:
            pass
        result.paths += [bat_path, sh_path]
        return bat_path if os.name == "nt" else sh_path

    def finish(self) -> BulkResult:
        """Close the data files and write the control files and scripts."""
        result = BulkResult()
        for key, t in self.tables.items():
            t.handle.close()
            result.data_files[key] = self.out_dir / f"{t.base}.dat"
            if self.db_type == "oracle":
                result.paths.append(self._oracle_control(t))
            elif self.db_type == "sqlserver":
                result.paths.append(self._bcp_format(t))
        if self.db_type == "db2":
            result.paths.append(self._db2_script())
        result.script = self._scripts(result)
        result.changed_values = self.changed_values
        return result

    def close(self) -> None:
        for t in self.tables.values():
            if not t.handle.closed:
                t.handle.close()
