"""Job model and JSON template load/save (template_version 1.1, migrating 1.0)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from .errors import ConfigError

CURRENT_VERSION = "1.1"
LOAD_MODES = ("insert", "clear_and_insert", "file")
LOAD_METHODS = ("insert", "background", "parallel_tables", "parallel", "bulk")  # how rows reach the database
MAX_PARALLEL_CONNECTIONS = 32
TARGET_IF_EXISTS = ("stop", "append", "clear")  # when a target table already exists
ON_ERROR = ("stop", "limit", "continue")  # when the database rejects rows: see Job.reject_limit
FILE_SPLITS = ("single", "size", "rows")  # File only mode: one file per table, or several by size or by rows
CLEAR_SCOPES = ("all", "tdg_rows")
CLEAR_METHODS = ("auto", "truncate", "delete")


def _date(value: Any, name: str) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ConfigError(f"{name}: {value!r} is not an ISO date (YYYY-MM-DD)") from exc


_SIZE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(KB|MB|GB)\s*", re.IGNORECASE)
_SIZE_UNITS = {"KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}  # as Windows shows file sizes


def parse_size(text: str) -> int:
    """'500 MB' -> bytes."""
    match = _SIZE.fullmatch(str(text))
    size = int(float(match.group(1)) * _SIZE_UNITS[match.group(2).upper()]) if match else 0
    if size < 1:
        raise ConfigError(f"File size {text!r}: use a number and KB, MB or GB, for example 500 MB")
    return size


def format_size(size: int) -> str:
    for unit in ("GB", "MB", "KB"):
        if size >= _SIZE_UNITS[unit]:
            return f"{size / _SIZE_UNITS[unit]:,.2f} {unit}"
    return f"{size:,} bytes"


def _file_split(value: dict | None) -> dict:
    """{"by": "size", "size": "200 MB"} or {"by": "rows", "rows": 1000000}; {} = one file per table."""
    value = dict(value or {})
    by = value.get("by") or "single"
    if by not in FILE_SPLITS:
        raise ConfigError(f"file_split must be one of {FILE_SPLITS}")
    if by == "single":
        return {}
    if by == "size":
        size = str(value.get("size") or "").strip()
        parse_size(size)
        return {"by": "size", "size": size}
    try:
        rows = int(value.get("rows"))
    except (TypeError, ValueError) as exc:
        raise ConfigError("Rows per file must be a whole number, 1 or more") from exc
    if rows < 1:
        raise ConfigError("Rows per file must be a whole number, 1 or more")
    return {"by": "rows", "rows": rows}


def _table_seed(d: dict, table: str) -> int | None:
    value = d.get("seed")
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{table}: seed must be a whole number") from exc


@dataclass
class ClearOption:
    enabled: bool = False
    scope: str = "all"
    method: str = "auto"

    @classmethod
    def from_dict(cls, d: dict | None, table: str) -> "ClearOption":
        d = d or {}
        opt = cls(bool(d.get("enabled", False)), d.get("scope", "all"), d.get("method", "auto"))
        if opt.scope not in CLEAR_SCOPES:
            raise ConfigError(f"{table}: clear.scope must be one of {CLEAR_SCOPES}")
        if opt.method not in CLEAR_METHODS:
            raise ConfigError(f"{table}: clear.method must be one of {CLEAR_METHODS}")
        return opt

    def to_dict(self) -> dict:
        return {"enabled": self.enabled, "scope": self.scope, "method": self.method}


@dataclass
class TableJob:
    name: str
    columns: dict[str, dict]
    rows: int | None = None
    rules: list[dict] = field(default_factory=list)
    clear: ClearOption = field(default_factory=ClearOption)
    driving_parent: str | None = None
    children_per_parent: Any = None  # int or [min, max]
    entity_source: dict[str, str] = field(default_factory=dict)  # entity group -> FK column
    schema: Any = None  # offline metadata (TableSpec.from_dict format) when there is no database
    accepted_checks: list[str] = field(default_factory=list)  # check constraints the user accepts unverified
    reseed_identity: bool = False  # reset identity values after clearing
    seed: int | None = None  # overrides the job seed for this table only
    target: dict = field(default_factory=dict)  # {"schema": ..., "table": ...}: where this table loads (see Job.target)
    file_size: str = ""  # File only mode: write rows until the file reaches this size, e.g. "500 MB"; rows is ignored

    @property
    def size_bytes(self) -> int:
        return parse_size(self.file_size) if self.file_size else 0

    @classmethod
    def from_dict(cls, d: dict) -> "TableJob":
        name = d.get("name")
        if not name:
            raise ConfigError("Every table needs a name")
        columns = d.get("columns") or {}
        for col, cfg in columns.items():
            if not isinstance(cfg, dict) or "policy" not in cfg:
                raise ConfigError(f"{name}.{col}: column config needs a 'policy'")
        rows = d.get("rows")
        cpp = d.get("children_per_parent")
        file_size = str(d.get("file_size") or "").strip()
        if file_size:
            parse_size(file_size)
            if d.get("driving_parent"):
                raise ConfigError(f"{name}: a file size is for a table with its own row count; this table's rows "
                                  f"follow its parent, so set the size on the parent")
        if d.get("driving_parent"):
            if cpp is None:
                raise ConfigError(f"{name}: driving_parent needs children_per_parent (n or [min, max])")
            bounds = cpp if isinstance(cpp, list) else [cpp, cpp]
            if len(bounds) != 2 or not all(isinstance(b, int) and b >= 0 for b in bounds) or bounds[0] > bounds[1]:
                raise ConfigError(f"{name}: children_per_parent must be n or [min, max] with 0 <= min <= max")
        elif (rows is not None or not file_size) and (not isinstance(rows, int) or rows < 0):
            raise ConfigError(f"{name}: 'rows' must be a non-negative integer")
        rules = d.get("rules") or []
        for rule in rules:
            if not isinstance(rule, dict) or "when" not in rule or not isinstance(rule.get("then"), dict):
                raise ConfigError(f"{name}: each rule needs 'when' and a 'then' object")
        return cls(name=name, columns=dict(columns), rows=rows, rules=list(rules),
                   clear=ClearOption.from_dict(d.get("clear"), name), driving_parent=d.get("driving_parent"),
                   children_per_parent=cpp, entity_source=dict(d.get("entity_source") or {}),
                   schema=d.get("schema"), accepted_checks=[str(c).upper() for c in d.get("accepted_checks") or []],
                   reseed_identity=bool(d.get("reseed_identity", False)), seed=_table_seed(d, name),
                   target=dict(d.get("target") or {}), file_size=file_size)

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name}
        if self.rows is not None:
            out["rows"] = self.rows
        out["clear"] = self.clear.to_dict()
        if self.driving_parent:
            out["driving_parent"] = self.driving_parent
            out["children_per_parent"] = self.children_per_parent
        if self.entity_source:
            out["entity_source"] = self.entity_source
        out["columns"] = self.columns
        if self.rules:
            out["rules"] = self.rules
        if self.accepted_checks:
            out["accepted_checks"] = self.accepted_checks
        if self.reseed_identity:
            out["reseed_identity"] = True
        if self.seed is not None:
            out["seed"] = self.seed
        if self.target:
            out["target"] = self.target
        if self.file_size:
            out["file_size"] = self.file_size
        if self.schema is not None:
            out["schema"] = self.schema
        return out


@dataclass
class Job:
    tables: list[TableJob]
    seed: int = 1
    country: str = "US"
    reference_date: date = date(2026, 1, 1)
    dictionary_profile: str | None = None
    connection_profile: str | None = None
    schema_map: dict[str, str] = field(default_factory=dict)
    load_mode: str = "insert"
    batch_size: int = 2000
    commit_interval: int = 10
    date_min: date | None = None
    date_max: date | None = None
    max_errors: int = 1000  # on_error = limit: rejected rows per table before the run stops
    on_error: str = "limit"  # one of ON_ERROR
    parent_key_limit: int = 100_000  # existing parent keys read per FK
    key_gap: int = 1_000_000  # sequence start = auto: next multiple of this above MAX(key)
    # Read the structure from the job's connection and load elsewhere: {"connection": profile or None for the same
    # connection, "schema": default target schema, "if_exists": stop | append | clear}. Empty = load the source table.
    target: dict = field(default_factory=dict)
    load_method: str = "insert"  # one of LOAD_METHODS
    parallel_connections: int = 4  # load methods parallel_tables and parallel
    file_format: dict = field(default_factory=dict)  # File only mode: FlatFileFormat options (delimiter, ...)
    sql_script: dict = field(default_factory=dict)  # File only mode: {"dialect", "ddl", "dml", "schema", "commit_every"}
    file_split: dict = field(default_factory=dict)  # File only mode: see _file_split
    generate_processes: int = 1  # File only mode: processes that generate rows at the same time
    load_after: bool = False  # File only mode: load the files into the database once they are written
    template_version: str = CURRENT_VERSION
    warnings: list[str] = field(default_factory=list)

    @property
    def reject_limit(self) -> int | None:
        """The rejected rows per table a run accepts before it stops; None = no limit."""
        return {"stop": 0, "continue": None}.get(self.on_error, self.max_errors)

    @property
    def split_bytes(self) -> int:
        return parse_size(self.file_split["size"]) if self.file_split.get("by") == "size" else 0

    @property
    def split_rows(self) -> int:
        return int(self.file_split["rows"]) if self.file_split.get("by") == "rows" else 0

    def for_load_after(self) -> "Job":
        """The same job as a database load, for the step that follows writing the files."""
        clear = any(t.clear.enabled for t in self.tables)
        return replace(self, load_mode="clear_and_insert" if clear else "insert")

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        d, warnings = migrate(dict(d))
        if d.get("load_mode", "insert") not in LOAD_MODES:
            raise ConfigError(f"load_mode must be one of {LOAD_MODES}")
        ref = _date(d.get("reference_date"), "reference_date")
        if ref is None:
            ref = date.today()
            warnings.append(f"No reference_date in template; using today ({ref}). Set it for reproducible runs.")
        try:
            seed = int(d.get("seed", 1))
            batch_size = int(d.get("batch_size", 2000))
            commit_interval = int(d.get("commit_interval", 10))
            max_errors = int(d.get("max_errors", 1000))
            parent_key_limit = int(d.get("parent_key_limit", 100_000))
            key_gap = int(d.get("key_gap", 1_000_000))
            parallel_connections = int(d.get("parallel_connections", 4))
            generate_processes = int(d.get("generate_processes", 1))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"seed, batch_size, commit_interval, max_errors, parent_key_limit, key_gap, "
                              f"parallel_connections and generate_processes must be integers: {exc}") from exc
        if not 1 <= generate_processes <= MAX_PARALLEL_CONNECTIONS:
            raise ConfigError(f"Processes must be a whole number from 1 to {MAX_PARALLEL_CONNECTIONS}")
        load_after = bool(d.get("load_after", False))
        if load_after and d.get("load_method") == "bulk":
            raise ConfigError("Loading the files after generating needs a standard or parallel load method; bulk files "
                              "write loader scripts instead of loading")
        if d.get("load_method", "insert") not in LOAD_METHODS:
            raise ConfigError(f"load_method must be one of {LOAD_METHODS}")
        if not 1 <= parallel_connections <= MAX_PARALLEL_CONNECTIONS:
            raise ConfigError(f"parallel_connections must be between 1 and {MAX_PARALLEL_CONNECTIONS}")
        if batch_size < 1 or commit_interval < 1 or key_gap < 1 or parent_key_limit < 1:
            raise ConfigError("batch_size, commit_interval, key_gap and parent_key_limit must be at least 1")
        if max_errors < 0:
            raise ConfigError("The limit of rejected rows cannot be negative")
        on_error = d.get("on_error") or "limit"
        if on_error not in ON_ERROR:
            raise ConfigError(f"on_error must be one of {ON_ERROR}")
        target = dict(d.get("target") or {})
        if target and target.get("if_exists", "stop") not in TARGET_IF_EXISTS:
            raise ConfigError(f"target.if_exists must be one of {TARGET_IF_EXISTS}")
        tables = [TableJob.from_dict(t) for t in d.get("tables") or []]
        if not tables:
            raise ConfigError("The job has no tables")
        names = [t.name.upper() for t in tables]
        if len(set(names)) != len(names):
            raise ConfigError("A table appears twice in the job")
        return cls(tables=tables, seed=seed, country=(d.get("country") or "US").upper(), reference_date=ref,
                   dictionary_profile=d.get("dictionary_profile"), connection_profile=d.get("connection_profile"),
                   schema_map=dict(d.get("schema_map") or {}), load_mode=d.get("load_mode", "insert"),
                   batch_size=batch_size, commit_interval=commit_interval,
                   date_min=_date(d.get("date_min"), "date_min"), date_max=_date(d.get("date_max"), "date_max"),
                   max_errors=max_errors, on_error=on_error, parent_key_limit=parent_key_limit, key_gap=key_gap,
                   target=target, load_method=d.get("load_method", "insert"),
                   parallel_connections=parallel_connections,
                   file_format=dict(d.get("file_format") or {}), sql_script=dict(d.get("sql_script") or {}),
                   file_split=_file_split(d.get("file_split")), generate_processes=generate_processes,
                   load_after=load_after, template_version=CURRENT_VERSION, warnings=warnings)

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "template_version": CURRENT_VERSION,
            "connection_profile": self.connection_profile,
            "dictionary_profile": self.dictionary_profile,
            "country": self.country,
            "seed": self.seed,
            "reference_date": self.reference_date.isoformat(),
            "schema_map": self.schema_map,
            "load_mode": self.load_mode,
            "batch_size": self.batch_size,
            "commit_interval": self.commit_interval,
            "max_errors": self.max_errors,
            "parent_key_limit": self.parent_key_limit,
            "key_gap": self.key_gap,
        }
        if self.on_error != "limit":
            out["on_error"] = self.on_error
        if self.date_min:
            out["date_min"] = self.date_min.isoformat()
        if self.date_max:
            out["date_max"] = self.date_max.isoformat()
        if self.target:
            out["target"] = self.target
        if self.load_method != "insert":
            out["load_method"] = self.load_method
            out["parallel_connections"] = self.parallel_connections
        if self.file_format:
            out["file_format"] = self.file_format
        if self.sql_script:
            out["sql_script"] = self.sql_script
        if self.file_split:
            out["file_split"] = self.file_split
        if self.generate_processes != 1:
            out["generate_processes"] = self.generate_processes
        if self.load_after:
            out["load_after"] = True
        out["tables"] = [t.to_dict() for t in self.tables]
        return out

    def table(self, name: str) -> TableJob:
        for t in self.tables:
            if t.name.upper() == name.upper():
                return t
        raise ConfigError(f"Table {name} is not in the job")

    @classmethod
    def load(cls, path: Path) -> "Job":
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Cannot read template {path}: {exc}") from exc
        return cls.from_dict(data)

    def save(self, path: Path) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)
            f.write("\n")


def migrate(d: dict) -> tuple[dict, list[str]]:
    """Bring an older template up to CURRENT_VERSION."""
    warnings: list[str] = []
    version = str(d.get("template_version") or "1.0")
    if version == "1.0":
        if d.get("load_mode") in ("truncate", "truncate_insert", "truncate_then_insert"):
            d["load_mode"] = "clear_and_insert"
            for t in d.get("tables") or []:
                t.setdefault("clear", {"enabled": True, "scope": "all", "method": "auto"})
            warnings.append("Template 1.0 'truncate' mode migrated to clear_and_insert (all rows, auto method)")
        version = "1.1"
    if version != CURRENT_VERSION:
        raise ConfigError(f"Unsupported template_version {version!r} (this tool reads up to {CURRENT_VERSION})")
    d["template_version"] = version
    return d, warnings
