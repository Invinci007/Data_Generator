"""Entry point (python -m tdg). Prerequisite check, connection tools, preview, file output and database loads.
The Tkinter UI (roadmap step 3) will start when no command-line action is given."""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

from .paths import base_dir

BASE_DIR = base_dir()


def _print_issues(issues) -> None:
    from .explain import log_error, short_advice
    for issue in issues:
        print(issue)
        if issue.is_error:
            log_error("Validation", str(issue))
            advice = short_advice(str(issue))
            if advice:
                print(f"    {advice}")


def _report_failure(args, error: BaseException, details: str = "") -> None:
    """A failure on the command line: everything the UI would show, also written to logs/tdg.log."""
    from .explain import describe, log_error
    from .loader import setup_logging
    try:
        setup_logging(args.base_dir)
        log_error("Command line", error, details)
    except OSError:
        pass  # the message below still reaches the user
    print(f"ERROR: {describe(error)}", file=sys.stderr)


def _profile(args, name: str | None):
    from .connections import load_profiles, resolve_password
    from .engine.errors import ConfigError
    name = name or args.connection
    if not name:
        raise ConfigError("No connection: use --connection NAME (profiles live in config/connections.json)")
    profiles = load_profiles(args.connections_file)
    if name not in profiles:
        raise ConfigError(f"Connection profile {name!r} not found in {args.connections_file} "
                          f"(available: {', '.join(profiles) or 'none'})")
    profile = profiles[name]
    profile.password = resolve_password(profile)
    return profile


def _adapter(args, name: str | None = None):
    from .adapters import create_adapter
    adapter = create_adapter(_profile(args, name))
    adapter.connect()
    return adapter


def cmd_check(args) -> int:
    from .prereq import format_report, run_checks
    results = run_checks(args.base_dir)
    print(format_report(results))
    python_ok = all(r.ok or r.status == "warning" for r in results if r.name.startswith("Python"))
    return 0 if python_ok else 1


def cmd_describe(args) -> int:
    adapter = _adapter(args)
    try:
        spec = adapter.get_table_spec(args.describe)
        print(json.dumps({"name": spec.name, "schema": spec.to_dict()}, indent=2, default=str))
    finally:
        adapter.close()
    return 0


def _repo_settings(args):
    """--repository NAME picks one of config/repositories.json; without it the active one; 'none' switches it off."""
    from .engine.errors import ConfigError
    from .repository import RepoSettings, RepoStore
    name = (args.repository or "").strip()
    if name.lower() == "none":
        return RepoSettings()
    if name and name not in RepoStore(args.base_dir).items:
        known = ", ".join(RepoStore(args.base_dir).names()) or "none set up yet (UI: Tools > Repository)"
        raise ConfigError(f"No repository named {name!r}. Known: {known}")
    return RepoSettings.load(args.base_dir, name or None)


def _repository(args):
    """The chosen repository (its own connection; any database), or None when none is active."""
    from .connections import resolve_password
    from .repository import open_repository
    settings = _repo_settings(args)
    if not settings.enabled:
        return None
    return open_repository(settings, args.base_dir, resolve_password)


def cmd_repository_ddl(args) -> int:
    from .repository import ddl_script
    settings = _repo_settings(args)
    print(ddl_script(args.repository_ddl.lower(), settings.schema or "<SCHEMA>", settings.prefix))
    return 0


def cmd_create_repository(args) -> int:
    from .repository import RepoSettings, open_repository
    from .connections import resolve_password
    from .engine.errors import ConfigError
    settings = _repo_settings(args)
    if not settings.configured:
        raise ConfigError("No repository chosen: set one up in the UI (Tools > Repository) and make it active, "
                          "or name it with --repository NAME")
    repo = open_repository(settings, args.base_dir, resolve_password)
    try:
        created = repo.create()
        print(f"Repository {settings.name}: " + ("created " + ", ".join(created) if created
                                                  else "all repository objects already exist."))
        print(f"Settings: {RepoSettings.path(args.base_dir)}")
    finally:
        repo.a.close()
    return 0


