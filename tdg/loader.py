"""Database runs: validate -> (confirmed) clear -> generate and load -> report. Also Purge run.

Order of work (spec sections 9-11):
1. prepare(): read metadata, plan, preview-check constraints, validate clearing and safety rules. Nothing is
   written to the database here.
2. run(): clear marked tables children-first, then load parents-first in batches with a commit every
   commit_interval batches. A failed batch is rolled back, the earlier uncommitted batches are replayed, and
   the failed batch is retried row by row; bad rows go to rejects_<table>.csv. Inserted keys are recorded in
   the run registry when committed.
"""
from __future__ import annotations

import csv
import logging
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .adapters import create_adapter
from .adapters.base import AdapterError, DatabaseAdapter, DatabaseStopped, as_params, whole_database_problem
from .connections import AdminPolicy
from .engine.bulk_load import BULK_DATABASES, BulkWriter
from .engine.checks import parse_check
from .engine.environment import Environment
from .engine.errors import ConfigError, Issue, TdgError
from .engine.file_source import ExistingFileRows, FilePlan, FileRows
from .engine.file_writer import _cell
from .engine.flatfile import FlatFileFormat
from .engine.generator import JobRunner
from .engine.job import ClearOption, Job, TableJob
from .engine.model import TableSpec
from .engine.planner import estimated_rows, table_order
from .engine.profiler import TableProfiler, write_profile_csv
from .engine.table_copy import COPY_DATABASES, TableCopy, copy_table, script_text
from .explain import log_error, reject_reason, scrub, short_advice
from .repository import target_id
from .run_registry import RunRegistry

log = logging.getLogger("tdg")

PREVIEW_ROWS = 50
WRITER_METHODS = ("background", "parallel_tables", "parallel")


BULK_NO_LIMIT = 2_147_483_647  # the largest error count SQL*Loader and bcp take on every platform we build for


@dataclass
class TableReport:
    table: str
    physical: str
    cleared: int | None = None
    clear_method: str = ""
    inserted: int = 0
    rejected: int = 0
    seconds: float = 0.0
    reject_file: str = ""
    file_bytes: int = 0  # size of the data file, for file output
    reject_reasons: dict[str, int] = field(default_factory=dict)  # the database's reason -> how many rows

    def count_rejects(self, messages) -> None:
        for message in messages:
            reason = reject_reason(message)
            self.reject_reasons[reason] = self.reject_reasons.get(reason, 0) + 1

    def top_reason(self) -> str:
        return max(self.reject_reasons, key=self.reject_reasons.get) if self.reject_reasons else ""


@dataclass
class RunReport:
    run_id: str
    status: str = "running"  # running | done | failed | cancelled
    tables: dict[str, TableReport] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    message: str = ""
    elapsed: float = 0.0
    seed: int | None = None
    job_file: str = ""  # exact job used, saved for re-use
    log_file: str = ""  # this run's own log
    run_seq: int | None = None  # repository run number, when a repository is used
    profiles: list = field(default_factory=list)  # engine.profiler.TableProfile per table
    profile_file: str = ""
    extra_files: list = field(default_factory=list)  # SQL scripts written next to the data files
    profile_note: str = ""  # what the data profile leaves out, when it does not cover every row

    def summary(self) -> dict:
        return {"status": self.status, "message": self.message, "elapsed": round(self.elapsed, 1),
                "seed": self.seed, "job_file": self.job_file, "log_file": self.log_file, "run_seq": self.run_seq,
                "tables": {k: vars(v) for k, v in self.tables.items()}}


def stop_if_whole_database(table: str, message: str) -> None:
    """A full tablespace, a lost connection and the like stop the run, whatever On error says: every further row
    would fail the same way, so retrying each one would only fill the reject file."""
    if whole_database_problem(message):
        raise DatabaseStopped(f"{table}: the database cannot take more rows, so the run stopped instead of rejecting "
                              f"each row. Database message: {message}. Rows up to the last commit stay in the table; "
                              f"fix the cause, then load the remaining rows.")


class ThreadFamily(logging.Filter):
    """Lines from one thread and the threads it started (named '<thread>/...'): one run's own log."""

    def __init__(self, root: str) -> None:
        super().__init__()
        self.root = root

    def filter(self, record: logging.LogRecord) -> bool:
        return record.threadName == self.root or record.threadName.startswith(self.root + "/")


def existing_file_job(table: str, *, clear: bool = False, **settings) -> Job:
    """The job behind File > Load existing file: one table, nothing to generate. settings: batch_size, on_error, ..."""
    option = ClearOption(enabled=True) if clear else ClearOption()
    return Job(tables=[TableJob(name=table, columns={}, rows=0, clear=option)],
               load_mode="clear_and_insert" if clear else "insert", **settings)


def reject_stop_message(job: Job, table: str, tr: TableReport) -> str:
    """Why the run must stop because of the table's rejected rows; '' while it may go on (Settings > On error)."""
    limit = job.reject_limit
    if limit is None or tr.rejected <= limit:
        return ""
    if job.on_error == "stop":
        return (f"{table}: stopped at the first rejected row ({tr.rejected:,} in this batch). See {tr.reject_file}. "
                f"Most common reason: {tr.top_reason()}")
    return (f"{table}: {tr.rejected:,} rejected rows exceed the limit of {limit:,}; see {tr.reject_file}. "
            f"Most common reason: {tr.top_reason()}")


def summarise_rejects(report: RunReport) -> None:
    """Rejected rows: how many per table, the most common reason and what to do, on the Report and in the log."""
    summaries = []
    for tr in report.tables.values():
        if not tr.rejected:
            continue
        reason = tr.top_reason()
        text = f"{tr.rejected:,} rows were rejected. Most common reason ({tr.reject_reasons.get(reason, 0):,} rows): " \
               f"{reason}"
        advice = short_advice(reason)
        if advice:
            text += f" {advice}"
        text += f" Every rejected row and its reason: {tr.reject_file}"
        log.warning("%s: %s", tr.table, text)
        summaries.append(Issue("warning", text, tr.table))
    report.issues[:0] = summaries


def finish_profiles(report: RunReport, profilers: dict[str, TableProfiler], folder: Path) -> None:
    """Put the data profile on the report and save it next to the run's logs. Never fails a run."""
    try:
        report.profiles = [p.result() for p in profilers.values()]
        if report.profiles:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "profile.csv"
            write_profile_csv(path, report.profiles)
            report.profile_file = str(path)
    except Exception as exc:
        log.warning("could not build the data profile: %s", exc)


