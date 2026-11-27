"""Tools > Configuration: defaults for new jobs, in config/defaults.json."""
import json
from datetime import date

import pytest

from tdg.engine.errors import ConfigError
from tdg.engine.job import Job
from tdg.ui.defaults import (DEFAULTS, defaults_path, load_defaults, read_problem, reset_defaults, save_defaults,
                             template_from, validate)
from tdg.ui.state import new_template

TODAY = date(2026, 11, 10)


def test_without_a_file_the_built_in_values_apply(tmp_path):
    assert load_defaults(tmp_path) == DEFAULTS
    assert read_problem(tmp_path) == ""


def test_saved_values_come_back(tmp_path):
    save_defaults(tmp_path, {"batch_size": "5000", "commit_interval": 3, "max_jobs": 2, "rows_per_table": "1,00,000"})
    values = load_defaults(tmp_path)
    assert (values["batch_size"], values["commit_interval"], values["max_jobs"]) == (5000, 3, 2)
    assert values["rows_per_table"] == 100000
    assert values["preview_rows"] == DEFAULTS["preview_rows"]  # untouched values stay built-in


def test_reset_removes_the_file(tmp_path):
    save_defaults(tmp_path, {"batch_size": 5})
    reset_defaults(tmp_path)
    assert not defaults_path(tmp_path).exists()
    reset_defaults(tmp_path)  # nothing to remove: no error
    assert load_defaults(tmp_path) == DEFAULTS


@pytest.mark.parametrize("values, message", [
    ({"batch_size": 0}, "Batch size"),
    ({"commit_interval": "x"}, "Commit every N batches"),
    ({"max_jobs": 11}, "Most jobs at once"),
    ({"generate_processes": 99}, "Processes"),
    ({"on_error": "ignore"}, "on_error"),
    ({"load_method": "fast"}, "load_method"),
    ({"split_by": "size", "split_value": "lots"}, "File size"),
    ({"split_by": "rows", "split_value": "0"}, "Rows per file"),
    ({"country": "India 1"}, "Country"),
    ({"delimiter": "ab"}, "delimiter"),
])
def test_bad_values_are_refused(values, message):
    with pytest.raises(ConfigError, match=message):
        validate(values)


def test_a_damaged_file_does_not_stop_the_tool(tmp_path):
    path = defaults_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"batch_size": -4}', encoding="utf-8")
    assert load_defaults(tmp_path) == DEFAULTS
    assert "cannot be used" in read_problem(tmp_path)
    path.write_text("not json", encoding="utf-8")
    assert load_defaults(tmp_path) == DEFAULTS


def test_built_in_template_is_a_valid_job():
    template = new_template()
    template["tables"] = [{"name": "A.B", "rows": 5, "columns": {}}]
    job = Job.from_dict(template)
    assert (job.batch_size, job.commit_interval, job.max_errors, job.seed) == (2000, 10, 1000, 20261027)
    assert job.on_error == "limit" and job.load_method == "insert" and job.file_split == {}


def test_template_uses_every_setting():
    values = dict(DEFAULTS, batch_size=500, commit_interval=4, on_error="continue", max_errors=7,
                  load_method="parallel", parallel_connections=6, generate_processes=5, split_by="size",
                  split_value="200 MB", country="us", dictionary_profile="default_US", seed=42, years_back=2,
                  delimiter="|", header=False)
    template = template_from(values, TODAY)
    template["tables"] = [{"name": "A.B", "rows": 5, "columns": {}}]
    job = Job.from_dict(template)
    assert (job.batch_size, job.commit_interval, job.on_error, job.max_errors) == (500, 4, "continue", 7)
    assert (job.load_method, job.parallel_connections, job.generate_processes) == ("parallel", 6, 5)
    assert job.file_split == {"by": "size", "size": "200 MB"}
    assert (job.country, job.dictionary_profile, job.seed) == ("US", "default_US", 42)
    assert job.date_min == date(2024, 11, 10)
    assert job.file_format["delimiter"] == "|" and job.file_format["header"] is False


def test_split_by_rows_is_a_number():
    template = template_from(dict(DEFAULTS, split_by="rows", split_value="1000000"), TODAY)
    assert template["file_split"] == {"by": "rows", "rows": 1000000}


def test_random_seed_gives_new_jobs_different_seeds():
    values = dict(DEFAULTS, seed_mode="random")
    seeds = {template_from(values, TODAY)["seed"] for _ in range(5)}
    assert len(seeds) > 1


def test_defaults_file_is_readable_json(tmp_path):
    save_defaults(tmp_path, {"max_jobs": 4})
    data = json.loads(defaults_path(tmp_path).read_text(encoding="utf-8"))
    assert data["max_jobs"] == 4 and set(data) == set(DEFAULTS)