def cmd_runs(args) -> int:
    from .run_registry import RunRegistry
    registry = RunRegistry(args.base_dir / "logs" / "run_registry.sqlite")
    print("Local runs:")
    for run_id, started, finished, connection, template, status in registry.runs():
        print(f"  {run_id}  {status:<9} {connection:<20} {started} -> {finished or '-'}  {template or ''}")
    repo = _repository(args)
    if repo is not None:
        print("Repository runs (all machines):")
        try:
            for r in repo.runs(limit=50):
                print(f"  #{r['RUN_SEQ']:<6} {r['STATUS']:<9} {r['JOB_NAME'] or '-':<30} {r['MACHINE']}/{r['OS_USER']}"
                      f"  ins {r['ROWS_INSERTED'] or 0:,} rej {r['ROWS_REJECTED'] or 0:,}  {r['STARTED']}"
                      + (f"  ERROR: {r['ERROR_MESSAGE']}" if r['ERROR_MESSAGE'] else ""))
        finally:
            repo.a.close()
    return 0


def cmd_purge(args) -> int:
    from .loader import purge_repository_run, purge_run
    from .run_registry import RunRegistry
    registry = RunRegistry(args.base_dir / "logs" / "run_registry.sqlite")
    adapter = _adapter(args)
    try:
        if args.purge.lstrip("#").isdigit():  # repository run number
            repo = _repository(args)
            if repo is None:
                print("Run numbers belong to a repository, and none is active: make one active in the UI "
                      "(Tools > Active repository) or add --repository NAME")
                return 1
            try:
                removed = purge_repository_run(int(args.purge.lstrip("#")), adapter, repo)
            finally:
                repo.a.close()
        else:
            removed = purge_run(args.purge, adapter, registry)
    finally:
        adapter.close()
    for table, n in removed.items():
        print(f"{table}: {n:,} rows deleted")
    if not removed:
        print(f"Run {args.purge} has no recorded rows on {adapter.profile.name}")
    return 0


def _write_files(args, job, env, specs) -> int:
    from .engine.file_run import write_files
    from .engine.generator import JobRunner
    from .engine.job import format_size
    from .engine.profiler import write_profile_csv
    runner = JobRunner(job, env, specs)
    if args.preview:
        return _show_preview(runner.preview(args.preview), runner.issues)
    out_dir = Path(args.out or BASE_DIR / "output")
    started = time.time()
    from .loader import save_job_copy
    save_job_copy(job, out_dir)  # the exact job (with seed) next to the files, for re-use
    result = write_files(job, runner, out_dir, base_dir=args.base_dir)
    _print_issues(i for i in runner.issues if not i.is_error)
    _print_issues(result.notes)
    elapsed = time.time() - started
    for table, count in result.counts.items():
        stats = runner.stats.get(table, {})
        extra = ", ".join(f"{k}={v}" for k, v in sorted(stats.items()))
        files = len(result.part_paths.get(table, []))
        more = f" (+{files - 1} more files)" if files > 1 else ""
        print(f"{table}: {count:,} rows, {format_size(result.sizes.get(table, 0))} -> {result.paths[table]}{more}"
              + (f"  ({extra})" if extra else ""))
    for path in result.sql_paths:
        print(f"SQL script: {path}")
    profile_path = out_dir / "data_profile.csv"
    write_profile_csv(profile_path, [p.result() for p in result.profilers.values()])
    print(f"Data profile: {profile_path}")
    if result.profile_note:
        print(result.profile_note)
    total = sum(result.counts.values())
    print(f"Done: {total:,} rows in {elapsed:.1f}s ({total / elapsed if elapsed else total:,.0f} rows/s)")
    return 0


def _show_preview(preview, issues) -> int:
    _print_issues(issues)
    for table, rows in preview.items():
        print(f"\n== {table} ({len(rows)} rows) ==")
        for row in rows:
            print(row)
    return 0