def save_job_copy(job: Job, folder: Path) -> str:
    """Write the exact job (including seed and reference date) next to the run's logs; '' if not possible."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "job.json"
        job.save(path)
        return str(path)
    except OSError as exc:
        log.warning("could not save the job copy: %s", exc)
        return ""


class Loader:
    def __init__(self, job: Job, adapter: DatabaseAdapter, env: Environment, base_dir: Path, *,
                 template_name: str = "", confirm_clear: bool = False, policy: AdminPolicy | None = None,
                 registry: RunRegistry | None = None,
                 progress: Callable[[str, int, int], None] | None = None,
                 cancel: threading.Event | None = None, pause: threading.Event | None = None,
                 repository=None, job_name: str = "", job_version: int | None = None,
                 connection_factory: Callable[[], DatabaseAdapter] | None = None,
                 bulk_dir: Path | str | None = None, target_adapter: DatabaseAdapter | None = None) -> None:
        self.job = job
        # With job.target, `adapter` only supplies the structure and rows go to the target: self.adapter is always the
        # connection that is written to. target_adapter None means the target is on the same connection.
        self.source: DatabaseAdapter | None = adapter if job.target else None
        self._target_missing = bool(job.target and job.target.get("connection") and target_adapter is None)
        self._source_names: dict[str, tuple[str, str]] = {}  # job table -> (schema, table) on the source
        self._ref_names: dict[str, str] = {}  # source table, upper case -> "SCHEMA.TABLE" on the target, upper case
        self._to_create: dict[str, TableCopy] = {}  # job table, upper case -> statements, parents first
        self.target_exists: dict[str, bool] = {}  # job table, upper case -> the target table already exists
        self.connection_factory = connection_factory  # extra connections for the parallel load methods
        self.bulk_dir = bulk_dir
        self.repository = repository  # tdg.repository.Repository or None
        self.job_name = job_name or (Path(template_name).stem if template_name else "")
        self.job_version = job_version
        self.run_seq: int | None = None
        self.adapter = target_adapter or adapter
        self.env = env
        self.base_dir = Path(base_dir)
        self.template_name = template_name
        self.confirm_clear = confirm_clear
        self.policy = policy or AdminPolicy()
        self.registry = registry or RunRegistry(self.base_dir / "logs" / "run_registry.sqlite")
        self.progress = progress
        self.cancel = cancel or threading.Event()
        self.pause = pause or threading.Event()  # set = paused at the next batch boundary
        self.specs: dict[str, TableSpec] = {}
        self._phys: dict[str, tuple[str, str]] = {}
        self.issues: list[Issue] = []
        self.runner: JobRunner | None = None
        self.run_id = ""
        self._recording = False
        self._profilers: dict[str, TableProfiler] = {}
        self._install_hooks()

    # --- names ----------------------------------------------------------------------------------

    @property
    def connection(self) -> str:
        return self.adapter.profile.name

    def mapped_name(self, table: str) -> str:
        schema, _, name = table.rpartition(".")
        if schema:
            for src, dst in self.job.schema_map.items():
                if src.upper() == schema.upper():
                    return f"{dst}.{name}"
        return table

    def physical(self, table: str) -> tuple[str, str]:
        key = table.upper()
        if key not in self._phys:
            self._phys[key] = self.adapter.resolve(self.mapped_name(table))
        return self._phys[key]

    def physical_name(self, table: str) -> str:
        return ".".join(self.physical(table))

    # --- engine hooks -----------------------------------------------------------------------------

    def _install_hooks(self) -> None:
        env = self.env

        def key_allocator(table: str, column: str) -> int:
            s, t = self.physical(table)
            # a table still to be created has no rows yet, and it does not exist during Preview
            current = None if table.upper() in self._to_create else self.adapter.max_value(s, t, column)
            if current is None:
                start = 1
            else:
                try:
                    start = (int(current) // self.job.key_gap + 1) * self.job.key_gap
                except (TypeError, ValueError) as exc:
                    raise ConfigError(f"{table}.{column}: sequence start=auto needs a numeric column "
                                      f"(MAX is {current!r})") from exc
            if self._recording:
                self.registry.record_key_range(self.run_id, self.connection, self.physical_name(table), column, start)
            return start

        def existing_keys(table: str, column: str):
            if table.upper() in self._to_create:
                return []
            if self.source is not None and table.upper() not in self._phys:
                s, t = self.source.resolve(table)  # a parent outside the job: its values come from the source
                return [r[0] for r in self.source.fetch_existing_values(s, t, [column], self.job.parent_key_limit)]
            s, t = self.physical(table)
            return [r[0] for r in self.adapter.fetch_existing_values(s, t, [column], self.job.parent_key_limit)]

        def existing_unique(table: str, columns):
            if table.upper() in self._to_create:
                return []
            if table.upper() in {t.name.upper() for t in self.tables_to_clear() if t.clear.scope == "all"}:
                return []  # the table is emptied before loading
            s, t = self.physical(table)
            rows = self.adapter.fetch_existing_values(s, t, list(columns))
            return [r[0] for r in rows] if len(columns) == 1 else rows

        env.key_allocator = key_allocator
        env.existing_keys = existing_keys
        env.existing_unique = existing_unique

    # --- validation ------------------------------------------------------------------------------

    def _err(self, message: str, table: str | None = None, column: str | None = None) -> None:
        self.issues.append(Issue("error", message, table, column))

    def _warn(self, message: str, table: str | None = None, column: str | None = None) -> None:
        self.issues.append(Issue("warning", message, table, column))

    @property
    def load_method(self) -> str:
        """The job's load method, or plain insert when this connection cannot do it (a warning says so)."""
        method = self.job.load_method
        if method in WRITER_METHODS and not self.adapter.supports_parallel:
            return "insert"
        return method

    def tables_to_clear(self) -> list[TableJob]:
        if self.load_method == "bulk":
            return []
        clear_existing = self.source is not None and self.job.target.get("if_exists") == "clear"
        marked = self.job.load_mode == "clear_and_insert"
        return [t for t in self.job.tables if t.name.upper() not in self._to_create
                and (clear_existing or (marked and t.clear.enabled))]

    # --- a target other than the source table ----------------------------------------------------------

    def _target_name(self, t: TableJob, spec: TableSpec) -> tuple[str, str]:
        source_schema, source_table = spec.name.rsplit(".", 1)
        schema = t.target.get("schema") or self.job.target.get("schema") or source_schema
        table = t.target.get("table") or source_table
        if self.adapter.db_type == "oracle":  # unquoted names are upper case there; 'qa_test' typed means QA_TEST
            schema, table = schema.upper(), table.upper()
        return schema, table

    def _prepare_target(self) -> None:
        """Structure from the source, names from the job. Reads both databases and writes nothing."""
        source, target = self.source, self.adapter
        if self._target_missing:
            self._err(f"The target connection {self.job.target['connection']} is not connected: open the Target "
                      f"window in Settings and press Connect")
            return
        if source.db_type != target.db_type or target.db_type not in COPY_DATABASES:
            self._err(f"A different target works from Oracle to Oracle and from SQL Server to SQL Server, not from "
                      f"{source.db_type} to {target.db_type}")
            return
        self._to_create, self._ref_names, self.target_exists = {}, {}, {}
        used: dict[tuple[str, str], str] = {}
        if_exists = self.job.target.get("if_exists", "stop")
        for t in self.job.tables:
            key = t.name.upper()
            try:
                spec = source.get_table_spec(self.mapped_name(t.name))
                self.specs[key] = spec
                self._source_names[key] = tuple(spec.name.rsplit(".", 1))  # type: ignore[assignment]
                name = self._target_name(t, spec)
                self._phys[key] = name
                self._ref_names[key] = self._ref_names[spec.name.upper()] = ".".join(name).upper()
                if name in used:
                    self._err(f"{'.'.join(name)} is also the target of {used[name]}", t.name)
                used[name] = t.name
                exists = target.table_exists(*name)
                self.target_exists[key] = exists
                if t.schema is not None:
                    self._drift(t, spec)
                if source is target and name == self._source_names[key]:
                    self._warn("the target is the source table itself", t.name)
                if exists:
                    self._check_existing_target(t, name, if_exists)
            except (AdapterError, TdgError) as exc:
                self._err(str(exc), t.name)
            except Exception as exc:  # driver errors while reading the catalog
                self._err(f"cannot read metadata: {target.error_text(exc)}", t.name)
        if any(i.is_error for i in self.issues):
            return
        known = {s.upper() for s in target.list_schemas()}
        for t in self.job.tables:
            key = t.name.upper()
            if self.target_exists[key]:
                continue
            schema, table = self._phys[key]
            if schema.upper() not in known:
                self._err(f"schema {schema} does not exist on {target.profile.name}", t.name)
                continue
            parents = {ref: target.qualified(*self._phys_of_ref(ref)) for ref in self._ref_names}
            copy = copy_table(self.specs[key], target.db_type, target.qualified(schema, table), parents)
            self._to_create[key] = copy
            for note in copy.notes:
                self._warn(note, t.name)
            source_schema, source_table = self._source_names[key]
            not_copied = [c.name for c in source.get_check_constraints(source_schema, source_table)]
            triggers = source.get_triggers(source_schema, source_table)
            if not_copied:
                self._warn(f"check constraints not copied to the target: {', '.join(not_copied)}", t.name)
            if triggers:
                self._warn(f"triggers not copied to the target: {', '.join(triggers)}", t.name)
            self._warn(f"{schema}.{table} will be created when the run starts", t.name)

    def _phys_of_ref(self, ref: str) -> tuple[str, str]:
        wanted = self._ref_names[ref]
        return next(n for n in self._phys.values() if ".".join(n).upper() == wanted)

    def _check_existing_target(self, t: TableJob, name: tuple[str, str], if_exists: str) -> None:
        schema, table = name
        if if_exists == "stop":
            self._err(f"{schema}.{table} already exists on {self.adapter.profile.name}. Choose append or clear in the "
                      f"Target window, or another target name", t.name)
            return
        live = {c.key: c for c in self.adapter.get_columns(schema, table)}
        spec = self.specs[t.name.upper()]
        for column, config in t.columns.items():
            if config.get("policy") == "default":
                continue
            wanted = spec.find(column)
            have = live.get(column.upper())
            if have is None:
                self._err(f"column {column} is not in the existing target table {schema}.{table}", t.name)
            elif wanted is not None and have.type != wanted.type:
                self._warn(f"column {column} is {have.type} on the target and {wanted.type} on the source", t.name)
        triggers = self.adapter.get_triggers(schema, table)
        if triggers:
            self._warn(f"the target has enabled triggers that may change or reject rows: {', '.join(triggers)}", t.name)

    def check_target(self) -> list[Issue]:
        """Only the target checks, without generating any rows: for the Target window."""
        self.issues = []
        if self.source is not None:
            self._prepare_target()
        return self.issues

    def target_ddl(self) -> str:
        """The statements a run would execute, parents first. Empty when no table has to be created."""
        if not self._to_create:
            return ""
        order = [t.name.upper() for t in table_order(self.job, self.specs)]
        return script_text([self._to_create[k] for k in order if k in self._to_create], self.adapter.db_type)

    def _create_targets(self, report: RunReport) -> None:
        if not self._to_create:
            return
        if self.load_method == "bulk":  # bulk files write nothing to the database: the script is for the user to run
            folder = self._bulk_folder()
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "create_tables.sql"
            path.write_text(self.target_ddl(), encoding="utf-8")
            report.extra_files.append(str(path))
            report.issues.append(Issue("warning", f"The target tables do not exist yet: run {path} before the loader "
                                                  f"script"))
            return
        ordered = [t for t in table_order(self.job, self.specs) if t.name.upper() in self._to_create]
        for t in ordered:
            copy = self._to_create[t.name.upper()]
            self.adapter.execute(copy.create)
            report.tables[t.name.upper()].clear_method = "table created"
            log.info("created %s", copy.target)
        for t in ordered:
            for statement in self._to_create[t.name.upper()].foreign_keys:
                self.adapter.execute(statement)
        self.adapter.commit()

    def prepare(self) -> list[Issue]:
        """Read metadata, plan and validate. Writes nothing to the database."""
        self.issues = []
        profile = self.adapter.profile
        if profile.production and not self.policy.allow_production:
            self._err(f"{profile.name} is tagged Production; runs are blocked unless config/policy.json sets "
                      f"allow_production")
        if self.job.load_mode == "file":
            self._err("load_mode is 'file'; use --out to write files instead of loading the database")
        if self.job.load_method in WRITER_METHODS and not self.adapter.supports_parallel:
            self._warn(f"{self.adapter.label or self.adapter.db_type} takes one writer at a time, so the standard "
                       f"insert is used instead of load method {self.job.load_method}")
        if self.job.load_method == "bulk":
            if self.adapter.db_type not in BULK_DATABASES:
                self._err(f"Bulk files are for {', '.join(BULK_DATABASES)}; choose another load method for this "
                          f"connection")
            if ((self.job.load_mode == "clear_and_insert" and any(t.clear.enabled for t in self.job.tables))
                    or (self.source is not None and self.job.target.get("if_exists") == "clear")):
                self._warn("Bulk files do not clear tables: the tables marked for clearing stay as they are, so "
                           "clear them yourself before running the loader script")

        sized = [t.name for t in self.job.tables if t.file_size]
        if sized and not self.job.load_after:
            self._warn(f"File size only applies to File only mode; this load uses the row count for {', '.join(sized)}")
        if self.source is not None:
            self._prepare_target()
        for t in self.job.tables if self.source is None else ():
            try:
                spec = self.adapter.get_table_spec(self.mapped_name(t.name))
            except (AdapterError, TdgError) as exc:
                self._err(str(exc), t.name)
                continue
            except Exception as exc:  # driver errors while reading the catalog
                self._err(f"cannot read metadata: {self.adapter.error_text(exc)}", t.name)
                continue
            self.specs[t.name.upper()] = spec
            self._phys[t.name.upper()] = tuple(spec.name.rsplit(".", 1))  # type: ignore[assignment]
            if t.schema is not None:
                self._drift(t, spec)
            s, n = self.physical(t.name)
            triggers = self.adapter.get_triggers(s, n)
            if triggers:
                self._warn(f"has enabled triggers that may change or reject rows: {', '.join(triggers)}", t.name)

        if any(i.is_error for i in self.issues):
            return self.issues

        total = sum(estimated_rows(self.job).values())
        limit = self.policy.max_rows_per_run
        if limit is not None and total > limit:
            self._err(f"about {total:,} rows exceeds max_rows_per_run ({limit:,}) "
                      f"in config/policy.json")

        self.runner = JobRunner(self.job, self.env, self.specs)
        self.issues.extend(self.runner.plan())
        if not any(i.is_error for i in self.issues):
            self._check_constraints()
        self._validate_clear()
        return self.issues

    def _drift(self, t: TableJob, live: TableSpec) -> None:
        declared = TableSpec.from_dict(t.name, t.schema)
        for col in declared.columns:
            now = live.find(col.name)
            if now is None:
                self._err(f"column {col.name} is in the template schema but not in the database", t.name)
            elif now.type != col.type:
                self._warn(f"column {col.name} changed type: template {col.type}, database {now.type}", t.name)
            elif col.length and now.length and now.length < col.length:
                self._warn(f"column {col.name} is shorter in the database ({now.length} < {col.length})", t.name)

    def _check_constraints(self) -> None:
        """Generate preview rows and test them against parsed check constraints (spec section 9)."""
        try:
            preview = self.runner.preview(PREVIEW_ROWS)
        except TdgError as exc:
            self._err(f"preview failed: {exc}")
            return
        for t in self.job.tables:
            spec = self.specs[t.name.upper()]
            s, n = self._source_names.get(t.name.upper()) or self.physical(t.name)
            plan = self.runner.plans.get(t.name.upper())
            generated = {cp.name for cp in plan.order} if plan else set()
            for check in (self.source or self.adapter).get_check_constraints(s, n):
                parsed = parse_check(check.name, check.text, {c.name for c in spec.columns})
                if not parsed.parsed:
                    touches = {c.key for c in spec.columns if c.name.upper() in check.text.upper()}
                    if touches & generated and check.name.upper() not in t.accepted_checks:
                        self._err(f"check constraint {check.name} ({check.text}) could not be verified: "
                                  f"{parsed.reason}. Map the column to a value list/range, or add "
                                  f"\"{check.name}\" to accepted_checks", t.name)
                    continue
                bad = [r for r in preview.get(t.name.upper(), []) if parsed.violated_by(r)]
                if bad:
                    self._err(f"{len(bad)} of {len(preview[t.name.upper()])} preview rows violate check "
                              f"{check.name} ({check.text})", t.name)

    def _validate_clear(self) -> None:
        clear = self.tables_to_clear()
        if not clear:
            return
        profile = self.adapter.profile
        if profile.production and not self.policy.allow_clear_on_production:
            self._err(f"{profile.name} is tagged Production; clearing tables needs allow_clear_on_production "
                      f"in config/policy.json")
        if not self.confirm_clear:
            self._err("tables are marked for clearing; confirm with --confirm-clear (UI: type CLEAR)")
        marked = set()
        for t in clear:
            try:
                marked.add(self.physical(t.name))
            except AdapterError:
                pass
        for t in clear:
            if t.name.upper() not in self.specs:
                continue
            s, n = self.physical(t.name)
            if t.clear.method == "truncate" and t.clear.scope == "all" and not self.adapter.truncate_allowed(s, n):
                self._err("clear.method is truncate, but the table is referenced by a foreign key; use auto or "
                          "delete", t.name)
            for ds, dn in self.adapter.get_dependents(s, n):
                if (ds, dn) not in marked and self.adapter.has_rows(ds, dn):
                    self._err(f"dependent table {ds}.{dn} holds rows; also clear it, or don't clear this table",
                              t.name)

    # --- run ---------------------------------------------------------------------------------------

    def describe_clear(self) -> list[tuple[str, int, str, str]]:
        """For the confirmation dialog: (table, current rows, scope, method)."""
        out = []
        for t in self.tables_to_clear():
            s, n = self.physical(t.name)
            out.append((f"{s}.{n}", self.adapter.row_count(s, n), t.clear.scope, t.clear.method))
        return out

    def prepare_existing_file(self, files: list[Path], fmt: FlatFileFormat, mapping: dict[str, str]) -> list[Issue]:
        """Check the table and the column mapping for a load of files that already exist. Writes nothing.
        The job holds one table and no columns; run() then inserts the files' rows. mapping: file column -> table column."""
        self.issues = []
        profile = self.adapter.profile
        if profile.production and not self.policy.allow_production:
            self._err(f"{profile.name} is tagged Production; runs are blocked unless config/policy.json sets "
                      f"allow_production")
        if self.job.load_method in WRITER_METHODS and not self.adapter.supports_parallel:
            self._warn(f"{self.adapter.label or self.adapter.db_type} takes one writer at a time, so the standard "
                       f"insert is used instead of load method {self.job.load_method}")
        table = self.job.tables[0]
        try:
            spec = self.adapter.get_table_spec(table.name)
        except (AdapterError, TdgError) as exc:
            self._err(str(exc), table.name)
            return self.issues
        except Exception as exc:  # driver errors while reading the catalog
            self._err(f"cannot read metadata: {self.adapter.error_text(exc)}", table.name)
            return self.issues
        key = table.name.upper()
        self.specs[key] = spec
        self._phys[key] = tuple(spec.name.rsplit(".", 1))  # type: ignore[assignment]
        triggers = self.adapter.get_triggers(*self._phys[key])
        if triggers:
            self._warn(f"has enabled triggers that may change or reject rows: {', '.join(triggers)}", table.name)

        chosen = [t for t in mapping.values() if t]
        if not chosen:
            self._err("Choose at least one file column to load", table.name)
        for name in sorted({t for t in chosen if chosen.count(t) > 1}):
            self._err(f"{name} is chosen for more than one file column", table.name)
        output = []
        for column in spec.columns:
            if column.name in chosen:
                if not column.insertable:
                    self._err(f"is filled by the database ({column.generated or 'identity always'}); do not load a "
                              f"file column into it", table.name, column.name)
                output.append(column)
            elif column.needs_value:
                self._err("must have a value (NOT NULL with no default): choose a file column for it", table.name,
                          column.name)
        for name in sorted(set(chosen) - {c.name for c in output}):
            self._err(f"{name} is not a column of the table", table.name)
        if spec.primary_key and not all(k in chosen for k in spec.primary_key):
            self._warn("the primary key is not loaded from the file, so Purge this run cannot remove these rows",
                       table.name)
        elif not spec.primary_key:
            self._warn("the table has no primary key, so Purge this run cannot remove these rows", table.name)
        self._validate_clear()
        if not any(i.is_error for i in self.issues):
            self.runner = ExistingFileRows(FilePlan(key, spec, output, table), files, fmt, mapping,
                                           self.job.batch_size, self.policy.max_rows_per_run)
        return self.issues

    def load_from_files(self, files: dict[str, list[Path]]) -> None:
        """Insert the rows of these files on the next run(), instead of generating them. Call after prepare()."""
        self.runner = FileRows(self.runner, files, FlatFileFormat.from_options(self.job.file_format))

    def run(self) -> RunReport:
        if self.runner is None:
            self.prepare()
        errors = [i for i in self.issues if i.is_error]
        if errors:
            raise ConfigError("Validation failed:\n" + "\n".join(str(e) for e in errors))
        self.run_id = self.registry.start_run(self.connection, self.template_name)
        report = RunReport(self.run_id, issues=list(self.issues), seed=self.job.seed)
        run_dir = self.base_dir / "logs" / self.run_id
        report.job_file = save_job_copy(self.job, run_dir)
        report.log_file = self._start_run_log(run_dir)
        for t in self.job.tables:
            report.tables[t.name.upper()] = TableReport(t.name, self.physical_name(t.name))
        started = time.time()
        log.info("run %s started on %s (%s), job %s, seed %s", self.run_id, self.connection, self.adapter.mode,
                 self.job_name or "-", self.job.seed)
        if self.repository is not None:
            try:
                self.run_seq = report.run_seq = self.repository.start_run(
                    self.run_id, self.job_name, self.job_version, self.template_name, self.adapter.profile,
                    self.job.seed, self.job.to_dict(), report.log_file)
                log.info("repository run number %s", self.run_seq)
            except Exception as exc:
                self._repository_failed(report, exc)
        try:
            self._create_targets(report)
            self._clear(report)
            self._recording = True
            self._load(report)
            if report.status == "running":
                report.status = "done"
        except Exception as exc:
            report.status = "failed"
            report.message = scrub(str(exc))
            log_error(f"Run {self.run_id}", exc, traceback.format_exc())
            try:
                self.adapter.rollback()
            except Exception:
                pass
        finally:
            self._recording = False
            report.elapsed = time.time() - started
            report.issues.extend(getattr(self.runner, "notes", []))
            summarise_rejects(report)
            finish_profiles(report, self._profilers, run_dir)
            self.registry.finish_run(self.run_id, report.status, report.summary())
            if self.repository is not None and self.run_seq is not None:
                try:
                    self.repository.finish_run(self.run_seq, report.status, [
                        {"table": tr.physical, "inserted": tr.inserted, "rejected": tr.rejected,
                         "cleared": tr.cleared, "clear_method": tr.clear_method, "seconds": tr.seconds,
                         "reject_file": tr.reject_file} for tr in report.tables.values()],
                        "" if report.status == "done" else report.message)
                except Exception as exc:
                    self._repository_failed(report, exc)
            log.info("run %s %s in %.1fs", self.run_id, report.status, report.elapsed)
            self._stop_run_log()
        return report

    # --- per-run log and repository ------------------------------------------------------------------

    def _start_run_log(self, run_dir: Path) -> str:
        self._run_log = None
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            path = run_dir / "run.log"
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            handler.addFilter(ThreadFamily(threading.current_thread().name))  # several runs may write at once
            log.addHandler(handler)
            if log.level == logging.NOTSET or log.level > logging.INFO:
                log.setLevel(logging.INFO)
            self._run_log = handler
            return str(path)
        except OSError as exc:
            log.warning("could not create the run log: %s", exc)
            return ""

    def _stop_run_log(self) -> None:
        handler = getattr(self, "_run_log", None)
        if handler is not None:
            log.removeHandler(handler)
            handler.close()
            self._run_log = None

    def _repository_failed(self, report: RunReport, exc: Exception) -> None:
        """The repository is optional: a failure there never stops the data load."""
        message = f"repository not updated ({self.adapter.error_text(exc)}); the run continues without it"
        log.warning(message)
        report.issues.append(Issue("warning", message))
        self.repository = None

    def _recorded_keys(self, table: str) -> tuple[list[str], list[tuple]]:
        """Keys inserted by earlier runs into `table`: local registry plus repository (other machines)."""
        cols, keys = self.registry.keys(self.connection, table)
        if self.repository is not None:
            try:
                rcols, rkeys = self.repository.keys(target_id(self.adapter.profile), table)
                cols = cols or rcols
                keys = list(dict.fromkeys(keys + rkeys))
            except Exception as exc:
                log.warning("could not read keys from the repository: %s", exc)
        return cols, keys

    def _forget_keys(self, table: str) -> None:
        self.registry.forget(self.connection, table)
        if self.repository is not None:
            try:
                self.repository.forget(target_id(self.adapter.profile), table)
            except Exception as exc:
                log.warning("could not clear keys in the repository: %s", exc)

    def _clear(self, report: RunReport) -> None:
        clear = {t.name.upper(): t for t in self.tables_to_clear()}
        for t in reversed(table_order(self.job, self.specs)):
            if t.name.upper() not in clear:
                continue
            tr = report.tables[t.name.upper()]
            s, n = self.physical(t.name)
            if t.clear.scope == "tdg_rows":
                cols, keys = self._recorded_keys(f"{s}.{n}")
                tr.cleared = self.adapter.delete_keys(s, n, cols, keys) if keys else 0
                tr.clear_method = "delete (TDG rows)"
                self._forget_keys(f"{s}.{n}")
            else:
                tr.cleared, tr.clear_method = self.adapter.clear_table(s, n, t.clear.method)
                if t.reseed_identity:
                    for col in self.specs[t.name.upper()].columns:
                        if col.identity != "none" and not self.adapter.reseed_identity(s, n, col.name):
                            report.issues.append(Issue("warning", "identity reset is not supported here", t.name))
                            break
            log.info("cleared %s.%s: %s rows (%s)", s, n, tr.cleared, tr.clear_method)

    def _profile_batch(self, plan, rows) -> None:
        profiler = self._profilers.get(plan.name)
        if profiler is None:
            profiler = self._profilers[plan.name] = TableProfiler(plan.name, [(c.name, c.type) for c in plan.output])
        profiler.add(rows)

    def _new_connection(self) -> DatabaseAdapter:
        if self.connection_factory is not None:
            return self.connection_factory()
        adapter = create_adapter(self.adapter.profile)
        adapter.connect()
        return adapter

    def _load_with_writers(self, report: RunReport) -> None:
        """Background writer or parallel connections. A table waits only for the parent tables it refers to."""
        method = self.load_method
        count = 1 if method == "background" else self.job.parallel_connections
        adapters: list[DatabaseAdapter] = []
        try:
            for _ in range(count):
                adapters.append(self._new_connection())
        except Exception:
            for adapter in adapters:
                adapter.close()
            raise
        log.info("load method %s with %d extra connection(s)", method, count)
        pool = _WriterPool(self, report, adapters, one_per_table=method == "parallel_tables")
        in_flight: set[str] = set()  # tables with rows handed over since the last barrier
        current = None
        serial = False
        try:
            for plan, batch in self.runner.run():
                pool.check()
                if pool.stopped:
                    break
                if self.pause.is_set() and not self.cancel.is_set():
                    pool.barrier()  # hold no locks or open transaction while paused
                    in_flight.clear()
                    log.info("paused before the next %s batch; rows so far are committed", plan.name)
                    wait_while_paused(self.pause, self.cancel)
                    if not self.cancel.is_set():
                        log.info("resumed")
                if self.cancel.is_set():
                    report.status = "cancelled"
                    break
                if plan.name != current:
                    current = plan.name
                    physical = self.physical_name(plan.name).upper()
                    parents = {self._ref_names.get(fk.ref_table.upper(), fk.ref_table.upper())
                               for fk in self.specs[plan.name].foreign_keys}
                    if parents & in_flight:  # parent rows must be committed before children refer to them
                        pool.barrier()
                        in_flight.clear()
                    in_flight.add(physical)
                    serial = physical in parents  # a table referring to itself
                pool.queue.put((plan, batch))
                if serial:
                    pool.barrier()
                    in_flight.clear()
                    in_flight.add(physical)
            pool.barrier()
        finally:
            pool.shutdown()

    def _bulk_folder(self) -> Path:
        return Path(self.bulk_dir or self.base_dir / "output") / self.run_id

    def _load_bulk(self, report: RunReport) -> None:
        """Write the data, control files and a loader script. Nothing goes into the database here."""
        folder = self._bulk_folder()
        writer = BulkWriter(folder, self.adapter.db_type, self.adapter.profile,
                            self.job.batch_size * self.job.commit_interval,
                            BULK_NO_LIMIT if self.job.reject_limit is None else self.job.reject_limit)
        started = time.time()
        try:
            for plan, batch in self.runner.run():
                if self.pause.is_set() and not self.cancel.is_set():
                    log.info("paused before the next %s batch", plan.name)
                    wait_while_paused(self.pause, self.cancel)
                if self.cancel.is_set():
                    report.status = "cancelled"
                    break
                s, n = self.physical(plan.name)
                writer.write(s, n, self.specs[plan.name], plan.output, batch)
                tr = report.tables[plan.name]
                tr.inserted += len(batch)
                tr.seconds = time.time() - started
                self._profile_batch(plan, batch)
                if self.progress:
                    self.progress(plan.name, tr.inserted, 0)
        except Exception:
            writer.close()
            raise
        result = writer.finish()
        for plan_name, tr in report.tables.items():
            data_file = result.data_files.get(self.physical_name(plan_name))
            if data_file is not None:
                tr.physical = str(data_file)
        report.extra_files += [str(p) for p in result.paths]
        report.message =(f"Nothing is loaded yet: run {result.script} on a machine with the database's loader. "
                          f"The rows are in the data files.")
        if result.changed_values:
            report.issues.append(Issue("warning", f"{result.changed_values} text value(s) held line breaks or the "
                                                  f"field separator; these were replaced with spaces in the data files"))
        log.info("bulk files written to %s", folder)

    def _load(self, report: RunReport) -> None:
        method = self.load_method
        if method == "bulk":
            self._load_bulk(report)
            return
        if method != "insert":
            self._load_with_writers(report)
            return
        pending: list[tuple] = []  # batches since the last commit, for replay after a rollback
        pending_keys: list[tuple[str, list[str], list[tuple]]] = []
        batches = 0
        reject_writers: dict[str, Any] = {}
        reject_dir = self.base_dir / "logs" / self.run_id
        table_started: dict[str, float] = {}

        def commit():
            self.adapter.commit()
            for phys, cols, keys in pending_keys:
                self.registry.record_keys(self.run_id, self.connection, phys, cols, keys)
                if self.repository is not None and self.run_seq is not None:
                    try:
                        self.repository.record_keys(self.run_seq, phys, cols, keys)
                    except Exception as exc:
                        self._repository_failed(report, exc)
            pending.clear()
            pending_keys.clear()

        try:
            for plan, batch in self.runner.run():
                if self.pause.is_set() and not self.cancel.is_set():
                    commit()  # hold no locks or open transaction while paused
                    batches = 0
                    log.info("paused before the next %s batch; rows so far are committed", plan.name)
                    wait_while_paused(self.pause, self.cancel)
                    if not self.cancel.is_set():
                        log.info("resumed")
                if self.cancel.is_set():
                    report.status = "cancelled"
                    break
                tr = report.tables[plan.name]
                table_started.setdefault(plan.name, time.time())
                s, n = self.physical(plan.name)
                spec = self.specs[plan.name]
                columns = [c.name for c in plan.output]
                params = as_params(batch, columns)
                self.adapter.before_insert(s, n, columns, spec)
                try:
                    result = self.adapter.insert_batch(s, n, columns, params)
                except Exception as exc:
                    stop_if_whole_database(f"{s}.{n}", self.adapter.error_text(exc))
                    log.warning("batch on %s.%s failed (%s); retrying row by row", s, n,
                                self.adapter.error_text(exc))
                    self.adapter.rollback()
                    for ps, pn, pcols, pparams in pending:
                        self.adapter.insert_batch(ps, pn, pcols, pparams)
                    result = self.adapter.insert_rows_one_by_one(s, n, columns, params)
                finally:
                    self.adapter.after_insert(s, n, columns, spec)
                for _, message in result.rejected:
                    stop_if_whole_database(f"{s}.{n}", message)

                rejected = {i for i, _ in result.rejected}
                if result.rejected:
                    writer = reject_writers.get(plan.name)
                    if writer is None:
                        reject_dir.mkdir(parents=True, exist_ok=True)
                        path = reject_dir / f"rejects_{s}_{n}.csv".lower()
                        handle = open(path, "w", newline="", encoding="utf-8")
                        writer = (handle, csv.writer(handle))
                        writer[1].writerow(columns + ["ERROR"])
                        reject_writers[plan.name] = writer
                        tr.reject_file = str(path)
                    for i, message in result.rejected:
                        writer[1].writerow([_cell(v) for v in params[i]] + [message])
                    tr.count_rejects(message for _, message in result.rejected)
                tr.inserted += result.inserted
                tr.rejected += len(result.rejected)
                tr.seconds = time.time() - table_started[plan.name]

                good = [params[i] for i in range(len(params)) if i not in rejected]
                pending.append((s, n, columns, good))
                self._profile_batch(plan, (batch[i] for i in range(len(batch)) if i not in rejected))
                pk = spec.primary_key
                if pk and all(c in columns for c in pk):
                    idx = [columns.index(c) for c in pk]
                    pending_keys.append((f"{s}.{n}", pk, [tuple(row[i] for i in idx) for row in good]))

                if self.progress:
                    self.progress(plan.name, tr.inserted, tr.rejected)
                batches += 1
                if batches >= self.job.commit_interval:
                    commit()
                    batches = 0
                stop = reject_stop_message(self.job, plan.name, tr)
                if stop:
                    commit()
                    report.status = "failed"
                    report.message = stop
                    return
            commit()
        finally:
            for handle, _ in reject_writers.values():
                handle.close()


