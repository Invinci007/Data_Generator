"""'File only' run: delimited files in the job's format, optional SQL scripts, and the data profile of the rows."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .errors import ConfigError, Issue, TdgError
from .file_writer import CsvWriter
from .flatfile import FlatFileFormat
from .generator import JobRunner
from .job import Job, format_size
from .parallel import generate_tables, parallel_plan
from .profiler import TableProfiler
from .sql_script import SqlScriptWriter


PROGRESS_STEP = 1024 ** 2  # bytes between progress reports for a file size
SIZE_SAMPLE_ROWS = 200  # rows generated to estimate how many a file size needs
SIZE_MARGIN = 0.9  # an estimate: refuse only when a column clearly cannot last


@dataclass
class FileRun:
    counts: dict[str, int] = field(default_factory=dict)
    paths: dict[str, Path] = field(default_factory=dict)  # the first file of each table
    part_paths: dict[str, list[Path]] = field(default_factory=dict)  # every file of each table, in order
    sizes: dict[str, int] = field(default_factory=dict)  # bytes per table, across its files
    sql_paths: list[Path] = field(default_factory=list)
    profilers: dict[str, TableProfiler] = field(default_factory=dict)
    stopped: bool = False
    parallel_tables: list[str] = field(default_factory=list)
    notes: list[Issue] = field(default_factory=list)  # tables that stayed on one process, and why
    profile_note: str = ""


def sql_writer_for(job: Job, out_dir: Path) -> SqlScriptWriter | None:
    script = job.sql_script
    if not script or not (script.get("ddl", True) or script.get("dml", True)):
        return None
    return SqlScriptWriter(out_dir, script.get("dialect") or "oracle", bool(script.get("ddl", True)),
                           bool(script.get("dml", True)), script.get("schema") or "",
                           int(script.get("commit_every") or 1000))


def file_size_issues(job: Job, runner: JobRunner, out_dir: Path) -> list[Issue]:
    """Before a long run: will every column last for the rows this file size needs? Sample rows give the row size."""
    sized = {t.name.upper(): t for t in job.tables if t.file_size}
    if not sized:
        return []
    try:
        sample = runner.preview(SIZE_SAMPLE_ROWS)
    except TdgError:
        return []  # the same problem is reported by the preview itself or when the run starts
    issues = []
    writer = CsvWriter(out_dir, FlatFileFormat.from_options(job.file_format))
    for key, table in sized.items():
        plan, rows = runner.plans.get(key), sample.get(key)
        if plan is None or not rows:
            continue
        columns = [c.name for c in plan.output]
        average = sum(writer.row_bytes(columns, row) for row in rows) / len(rows)
        needed = int(max(table.size_bytes - writer.header_bytes(columns), 0) / average) + 1
        for cp in plan.order:
            limits = [p.row_limit() for p in [cp.policy] + [alt for _, alt in cp.rules]]
            if cp.unique:
                limits.append(cp.policy.value_space())
            known = [limit for limit in limits if limit is not None]
            if known and min(known) < needed * SIZE_MARGIN:
                limit = min(known)
                issues.append(Issue(
                    "error", f"can make only {limit:,} values, but {table.file_size} needs about {needed:,} rows. "
                             f"That limit fills about {format_size(int(limit * average))}. Choose a smaller file "
                             f"size, or give this column more room: a wider {{{{SEQ}}}}, or letters as well as "
                             f"digits such as [A-Z0-9]{{5}}.", table.name, cp.column.name))
    return issues


def average_row_bytes(job: Job, runner: JobRunner, out_dir: Path) -> dict[str, float]:
    """The size of a row per table, from a few generated rows."""
    try:
        sample = runner.preview(SIZE_SAMPLE_ROWS)
    except TdgError:
        return {}  # the same problem is reported when the run starts
    writer = CsvWriter(out_dir, FlatFileFormat.from_options(job.file_format))
    averages = {}
    for key, rows in sample.items():
        plan = runner.plans.get(key)
        if plan is not None and rows:
            columns = [c.name for c in plan.output]
            averages[key] = max(sum(writer.row_bytes(columns, row) for row in rows) / len(rows), 1.0)
    return averages


def write_files(job: Job, runner: JobRunner, out_dir: Path, keep_going: Callable[[], bool] | None = None,
                progress: Callable[[str, int], None] | None = None,
                size_progress: Callable[[int, int], None] | None = None, base_dir: Path | None = None) -> FileRun:
    """keep_going is asked before each batch; False stops the run with what was written so far.
    A table with a file size is generated until its file reaches that size: the last row crosses the target, so the
    file ends just over it. size_progress gets (bytes so far, total target bytes) for those tables.
    base_dir: where the worker processes find config/ and dictionaries/; without it everything runs on one process."""
    out_dir = Path(out_dir)
    result = FileRun()
    problems = [i for i in file_size_issues(job, runner, out_dir) if i.is_error]
    if problems:  # found now, not after minutes of writing
        raise ConfigError("\n\n".join(str(i) for i in problems))
    sql = sql_writer_for(job, out_dir)
    targets = {t.name.upper(): t.size_bytes for t in job.tables if t.file_size}
    total_target = sum(targets.values())
    sizes: dict[str, int] = {}
    runner.plan()
    parallel, result.notes = parallel_plan(job, runner) if base_dir is not None else ([], [])
    averages = average_row_bytes(job, runner, out_dir) if parallel and (targets or job.split_bytes) else {}
    try:
        with CsvWriter(out_dir, FlatFileFormat.from_options(job.file_format), job.split_rows,
                       job.split_bytes) as writer:
            def stop_after(plan, row: dict) -> bool:
                target = targets.get(plan.name)
                if target is None:
                    return False
                columns = [c.name for c in plan.output]
                if plan.name not in sizes:
                    sizes[plan.name] = writer.header_bytes(columns)
                sizes[plan.name] += writer.row_bytes(columns, row)
                reached = sizes[plan.name] >= target
                if size_progress is not None:
                    done = sum(min(sizes[k], targets[k]) for k in sizes)
                    if reached or done >= reported[0] + PROGRESS_STEP:  # not for each row
                        reported[0] = done
                        size_progress(done, total_target)
                return reached

            reported = [0]
            for plan, batch in runner.run(stop_after=stop_after if targets else None, skip=set(parallel)):
                if keep_going is not None and not keep_going():
                    result.stopped = True
                    break
                writer.write(plan.name, [c.name for c in plan.output], batch)
                if sql is not None:
                    sql.write(plan.name, plan.spec, plan.output, batch)
                profiler = result.profilers.get(plan.name)
                if profiler is None:
                    profiler = TableProfiler(plan.name, [(c.name, c.type) for c in plan.output])
                    result.profilers[plan.name] = profiler
                profiler.add(batch)
                if progress is not None:
                    progress(plan.name, writer.counts[plan.name])
            result.counts = dict(writer.counts)
            result.part_paths = {table: list(paths) for table, paths in writer.paths.items()}
            result.paths = {table: paths[0] for table, paths in writer.paths.items()}
        if parallel and not result.stopped:
            def report_size(table: str, written: int) -> None:
                if table in targets:
                    sizes[table] = written
                    if size_progress is not None:
                        size_progress(sum(min(sizes[k], targets[k]) for k in sizes), total_target)

            generate_tables(job, runner, parallel, out_dir, base_dir, result, sql, averages, keep_going, progress,
                            report_size)
        if result.parallel_tables:
            result.profile_note = (f"{', '.join(result.parallel_tables)}: generated in parallel, so these figures come "
                                   f"from a sample of each chunk and not from every row.")
        result.sizes = {table: sum(path.stat().st_size for path in paths)  # files are closed now
                        for table, paths in result.part_paths.items()}
    finally:
        if sql is not None:
            sql.close()
            result.sql_paths = list(sql.paths)
    return result