def _load_database(args, job, env, files_first: bool = False) -> int:
    """files_first: File only mode with load_after. Write the files, then insert what they hold."""
    from .connections import AdminPolicy
    from .explain import describe
    from .loader import Loader, setup_logging
    log_file = setup_logging(args.base_dir)
    if args.repository:
        _repo_settings(args)  # a mistyped --repository NAME stops here instead of silently not recording
    adapter = _adapter(args, job.connection_profile)
    print(f"Connected: {adapter.server_version()}")
    repo = None
    target = None
    try:
        target_name = job.target.get("connection") if job.target else None
        if target_name and target_name != adapter.profile.name:
            target = _adapter(args, target_name)
            print(f"Target: {target.server_version()}")
        try:
            repo = _repository(args)
            if repo is not None:
                missing = repo.missing_objects()
                if missing:
                    print(f"Repository is missing {', '.join(missing)}; run with --create-repository. "
                          f"Continuing without it.")
                    repo.a.close()
                    repo = None
        except Exception as exc:  # the repository is optional
            print(f"Repository not available ({exc}); continuing without it.")
            repo = None
        loader = Loader(job, adapter, env, args.base_dir, template_name=str(args.template),
                        confirm_clear=args.confirm_clear,
                        policy=AdminPolicy.load(args.base_dir / "config" / "policy.json"),
                        progress=lambda t, ins, rej: print(f"\r{t}: {ins:,} inserted, {rej:,} rejected", end=""),
                        repository=repo, target_adapter=target)
        issues = loader.prepare()
        _print_issues(issues)
        if any(i.is_error for i in issues):
            print("\nValidation failed; nothing was written to the database.")
            return 1
        if args.preview:
            return _show_preview(loader.runner.preview(args.preview), [])
        for table, rows, scope, method in loader.describe_clear():
            print(f"Will clear {table}: {rows:,} rows now (scope {scope}, method {method})")
        if files_first:
            from .engine.file_run import write_files
            out_dir = Path(args.out or BASE_DIR / "output")
            result = write_files(job, loader.runner, out_dir, base_dir=args.base_dir)
            _print_issues(result.notes)
            print(f"Files written to {out_dir}: {sum(result.counts.values()):,} rows. Loading them now.")
            loader.load_from_files(result.part_paths)
        report = loader.run()
        print()
        for tr in report.tables.values():
            cleared = f", cleared {tr.cleared:,} ({tr.clear_method})" if tr.clear_method else ""
            rejects = f" -> {tr.reject_file}" if tr.reject_file else ""
            print(f"{tr.physical}: {tr.inserted:,} inserted, {tr.rejected:,} rejected{cleared}{rejects}")
        for path in report.extra_files:
            print(f"Written: {path}")
        repo_note = f", repository run #{report.run_seq}" if report.run_seq is not None else ""
        print(f"Run {report.run_id}{repo_note}: {report.status} in {report.elapsed:.1f}s. "
              f"Log: {report.log_file or log_file}")
        _print_issues(i for i in report.issues if i not in issues)
        if report.message:
            print(describe(report.message) if report.status == "failed" else report.message)
        if report.status != "done":
            print(f"Committed rows stay in place; remove them with: python -m tdg --purge {report.run_id} "
                  f"--connection {loader.adapter.profile.name}")
        return 0 if report.status == "done" else 1
    finally:
        if repo is not None:
            repo.a.close()
        if target is not None:
            target.close()
        adapter.close()