class _Writer(threading.Thread):
    """One extra connection taking batches from the queue. Rows go in as in Loader._load."""

    def __init__(self, pool: "_WriterPool", adapter: DatabaseAdapter, number: int) -> None:
        # named after the run's thread, so that its log lines go to that run's log
        super().__init__(name=f"{threading.current_thread().name}/writer-{number}", daemon=True)
        self.pool = pool
        self.adapter = adapter
        self.pending: list[tuple] = []  # batches since the last commit, for replay after a rollback
        self.pending_keys: list[tuple[str, list[str], list[tuple]]] = []
        self.batches = 0

    def run(self) -> None:
        pool = self.pool
        while True:
            item = pool.queue.get()
            try:
                if item is None:
                    return
                if pool.error is None and not pool.stopped:
                    try:
                        self._write(*item)
                    except Exception as exc:
                        pool.fail(exc)
            finally:
                pool.queue.task_done()

    def _write(self, plan, batch: list[dict]) -> None:
        pool, loader, adapter = self.pool, self.pool.loader, self.adapter
        s, n = loader.physical(plan.name)
        spec = loader.specs[plan.name]
        columns = [c.name for c in plan.output]
        params = as_params(batch, columns)
        table_lock = pool.lock_for(plan.name)
        if table_lock is not None:
            table_lock.acquire()
        try:
            adapter.before_insert(s, n, columns, spec)
            try:
                result = adapter.insert_batch(s, n, columns, params)
            except Exception as exc:
                stop_if_whole_database(f"{s}.{n}", adapter.error_text(exc))
                log.warning("batch on %s.%s failed (%s); retrying row by row", s, n, adapter.error_text(exc))
                adapter.rollback()
                for ps, pn, pcols, pparams in self.pending:
                    adapter.insert_batch(ps, pn, pcols, pparams)
                result = adapter.insert_rows_one_by_one(s, n, columns, params)
            finally:
                adapter.after_insert(s, n, columns, spec)
            for _, message in result.rejected:
                stop_if_whole_database(f"{s}.{n}", message)
            rejected = {i for i, _ in result.rejected}
            good = [params[i] for i in range(len(params)) if i not in rejected]
            self.pending.append((s, n, columns, good))
            pk = spec.primary_key
            if pk and all(c in columns for c in pk):
                idx = [columns.index(c) for c in pk]
                self.pending_keys.append((f"{s}.{n}", pk, [tuple(row[i] for i in idx) for row in good]))
            self.batches += 1
            if self.batches >= pool.commit_every:
                self.commit()
        finally:
            if table_lock is not None:
                table_lock.release()
        pool.record(plan, batch, params, columns, result, rejected, s, n)

    def commit(self) -> None:
        loader = self.pool.loader
        self.adapter.commit()
        with self.pool.lock:
            for phys, cols, keys in self.pending_keys:
                loader.registry.record_keys(loader.run_id, loader.connection, phys, cols, keys)
                if loader.repository is not None and loader.run_seq is not None:
                    try:
                        loader.repository.record_keys(loader.run_seq, phys, cols, keys)
                    except Exception as exc:
                        loader._repository_failed(self.pool.report, exc)
        self.pending.clear()
        self.pending_keys.clear()
        self.batches = 0


