"""The work of each kind of job, run on the job's own thread with its own connections.

Everything a job needs is copied when it is created, so the screens can go on to set up the next job."""
from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..adapters.base import ConnectionProfile
from ..connections import AdminPolicy
from ..engine.environment import Environment
from ..engine.errors import ConfigError
from ..engine.file_run import write_files
from ..engine.flatfile import FlatFileFormat
from ..engine.generator import JobRunner
from ..engine.job import Job
from ..engine.planner import estimated_rows
from ..loader import Loader, RunReport, TableReport, existing_file_job, finish_profiles, save_job_copy, \
    wait_while_paused
from ..repository import Repository
from .job_manager import RunningJob

log = logging.getLogger("tdg")

Confirm = Callable[[list, ConnectionProfile], bool]  # (tables to clear, connection written to) -> go ahead?


@dataclass
class RunInputs:
    job: Job
    name: str
    base_dir: Path
    output_dir: Path
    specs: dict = field(default_factory=dict)
    template_name: str = ""
    repo_job: tuple | None = None
    profile: ConnectionProfile | None = None  # the job's connection, with the password from the Connect step
    target_profile: ConnectionProfile | None = None
    repository: tuple | None = None  # (RepoSettings, ConnectionProfile) when runs are recorded
    confirm: Confirm | None = None  # asked on the UI thread before anything is cleared or loaded


def where(result, table: str) -> str:
    """A table's file, or its first file and how many more."""
    paths = result.part_paths.get(table, [])
    extra = f" (+{len(paths) - 1} more)" if len(paths) > 1 else ""
    return f"{result.paths[table]}{extra}"


def database_key(profile: ConnectionProfile, table: str) -> str:
    """The same table on the same database, whichever profile name points at it."""
    return f"{profile.db_type}:{profile.host}:{profile.port}/{profile.database}:{table}".upper()


def file_key(out_dir: Path, table: str) -> str:
    return f"FILE:{Path(out_dir).resolve()}|{table}".upper()


def _repository(rj: RunningJob, prepared) -> Repository | None:
    """The repository is optional: any problem is logged and the job goes on without it."""
    if prepared is None:
        return None
    settings, profile = prepared
    try:
        repo = Repository(rj.open(profile), settings.schema, settings.prefix)
        missing = repo.missing_objects()
        if missing:
            log.warning("Repository not used: objects missing (%s). Create them in Tools > Repository.",
                        ", ".join(missing))
            return None
        return repo
    except Exception as exc:  # noqa: BLE001
        log.warning("Repository not used: %s", exc)
        return None


def _go_ahead(rj: RunningJob, inputs: RunInputs, clear: list, profile: ConnectionProfile) -> bool:
    if inputs.confirm is None or not (clear or profile.production):
        return True
    return bool(rj.ask(lambda: inputs.confirm(clear, profile)))


def _declined(job: Job) -> RunReport:
    return RunReport(run_id="-", seed=job.seed, status="cancelled", message="Not started: the confirmation was declined.")


def _running(rj: RunningJob) -> None:
    if rj.manager is not None:
        rj.manager.started_running(rj)
    else:
        rj.status = "running"


def _write(rj: RunningJob, job: Job, runner, out_dir: Path, base_dir: Path):
    def keep_going() -> bool:
        wait_while_paused(rj.pause, rj.cancel)
        return not rj.cancel.is_set()

    return write_files(job, runner, out_dir, keep_going, lambda t, n: rj.progress(t, n, 0), rj.size_progress,
                       base_dir=base_dir)


def files_work(inputs: RunInputs) -> Callable[[RunningJob], RunReport]:
    """File only mode."""
    def work(rj: RunningJob) -> RunReport:
        job, out_dir = inputs.job, Path(inputs.output_dir)
        rj.claim({file_key(out_dir, t.name) for t in job.tables})
        runner = JobRunner(job, Environment.from_job(job, inputs.base_dir), inputs.specs)
        report = RunReport(run_id=time.strftime("files-%Y%m%d%H%M%S"), seed=job.seed)
        report.job_file = save_job_copy(job, inputs.base_dir / "logs" / report.run_id)
        rj.total_rows = sum(estimated_rows(job).values())
        _running(rj)
        log.info("writing files to %s%s", out_dir, " (with SQL scripts)" if job.sql_script else "")
        if job.generate_processes > 1:
            log.info("up to %d processes generate each table that allows it", job.generate_processes)
        started = time.time()
        result = _write(rj, job, runner, out_dir, inputs.base_dir)
        for table, count in result.counts.items():
            report.tables[table] = TableReport(table, where(result, table), inserted=count,
                                               file_bytes=result.sizes.get(table, 0))
        report.extra_files = [str(p) for p in result.sql_paths]
        report.issues.extend(result.notes)
        report.profile_note = result.profile_note
        report.status = "cancelled" if result.stopped else "done"
        report.elapsed = time.time() - started
        finish_profiles(report, result.profilers, inputs.base_dir / "logs" / report.run_id)
        return report

    return work


def _loader(rj: RunningJob, inputs: RunInputs, job: Job, adapter, env, target=None, **extra) -> Loader:
    repo_job = inputs.repo_job
    loader = Loader(job, adapter, env, inputs.base_dir, template_name=inputs.template_name, confirm_clear=True,
                    policy=AdminPolicy.load(inputs.base_dir / "config" / "policy.json"), progress=rj.progress,
                    cancel=rj.cancel, pause=rj.pause, job_name=extra.pop("job_name", repo_job[0] if repo_job else ""),
                    job_version=repo_job[1] if repo_job else None, target_adapter=target, **extra)
    loader.repository = _repository(rj, inputs.repository)
    return loader


