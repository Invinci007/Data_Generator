"""Running several jobs at once: each on its own thread with its own connections, log and progress.

Nothing here touches Tkinter. `post` hands a function to the UI thread (UiQueue.post in the application), so the
screens read a job's figures by polling it, and a job asks the user something through RunningJob.ask."""
from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from collections import deque
from typing import Any, Callable

from ..adapters import create_adapter
from ..adapters.base import ConnectionProfile, DatabaseAdapter
from ..engine.errors import ConfigError
from ..explain import log_error, scrub

log = logging.getLogger("tdg")

ACTIVE = ("waiting", "checking", "running")
LOG_LINES = 2000


def copy_profile(profile: ConnectionProfile) -> ConnectionProfile:
    """A job's own copy, with the password typed on the Connect step. The password is never written anywhere."""
    copy = type(profile).from_dict(profile.name, profile.to_dict())
    copy.password = profile.password
    return copy


def same_family(thread_name: str, root: str) -> bool:
    """A job's thread, or a thread it started (named '<job thread>/...')."""
    return thread_name == root or thread_name.startswith(root + "/")


class RunningJob:
    def __init__(self, name: str, kind: str, work: Callable[["RunningJob"], Any]) -> None:
        self.number = 0  # given by the manager
        self.name, self.kind, self.work = name, kind, work
        self.status = "waiting"
        self.message = ""
        self.cancel = threading.Event()
        self.pause = threading.Event()
        self.report = None
        self.error: BaseException | None = None
        self.details = ""
        self.lock = threading.Lock()
        self.tables: dict[str, list[int]] = {}  # table -> [inserted, rejected]
        self.total_rows = 0  # estimated, for the progress bar; 0 = not known
        self.size_done = self.size_total = 0  # bytes, when a file size decides the end
        self.started: float | None = None
        self.finished: float | None = None
        self.log: deque[str] = deque(maxlen=LOG_LINES)
        self.log_total = 0  # lines ever logged, so a screen can show only the new ones
        self.claims: set[str] = set()
        self.purge_profile: ConnectionProfile | None = None  # where Purge this run removes the rows
        self.connections: list = []
        self.on_finished: list[Callable[["RunningJob"], None]] = []  # called on the UI thread
        self.manager: "JobManager | None" = None

    # --- figures, read by the screens ---------------------------------------------------------------------------

    @property
    def thread_name(self) -> str:
        return f"tdg-job-{self.number}"

    @property
    def active(self) -> bool:
        return self.status in ACTIVE

    def progress(self, table: str, inserted: int, rejected: int) -> None:
        with self.lock:
            self.tables[table] = [inserted, rejected]

    def size_progress(self, done: int, total: int) -> None:
        self.size_done, self.size_total = done, total

    def restart_progress(self, total_rows: int) -> None:
        """A second phase, e.g. loading the files just written: count again from zero."""
        with self.lock:
            self.tables = {}
            self.total_rows, self.size_done, self.size_total = total_rows, 0, 0
            self.started = time.time()

    def figures(self) -> tuple[dict[str, list[int]], int, int]:
        with self.lock:
            tables = {k: list(v) for k, v in self.tables.items()}
        return tables, sum(v[0] for v in tables.values()), sum(v[1] for v in tables.values())

    @property
    def elapsed(self) -> float:
        if self.started is None:
            return 0.0
        return (self.finished or time.time()) - self.started

    def fraction(self) -> float | None:
        if self.size_total:
            return min(1.0, self.size_done / self.size_total)
        if self.total_rows:
            _, rows, rejected = self.figures()
            return min(1.0, (rows + rejected) / self.total_rows)
        return None

    def status_text(self) -> str:
        if self.status == "running" and self.pause.is_set():
            return "paused"
        if self.status == "running" and self.cancel.is_set():
            return "cancelling"
        return self.status

    # --- used by the job's own thread ---------------------------------------------------------------------------

    def open(self, profile: ConnectionProfile) -> DatabaseAdapter:
        """A connection of this job's own. It is closed when the job ends."""
        adapter = create_adapter(copy_profile(profile))
        adapter.connect()
        self.connections.append(adapter)
        return adapter

    def claim(self, keys: set[str]) -> None:
        """Tables this job writes or clears. Refused when another running job holds one of them."""
        if self.manager is not None:
            self.manager.claim(self, keys)
        else:
            self.claims = set(keys)

    def ask(self, question: Callable[[], Any]) -> Any:
        """Run question() on the UI thread, e.g. a confirmation, and wait for its answer."""
        if self.manager is None:
            return question()
        answer: queue.Queue = queue.Queue()

        def run() -> None:
            try:
                answer.put((True, question()))
            except BaseException as exc:  # handed back to the job's thread
                answer.put((False, exc))

        self.manager.post(run)
        ok, value = answer.get()
        if not ok:
            raise value
        return value

    def close_connections(self) -> None:
        for connection in self.connections:
            try:
                connection.close()
            except Exception:  # noqa: BLE001 - closing must never hide the job's own result
                pass
        self.connections.clear()


