"""Run registry (local SQLite): run IDs, keys inserted per table, reserved key ranges.
Enables 'Purge run' and the 'Only TDG rows' clear scope."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, started TEXT, finished TEXT, connection TEXT, template TEXT, status TEXT,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS run_keys (
    run_id TEXT, connection TEXT, table_name TEXT, key_columns TEXT, key_value TEXT
);
CREATE INDEX IF NOT EXISTS ix_run_keys ON run_keys (connection, table_name, run_id);
CREATE TABLE IF NOT EXISTS key_ranges (
    run_id TEXT, connection TEXT, table_name TEXT, column_name TEXT, start_value TEXT
);
"""


def _encode(value):
    if isinstance(value, (datetime,)):
        return value.isoformat()
    return str(value) if not isinstance(value, (int, float, str, type(None))) else value


class RunRegistry:
    def __init__(self, path: Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # The UI creates the registry on one thread and uses it from the worker thread (never concurrently). Each run
        # has its own registry; when several run at once, a write waits up to 30 seconds for another one's write.
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def start_run(self, connection: str, template: str) -> str:
        run_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.db.execute("INSERT INTO runs (run_id, started, connection, template, status) VALUES (?, ?, ?, ?, ?)",
                        (run_id, datetime.now().isoformat(timespec="seconds"), connection, template, "running"))
        self.db.commit()
        return run_id

    def finish_run(self, run_id: str, status: str, summary: dict) -> None:
        self.db.execute("UPDATE runs SET finished = ?, status = ?, summary = ? WHERE run_id = ?",
                        (datetime.now().isoformat(timespec="seconds"), status, json.dumps(summary, default=str),
                         run_id))
        self.db.commit()

    def record_keys(self, run_id: str, connection: str, table: str, key_columns: list[str], keys: list[tuple]) -> None:
        cols = json.dumps(key_columns)
        self.db.executemany(
            "INSERT INTO run_keys (run_id, connection, table_name, key_columns, key_value) VALUES (?, ?, ?, ?, ?)",
            [(run_id, connection, table.upper(), cols, json.dumps([_encode(v) for v in key])) for key in keys])
        self.db.commit()

    def record_key_range(self, run_id: str, connection: str, table: str, column: str, start) -> None:
        self.db.execute("INSERT INTO key_ranges VALUES (?, ?, ?, ?, ?)",
                        (run_id, connection, table.upper(), column.upper(), str(start)))
        self.db.commit()

    def keys(self, connection: str, table: str, run_id: str | None = None) -> tuple[list[str], list[tuple]]:
        sql = "SELECT key_columns, key_value FROM run_keys WHERE connection = ? AND table_name = ?"
        params: list = [connection, table.upper()]
        if run_id:
            sql += " AND run_id = ?"
            params.append(run_id)
        rows = self.db.execute(sql, params).fetchall()
        if not rows:
            return [], []
        return json.loads(rows[0][0]), [tuple(json.loads(v)) for _, v in rows]

    def forget(self, connection: str, table: str, run_id: str | None = None) -> None:
        sql = "DELETE FROM run_keys WHERE connection = ? AND table_name = ?"
        params: list = [connection, table.upper()]
        if run_id:
            sql += " AND run_id = ?"
            params.append(run_id)
        self.db.execute(sql, params)
        self.db.commit()

    def tables_for_run(self, run_id: str) -> list[tuple[str, str]]:
        return self.db.execute("SELECT DISTINCT connection, table_name FROM run_keys WHERE run_id = ?",
                               (run_id,)).fetchall()

    def run_details(self, template: str | None = None, limit: int = 300) -> list[dict]:
        """Runs with their summary (status, rows per table, log file), newest first; optionally for one job file."""
        sql = "SELECT run_id, started, finished, connection, template, status, summary FROM runs"
        params: list = []
        if template:
            sql += " WHERE template = ?"
            params.append(template)
        sql += " ORDER BY started DESC LIMIT ?"
        params.append(limit)
        out = []
        for run_id, started, finished, connection, tmpl, status, summary in self.db.execute(sql, params).fetchall():
            try:
                data = json.loads(summary) if summary else {}
            except ValueError:
                data = {}
            tables = data.get("tables") or {}
            out.append({"run_id": run_id, "started": started, "finished": finished, "connection": connection,
                        "template": tmpl, "status": status, "message": data.get("message", ""),
                        "inserted": sum(int(t.get("inserted") or 0) for t in tables.values()),
                        "rejected": sum(int(t.get("rejected") or 0) for t in tables.values()),
                        "log_file": data.get("log_file", ""), "job_file": data.get("job_file", ""),
                        "seed": data.get("seed"), "run_seq": data.get("run_seq")})
        return out

    def runs(self, limit: int = 50) -> list[tuple]:
        return self.db.execute("SELECT run_id, started, finished, connection, template, status FROM runs "
                               "ORDER BY started DESC LIMIT ?", (limit,)).fetchall()