def _check(issues) -> None:
    errors = [i for i in issues if i.is_error]
    if errors:
        raise ConfigError("Validation failed:\n" + "\n".join(str(e) for e in errors))


def database_work(inputs: RunInputs, files_first: bool = False) -> Callable[[RunningJob], RunReport]:
    """A database load, or (files_first) File only mode with Load the files into the database."""
    def work(rj: RunningJob) -> RunReport:
        if inputs.profile is None:
            raise ConfigError("Not connected: connect on the Connect step first")
        job = inputs.job
        adapter = rj.open(inputs.profile)
        target = rj.open(inputs.target_profile) if inputs.target_profile is not None else None
        env = Environment.from_job(job, inputs.base_dir)
        loader = _loader(rj, inputs, job, adapter, env, target, bulk_dir=inputs.output_dir)
        _check(loader.prepare())
        written_to = loader.adapter.profile
        rj.claim({database_key(written_to, loader.physical_name(t.name)) for t in job.tables}
                 | ({file_key(inputs.output_dir, t.name) for t in job.tables} if files_first else set()))
        if not _go_ahead(rj, inputs, loader.describe_clear(), written_to):
            return _declined(job)
        rj.purge_profile = written_to
        rj.total_rows = sum(estimated_rows(job).values())
        _running(rj)
        if files_first:
            return _files_then_load(rj, loader, job, Path(inputs.output_dir), inputs.base_dir)
        return loader.run()

    return work


def _files_then_load(rj: RunningJob, loader: Loader, job: Job, out_dir: Path, base_dir: Path) -> RunReport:
    """Write the files, then load them. The files stay, whatever the load does."""
    log.info("writing files to %s, then loading them", out_dir)
    result = _write(rj, job, loader.runner, out_dir, base_dir)
    for note in result.notes:
        log.info("%s", note)
    written = [where(result, table) for table in result.counts] + [str(p) for p in result.sql_paths]
    if result.stopped:
        report = RunReport(run_id=time.strftime("files-%Y%m%d%H%M%S"), seed=job.seed, status="cancelled",
                           message="Cancelled while writing the files, so nothing was loaded.")
        report.extra_files = written
        return report
    log.info("files written: %s rows; loading them now", f"{sum(result.counts.values()):,}")
    rj.restart_progress(sum(result.counts.values()))
    loader.load_from_files(result.part_paths)
    report = loader.run()
    report.extra_files = written + report.extra_files
    report.issues.extend(result.notes)
    return report


@dataclass
class FileLoadInputs:
    table: str
    files: list
    fmt: FlatFileFormat
    mapping: dict
    settings: dict  # batch_size, commit_interval, on_error, max_errors, load_method, parallel_connections
    clear: bool = False


def existing_file_work(inputs: RunInputs, load: FileLoadInputs) -> Callable[[RunningJob], RunReport]:
    """File > Load existing file."""
    def work(rj: RunningJob) -> RunReport:
        if inputs.profile is None:
            raise ConfigError("Not connected: connect on the Connect step first")
        adapter = rj.open(inputs.profile)
        job = existing_file_job(load.table, clear=load.clear, **load.settings)
        loader = _loader(rj, inputs, job, adapter, Environment(), job_name="Load existing file")
        _check(loader.prepare_existing_file(list(load.files), load.fmt, dict(load.mapping)))
        written_to = loader.adapter.profile
        rj.claim({database_key(written_to, loader.physical_name(load.table))})
        if not _go_ahead(rj, inputs, loader.describe_clear(), written_to):
            return _declined(job)
        rj.purge_profile = written_to
        _running(rj)
        report = loader.run()
        report.seed = None  # nothing was generated
        return report

    return work


def run_inputs(state, name: str, job: Job, repository=None, confirm: Confirm | None = None) -> RunInputs:
    """UI thread: copy everything the job needs from the screens' state."""
    from .job_manager import copy_profile
    adapter = state.adapter
    target = state.target_for_job()
    return RunInputs(
        job=job, name=name, base_dir=Path(state.base_dir),
        output_dir=Path(state.output_dir or Path(state.base_dir) / "output"),
        specs=copy.deepcopy(state.all_specs()), template_name=str(state.template_path or ""),
        repo_job=state.repo_job,
        profile=copy_profile(adapter.profile) if adapter is not None and not state.offline else None,
        target_profile=copy_profile(target.profile) if target is not None else None,
        repository=repository, confirm=confirm)


def confirm_with_dialogs(parent) -> Confirm:
    """The Production and CLEAR questions, as dialogs on parent."""
    def confirm(clear: list, profile: ConnectionProfile) -> bool:
        from tkinter import messagebox, simpledialog
        if profile.production and not messagebox.askyesno(
                "Production", f"{profile.name} is tagged PRODUCTION. Load data into it?", icon="warning", parent=parent):
            return False
        if not clear:
            return True
        lines = "\n".join(f"  {t}: {rows:,} rows now  (scope {scope}, method {method})"
                          for t, rows, scope, method in clear)
        answer = simpledialog.askstring(
            "Confirm clearing", "These tables will be cleared before loading. TRUNCATE cannot be undone.\n\n"
            f"{lines}\n\nType CLEAR to continue:", parent=parent)
        return (answer or "").strip() == "CLEAR"

    return confirm
