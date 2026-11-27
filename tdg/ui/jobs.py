"""Saved jobs: default file names and the list shown at startup (plain logic, no tkinter)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..engine.errors import TdgError
from ..engine.job import Job
from ..engine.planner import estimated_rows

_UNSAFE = re.compile(r"[^A-Za-z0-9]+")
MAX_NAME = 150
MAX_RUN_COPIES = 30
MAX_RECENT = 10


def jobs_dir(base_dir: Path) -> Path:
    return Path(base_dir) / "jobs"


def _clean(text) -> str:
    return _UNSAFE.sub("_", str(text)).strip("_")


def _mapped(name: str, schema_map: dict) -> str:
    schema, _, table = name.rpartition(".")
    for src, dst in (schema_map or {}).items():
        if schema and src.upper() == schema.upper():
            return f"{dst}.{table}"
    return name


def total_rows(template: dict) -> int:
    """Rows the job will generate (children-per-parent tables estimated at their maximum)."""
    try:
        return sum(estimated_rows(Job.from_dict(template)).values())
    except TdgError:
        return sum(int(t.get("rows") or 0) for t in template.get("tables", []))


def suggest_job_name(template: dict, database: str | None = None, rows: int | None = None) -> str:
    """database_schema_table_seed_rows.json, e.g. ORCLPDB1_ARAVIND_CUSTOMERS_750705974_1000.json.
    With several tables the first one is named and the count of the others is added (CUSTOMERS_plus2)."""
    tables = [_mapped(t["name"], template.get("schema_map")) for t in template.get("tables", [])]
    if tables:
        schema, _, table = tables[0].rpartition(".")
        if len(tables) > 1:
            table = f"{table}_plus{len(tables) - 1}"
    else:
        schema, table = "", "no_tables"
    db = database or template.get("connection_profile") or "offline"
    rows = total_rows(template) if rows is None else rows
    parts = [_clean(p) for p in (db, schema, table, template.get("seed", ""), rows)]
    name = "_".join(p for p in parts if p)[:MAX_NAME].rstrip("_")
    return f"{name or 'job'}.json"


@dataclass
class SavedJob:
    path: Path
    source: str  # Saved, Recent, Run <id>, Example
    tables: str = ""
    seed: str = ""
    rows: int = 0
    modified: datetime | None = None
    error: str = ""

    @property
    def name(self) -> str:
        return self.path.name if self.source != "Run copy" else f"{self.path.parent.name}/{self.path.name}"


def describe(path: Path, source: str) -> SavedJob:
    item = SavedJob(path=path, source=source)
    try:
        item.modified = datetime.fromtimestamp(path.stat().st_mtime)
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        names = [t.get("name", "?") for t in data.get("tables", [])]
        item.tables = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
        item.seed = str(data.get("seed", ""))
        item.rows = total_rows(data)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        item.error = str(exc)
    return item


def list_saved_jobs(base_dir: Path, recent: list[str] | None = None, include_runs: bool = True,
                    include_examples: bool = True) -> list[SavedJob]:
    """Saved jobs (jobs/), recently opened files, job copies of past runs (logs/<run>/job.json), examples.
    Each file is listed once; newest first within the list."""
    base_dir = Path(base_dir)
    found: dict[Path, SavedJob] = {}

    def add(path: Path, source: str) -> None:
        try:
            key = path.resolve()
        except OSError:
            return
        if key not in found and path.is_file():
            found[key] = describe(path, source)

    folder = jobs_dir(base_dir)
    if folder.is_dir():
        for p in folder.glob("*.json"):
            add(p, "Saved")
    for p in recent or []:
        add(Path(p), "Recent")
    if include_runs:
        runs = sorted((base_dir / "logs").glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in runs[:MAX_RUN_COPIES]:
            add(p, "Run copy")
    if include_examples:
        for p in sorted((base_dir / "examples").glob("*.json")):
            add(p, "Example")
    order = {"Saved": 0, "Recent": 1, "Run copy": 2, "Example": 3}
    return sorted(found.values(), key=lambda j: (order[j.source], -(j.modified.timestamp() if j.modified else 0)))


def remember_recent(ui: dict, path: Path) -> None:
    recent = [p for p in ui.get("recent_templates", []) if Path(p) != Path(path)]
    ui["recent_templates"] = [str(path)] + recent[:MAX_RECENT - 1]
