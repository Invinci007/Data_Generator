"""Several jobs at once: own threads, own logs, a limit with a queue, and no two jobs on one table."""
import logging
import threading
import time

import pytest

from tdg.engine.errors import ConfigError
from tdg.loader import RunReport
from tdg.ui.job_manager import JobManager, RunningJob, same_family

from .fake_adapter import SqliteAdapter
from .test_loader import CUSTOMER, example, make_loader, specs_from

log = logging.getLogger("tdg")
WAIT = 10  # seconds; generous, so a slow test machine does not fail


@pytest.fixture
def manager():
    jobs = JobManager(post=lambda fn: fn(), max_jobs=lambda: limit[0])
    yield jobs
    for job in jobs.active():
        jobs.cancel(job)
    jobs.close()


limit = [3]


@pytest.fixture(autouse=True)
def default_limit():
    limit[0] = 3
    yield


def wait_for(condition, seconds=WAIT):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def report(status="done"):
    return RunReport("r", status=status)


def test_two_jobs_run_at_the_same_time(manager):
    both = threading.Barrier(2, timeout=WAIT)

    def work(job):
        both.wait()  # only passes when the other job is running too
        return report()

    first = manager.submit(RunningJob("a", "test", work))
    second = manager.submit(RunningJob("b", "test", work))
    assert wait_for(lambda: first.status == second.status == "done")


def test_jobs_over_the_limit_wait_their_turn(manager):
    limit[0] = 1
    release = threading.Event()
    first = manager.submit(RunningJob("a", "test", lambda job: release.wait(WAIT) and report()))
    second = manager.submit(RunningJob("b", "test", lambda job: report()))
    assert wait_for(lambda: first.status == "checking")
    assert second.status == "waiting"
    release.set()
    assert wait_for(lambda: second.status == "done")
    assert first.status == "done"


def test_a_table_cannot_be_written_by_two_jobs(manager):
    release = threading.Event()

    def holder(job):
        job.claim({"DB:CORE.CUSTOMER"})
        release.wait(WAIT)
        return report()

    def second(job):
        job.claim({"DB:CORE.CUSTOMER", "DB:CORE.ACCOUNT"})
        return report()

    first = manager.submit(RunningJob("a", "test", holder))
    assert wait_for(lambda: first.claims)
    other = manager.submit(RunningJob("b", "test", second))
    assert wait_for(lambda: other.status == "failed")
    assert isinstance(other.error, ConfigError) and "job #1 (a)" in str(other.error)
    release.set()
    assert wait_for(lambda: first.status == "done")
    third = manager.submit(RunningJob("c", "test", second))  # free again once the first job ended
    assert wait_for(lambda: third.status == "done")


def test_each_job_has_its_own_log(manager):
    go = threading.Barrier(2, timeout=WAIT)

    def work(job):
        go.wait()
        log.info("line from %s", job.name)
        helper = threading.Thread(target=lambda: log.info("helper of %s", job.name),
                                  name=f"{threading.current_thread().name}/helper")
        helper.start()
        helper.join()
        return report()

    a = manager.submit(RunningJob("alpha", "test", work))
    b = manager.submit(RunningJob("beta", "test", work))
    assert wait_for(lambda: a.status == b.status == "done")
    text_a, text_b = "\n".join(a.log), "\n".join(b.log)
    assert "line from alpha" in text_a and "helper of alpha" in text_a and "beta" not in text_a
    assert "line from beta" in text_b and "alpha" not in text_b


def test_new_lines_returns_only_what_was_not_shown(manager):
    job = manager.submit(RunningJob("a", "test", lambda job: [log.info("one"), log.info("two")] and report()))
    assert wait_for(lambda: job.status == "done")
    lines, shown = manager._handler.new_lines(job, 0)
    words = [line.split()[-1] for line in lines]
    assert words.index("one") < words.index("two")
    assert manager._handler.new_lines(job, shown) == ([], shown)


def test_a_failure_is_kept_with_its_details(manager):
    def work(job):
        raise ValueError("broken PWD=secret")

    job = manager.submit(RunningJob("a", "test", work))
    assert wait_for(lambda: job.status == "failed")
    assert "Traceback" in job.details and "secret" not in job.message


def test_report_status_becomes_the_job_status(manager):
    job = manager.submit(RunningJob("a", "test", lambda job: report("cancelled")))
    assert wait_for(lambda: job.status == "cancelled")


def test_a_waiting_job_can_be_cancelled(manager):
    limit[0] = 1
    release = threading.Event()
    first = manager.submit(RunningJob("a", "test", lambda job: release.wait(WAIT) and report()))
    ran = []
    second = manager.submit(RunningJob("b", "test", lambda job: ran.append(1) or report()))
    manager.cancel(second)
    assert second.status == "cancelled"
    release.set()
    assert wait_for(lambda: first.status == "done")
    time.sleep(0.1)
    assert ran == []


def test_finished_callbacks_and_removal(manager):
    seen = []
    job = RunningJob("a", "test", lambda job: report())
    job.on_finished.append(lambda j: seen.append(j.status))
    manager.submit(job)
    assert wait_for(lambda: seen == ["done"])
    manager.remove_finished()
    assert manager.jobs == []


def test_ask_runs_on_the_ui_side_and_returns_the_answer(manager):
    job = manager.submit(RunningJob("a", "test", lambda job: report("done" if job.ask(lambda: True) else "failed")))
    assert wait_for(lambda: job.status == "done")


def test_thread_family():
    assert same_family("tdg-job-3", "tdg-job-3") and same_family("tdg-job-3/writer-1", "tdg-job-3")
    assert not same_family("tdg-job-30", "tdg-job-3")


def test_two_loads_at_once_keep_their_run_logs_apart(tmp_path):
    """The loader's own run.log, written while another load runs on another thread."""
    reports = {}
    barrier = threading.Barrier(2, timeout=WAIT)

    def load(name):
        adapter = SqliteAdapter(specs_from(example()))
        adapter.connect()  # SQLite connections belong to the thread that opened them
        try:
            loader = make_loader(example(rows=20), adapter, tmp_path / name)
            assert not [i for i in loader.prepare() if i.is_error]
            barrier.wait()
            reports[name] = loader.run()
        finally:
            adapter.close()

    threads = [threading.Thread(target=load, args=(n,), name=f"tdg-job-{n}") for n in ("1", "2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT * 3)
    one, two = reports["1"], reports["2"]
    assert one.status == two.status == "done"
    text_one = open(one.log_file, encoding="utf-8").read()
    text_two = open(two.log_file, encoding="utf-8").read()
    assert one.run_id in text_one and two.run_id not in text_one
    assert two.run_id in text_two and one.run_id not in text_two
    assert reports["1"].tables[CUSTOMER].inserted == 20