class _WriterPool:
    """Rows are generated on one thread, so the same seed gives the same rows; these writers only insert them."""

    def __init__(self, loader: "Loader", report: RunReport, adapters: list[DatabaseAdapter],
                 one_per_table: bool) -> None:
        self.loader, self.report = loader, report
        self.queue: queue.Queue = queue.Queue(maxsize=max(2, len(adapters) * 2))
        self.lock = threading.Lock()  # counts, reject files, registry and repository
        self.error: Exception | None = None
        self.stopped = False
        # A writer that held an open transaction while idle could block another one for ever (e.g. lock escalation),
        # so with more than one connection every batch is committed.
        self.commit_every = loader.job.commit_interval if len(adapters) == 1 else 1
        self._table_locks: dict[str, threading.Lock] | None = {} if one_per_table else None
        self._rejects: dict[str, Any] = {}
        self._started: dict[str, float] = {}
        self.writers = [_Writer(self, a, i) for i, a in enumerate(adapters, start=1)]
        for writer in self.writers:
            writer.start()

    def lock_for(self, table: str) -> threading.Lock | None:
        if self._table_locks is None:
            return None
        with self.lock:
            return self._table_locks.setdefault(table, threading.Lock())

    def fail(self, exc: Exception) -> None:
        with self.lock:
            if self.error is None:
                self.error = exc

    def record(self, plan, batch, params, columns, result, rejected, s, n) -> None:
        loader, report = self.loader, self.report
        with self.lock:
            tr = report.tables[plan.name]
            self._started.setdefault(plan.name, time.time())
            if result.rejected:
                writer = self._rejects.get(plan.name)
                if writer is None:
                    folder = loader.base_dir / "logs" / loader.run_id
                    folder.mkdir(parents=True, exist_ok=True)
                    path = folder / f"rejects_{s}_{n}.csv".lower()
                    handle = open(path, "w", newline="", encoding="utf-8")
                    writer = (handle, csv.writer(handle))
                    writer[1].writerow(columns + ["ERROR"])
                    self._rejects[plan.name] = writer
                    tr.reject_file = str(path)
                for i, message in result.rejected:
                    writer[1].writerow([_cell(v) for v in params[i]] + [message])
                tr.count_rejects(message for _, message in result.rejected)
            tr.inserted += result.inserted
            tr.rejected += len(result.rejected)
            tr.seconds = time.time() - self._started[plan.name]
            loader._profile_batch(plan, (batch[i] for i in range(len(batch)) if i not in rejected))
            if loader.progress:
                loader.progress(plan.name, tr.inserted, tr.rejected)
            stop = reject_stop_message(loader.job, plan.name, tr)
            if stop:
                self.stopped = True
                report.status = "failed"
                report.message = stop

    def check(self) -> None:
        if self.error is not None:
            raise self.error

    def barrier(self) -> None:
        """Wait until every batch handed over is in the database and committed."""
        self.queue.join()
        self.check()
        for writer in self.writers:  # the writers are idle now, waiting on the queue
            writer.commit()

    def shutdown(self) -> None:
        for _ in self.writers:
            self.queue.put(None)
        for writer in self.writers:
            writer.join()
        for handle, _ in self._rejects.values():
            handle.close()
        for writer in self.writers:
            try:
                writer.adapter.close()  # whatever was not committed is rolled back
            except Exception as exc:
                log.warning("closing a load connection failed: %s", exc)