def cmd_template(args) -> int:
    from .engine.environment import Environment
    from .engine.generator import specs_from_job
    from .engine.job import Job

    job = Job.load(args.template)
    if args.rows_override is not None:
        for t in job.tables:
            if t.rows is not None:
                t.rows = args.rows_override
    for mapping in args.schema_map or []:
        src, _, dst = mapping.partition("=")
        job.schema_map[src.strip()] = dst.strip()
    if args.connection:
        job.connection_profile = args.connection
    env = Environment.from_job(job, args.base_dir)

    if job.load_mode == "file" and job.load_after and job.connection_profile and not args.preview:
        return _load_database(args, job.for_load_after(), env, files_first=True)
    if args.out or job.load_mode == "file" or (args.preview and not job.connection_profile):
        specs = specs_from_job(job)
        missing = [t.name for t in job.tables if t.name.upper() not in specs]
        if missing and job.connection_profile:
            adapter = _adapter(args, job.connection_profile)  # read metadata only
            try:
                for name in missing:
                    specs[name.upper()] = adapter.get_table_spec(name)
            finally:
                adapter.close()
        return _write_files(args, job, env, specs)
    if job.connection_profile:
        return _load_database(args, job, env)
    print("No connection profile in the template: add --connection NAME, or --out DIR for file output.")
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tdg", description="Synthetic test data generator")
    parser.add_argument("--check", action="store_true", help="check Python, database drivers/clients and files")
    parser.add_argument("--template", type=Path, help="JSON job template")
    parser.add_argument("--connection", help="connection profile name (config/connections.json)")
    parser.add_argument("--connections-file", type=Path, default=BASE_DIR / "config" / "connections.json")
    parser.add_argument("--out", type=Path, help="write CSV files to this folder instead of loading")
    parser.add_argument("--preview", type=int, metavar="N", help="print N sample rows per table and stop")
    parser.add_argument("--rows-override", type=int, help="replace 'rows' on every table")
    parser.add_argument("--schema-map", action="append", metavar="FROM=TO", help="rename a schema (repeatable)")
    parser.add_argument("--confirm-clear", action="store_true", help="allow clearing tables marked in the template")
    parser.add_argument("--test-connection", metavar="NAME", help="connect with a profile and print the version")
    parser.add_argument("--describe", metavar="TABLE", help="print a table's metadata as a template 'schema' block")
    parser.add_argument("--list-runs", action="store_true", help="list recent runs from the run registry")
    parser.add_argument("--purge", metavar="RUN_ID", help="delete the rows a run inserted (run id, or repository "
                                                          "run number such as 42)")
    parser.add_argument("--repository-ddl", metavar="DB_TYPE", choices=("oracle", "db2", "sqlserver"),
                        help="print the CREATE statements for the repository tables")
    parser.add_argument("--create-repository", action="store_true",
                        help="create the missing repository tables in the repository database "
                             "(set it up first in the UI: Tools > Repository; it writes config/repositories.json)")
    parser.add_argument("--repository", metavar="NAME",
                        help="which saved repository to use for this command (default: the active one; "
                             "'none' = do not record the run)")
    parser.add_argument("--base-dir", type=Path, default=BASE_DIR, help="folder with config/ and dictionaries/")
    parser.add_argument("--oracle-probe", action="store_true", help=argparse.SUPPRESS)  # internal, see oracle.py
    args = parser.parse_args(argv)

    if args.oracle_probe:
        from .adapters.oracle import run_probe
        return run_probe()

    from .engine.errors import TdgError
    try:
        if args.check:
            return cmd_check(args)
        if args.repository_ddl:
            return cmd_repository_ddl(args)
        if args.create_repository:
            return cmd_create_repository(args)
        if args.test_connection:
            adapter = _adapter(args, args.test_connection)
            print(f"OK: {adapter.server_version()}")
            adapter.close()
            return 0
        if args.describe:
            return cmd_describe(args)
        if args.list_runs:
            return cmd_runs(args)
        if args.purge:
            return cmd_purge(args)
        if args.template:
            return cmd_template(args)
    except TdgError as exc:
        _report_failure(args, exc)
        return 1
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # a database driver's error, a locked file...: no raw traceback for the user
        _report_failure(args, exc, traceback.format_exc())
        return 1
    try:
        from .ui.main_window import launch  # roadmap step 3
    except ImportError:
        parser.print_help()
        print("\nThe desktop UI is not built yet; use the options above.")
        return 0
    return launch()


if __name__ == "__main__":
    raise SystemExit(main())