class _JobLogHandler(logging.Handler):
    """Copies each log line to the job whose thread wrote it, so every job shows its own log."""

    def __init__(self, manager: "JobManager") -> None:
        super().__init__(logging.INFO)
        self.manager = manager
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        job = self.manager.job_for_thread(record.threadName)
        if job is None:
            return
        try:
            job.log.append(self.format(record))
            job.log_total += 1
        except Exception:  # noqa: BLE001 - logging must never stop a job
            pass

    def new_lines(self, job: RunningJob, shown: int) -> tuple[list[str], int]:
        """Lines logged since `shown`, and the new count."""
        lines = list(job.log)
        fresh = min(job.log_total - shown, len(lines))
        return (lines[-fresh:] if fresh > 0 else []), job.log_total


class JobManager:
    def __init__(self, post: Callable[[Callable[[], None]], None], max_jobs: Callable[[], int]) -> None:
        self.post = post
        self.max_jobs = max_jobs
        self.jobs: list[RunningJob] = []
        self.lock = threading.Lock()
        self.listeners: list[Callable[[], None]] = []
        self._number = 0
        self._handler = _JobLogHandler(self)
        log.addHandler(self._handler)
        if log.level == logging.NOTSET or log.level > logging.INFO:  # a job's progress lines are INFO
            log.setLevel(logging.INFO)

    def close(self) -> None:
        log.removeHandler(self._handler)

    # --- queries -----------------------------------------------------------------------------------------------

    def job_for_thread(self, thread_name: str) -> RunningJob | None:
        for job in list(self.jobs):
            if job.number and same_family(thread_name, job.thread_name):
                return job
        return None

    def active(self) -> list[RunningJob]:
        return [j for j in self.jobs if j.active]

    def running(self) -> list[RunningJob]:
        return [j for j in self.jobs if j.status in ("checking", "running")]

    # --- starting and finishing --------------------------------------------------------------------------------

    def submit(self, job: RunningJob) -> RunningJob:
        with self.lock:
            self._number += 1
            job.number = self._number
            job.manager = self
            self.jobs.append(job)
        log.info("job #%d queued: %s (%s)", job.number, job.name, job.kind)
        self._start_waiting()
        self._changed()
        return job

    def _start_waiting(self) -> None:
        with self.lock:
            limit = max(1, int(self.max_jobs()))
            busy = sum(1 for j in self.jobs if j.status in ("checking", "running"))
            starting = []
            for job in self.jobs:
                if busy >= limit:
                    break
                if job.status == "waiting":
                    job.status = "checking"
                    job.started = time.time()
                    starting.append(job)
                    busy += 1
        for job in starting:
            threading.Thread(target=self._run, args=(job,), name=job.thread_name, daemon=True).start()

    def _run(self, job: RunningJob) -> None:
        status, message = "failed", ""
        try:
            if job.cancel.is_set():
                status, message = "cancelled", "Cancelled before it started."
            else:
                job.report = job.work(job)
                found = getattr(job.report, "status", "done")
                status = found if found in ("done", "failed", "cancelled") else "done"
                message = getattr(job.report, "message", "") or ""
        except BaseException as exc:  # reported on the UI thread
            job.error, job.details = exc, traceback.format_exc()
            status, message = "failed", scrub(str(exc))
            log_error(f"Job #{job.number} {job.name}", exc, job.details)
        finally:
            job.close_connections()
            job.finished = time.time()
            with self.lock:
                job.claims = set()
            log.info("job #%d %s: %s", job.number, job.name, status)
            # last of all, so that a screen seeing the end finds the connections closed and the log complete
            job.message, job.status = message, status
            self.post(lambda: self._finished(job))

    def _finished(self, job: RunningJob) -> None:
        for callback in list(job.on_finished):
            try:
                callback(job)
            except Exception:  # noqa: BLE001 - one screen's problem must not stop the next job
                log.exception("job #%d: a screen could not show the result", job.number)
        self._start_waiting()
        self._changed()

    def started_running(self, job: RunningJob) -> None:
        """Checks passed; the job now writes."""
        job.status = "running"
        self.post(self._changed)

    def claim(self, job: RunningJob, keys: set[str]) -> None:
        with self.lock:
            for other in self.jobs:
                if other is job or not other.active:
                    continue
                shared = sorted(keys & other.claims)
                if shared:
                    raise ConfigError(f"{shared[0]} is being written by job #{other.number} ({other.name}). Wait for "
                                      f"that job to finish, or cancel it, then start this one again.")
            job.claims = set(keys)

    def cancel(self, job: RunningJob) -> None:
        job.cancel.set()
        job.pause.clear()
        with self.lock:
            waiting = job.status == "waiting"
            if waiting:  # never started: nothing to stop
                job.status = "cancelled"
                job.message = "Cancelled before it started."
                job.finished = time.time()
        if waiting:
            self.post(lambda: self._finished(job))
        self._changed()

    def cancel_all(self) -> None:
        for job in self.active():
            self.cancel(job)

    def remove_finished(self) -> None:
        with self.lock:
            self.jobs = [j for j in self.jobs if j.active]
        self._changed()

    def add_listener(self, listener: Callable[[], None]) -> None:
        self.listeners.append(listener)

    def remove_listener(self, listener: Callable[[], None]) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)

    def _changed(self) -> None:
        for listener in list(self.listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - e.g. a window closed in the meantime
                pass
