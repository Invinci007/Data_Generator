"""Settings > On error: stop at the first rejected row, continue up to a limit, or continue with no limit."""
import pytest

from tdg.engine.errors import ConfigError
from tdg.engine.job import Job
from tdg.explain import guidance

from .fake_adapter import SqliteAdapter
from .test_loader import ACCOUNT, CUSTOMER, example, run, specs_from


def load(tmp_path, **settings):
    data = example()
    data["tables"][0]["accepted_checks"] = ["CK_1"]
    data.update(settings)
    adapter = SqliteAdapter(specs_from(data), checks={CUSTOMER: ['length("CITY") < 9']})
    adapter.connect()
    report, _ = run(data, adapter, tmp_path)
    return report, adapter


def test_continue_loads_the_good_rows_and_files_the_failed_ones(tmp_path):
    report, adapter = load(tmp_path, on_error="continue", max_errors=0)  # the limit does not apply
    cust = report.tables[CUSTOMER]
    assert report.status == "done"
    assert cust.rejected > 0 and cust.inserted + cust.rejected == 150
    assert adapter.count(CUSTOMER) == cust.inserted
    lines = open(cust.reject_file, encoding="utf-8").read().splitlines()
    assert len(lines) == cust.rejected + 1


def test_stop_ends_the_run_at_the_first_rejected_batch(tmp_path):
    report, adapter = load(tmp_path, on_error="stop", max_errors=100000)  # the limit does not apply
    assert report.status == "failed"
    assert "stopped at the first rejected row" in report.message
    assert report.tables[CUSTOMER].rejected > 0
    assert report.tables[CUSTOMER].reject_file in report.message
    assert report.tables[ACCOUNT].inserted == 0 and adapter.count(ACCOUNT) == 0
    assert "choose another On error" in guidance(report.message)


def test_limit_stops_when_the_table_goes_over_it(tmp_path):
    report, _ = load(tmp_path, on_error="limit", max_errors=1)
    assert report.status == "failed"
    assert "exceed the limit of 1" in report.message
    assert "raise the limit" in guidance(report.message)


def test_a_job_without_the_setting_behaves_as_before():
    job = Job.from_dict(example())
    assert job.on_error == "limit" and job.reject_limit == 1000
    assert "on_error" not in job.to_dict()


@pytest.mark.parametrize("choice, limit", [("stop", 0), ("limit", 25), ("continue", None)])
def test_setting_survives_saving(choice, limit):
    data = example()
    data.update(on_error=choice, max_errors=25)
    job = Job.from_dict(Job.from_dict(data).to_dict())
    assert job.on_error == choice and job.reject_limit == limit


def test_an_unknown_choice_is_refused():
    data = example()
    data["on_error"] = "ignore"
    with pytest.raises(ConfigError, match="on_error must be one of"):
        Job.from_dict(data)


def test_a_negative_limit_is_refused():
    data = example()
    data["max_errors"] = -1
    with pytest.raises(ConfigError, match="cannot be negative"):
        Job.from_dict(data)