def wait_while_paused(pause: threading.Event, cancel: threading.Event, poll: float = 0.2) -> None:
    """Block the worker thread while `pause` is set; Cancel ends the wait."""
    while pause.is_set() and not cancel.is_set():
        time.sleep(poll)


def purge_run(run_id: str, adapter: DatabaseAdapter, registry: RunRegistry) -> dict[str, int]:
    """Delete exactly the rows a run inserted (local run registry), children first."""
    tables = [t for c, t in registry.tables_for_run(run_id) if c == adapter.profile.name]
    removed = {}
    for table in _children_first(tables, adapter):
        s, n = table.rsplit(".", 1)
        cols, keys = registry.keys(adapter.profile.name, table, run_id)
        removed[table] = adapter.delete_keys(s, n, cols, keys) if keys else 0
        registry.forget(adapter.profile.name, table, run_id)
    return removed


def purge_repository_run(run_seq: int, adapter: DatabaseAdapter, repository) -> dict[str, int]:
    """Same as purge_run, using the keys recorded in the repository (works from any machine)."""
    tid = target_id(adapter.profile)
    removed = {}
    for table in _children_first(repository.tables_for_run(run_seq), adapter):
        s, n = table.rsplit(".", 1)
        cols, keys = repository.keys(tid, table, run_seq)
        removed[table] = adapter.delete_keys(s, n, cols, keys) if keys else 0
        repository.forget(tid, table, run_seq)
    return removed


def _children_first(tables: list[str], adapter: DatabaseAdapter) -> list[str]:
    deps: dict[str, set[str]] = {}
    for table in tables:
        s, n = table.rsplit(".", 1)
        deps[table] = {fk.ref_table.upper() for fk in adapter.get_foreign_keys(s, n)} & set(tables) - {table}
    # children first: a table goes once nothing remaining references it
    order: list[str] = []
    remaining = set(tables)
    while remaining:
        leaves = sorted(t for t in remaining if not any(t in deps[o] for o in remaining if o != t))
        if not leaves:
            leaves = sorted(remaining)
        for t in leaves:
            order.append(t)
            remaining.discard(t)
    return order


def setup_logging(base_dir: Path, level: str = "INFO") -> Path:
    from logging.handlers import RotatingFileHandler
    logs = Path(base_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "tdg.log"
    if not any(isinstance(h, RotatingFileHandler) for h in log.handlers):
        handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
        # the thread names the job (tdg-job-3) when several jobs run at once
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))
        log.addHandler(handler)
    log.setLevel(getattr(logging, level.upper(), logging.INFO))
    return path
