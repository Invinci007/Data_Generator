"""File only mode: generate rows until the file reaches a chosen size."""
import json

import pytest

from tdg.engine.errors import ConfigError, ValueSpaceExhausted
from tdg.engine.file_run import file_size_issues, write_files
from tdg.engine.file_writer import CsvWriter
from tdg.engine.flatfile import FlatFileFormat, read_rows
from tdg.engine.generator import JobRunner, specs_from_job
from tdg.engine.job import Job, format_size, parse_size
from tdg.loader import Loader

from .conftest import ROOT, make_env
from .fake_adapter import SqliteAdapter
from .test_loader import specs_from, strip_schema


def example(size="", **settings):
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        data = json.load(f)
    data["load_mode"] = "file"
    data["tables"][0]["rows"] = 5
    if size:
        data["tables"][0]["file_size"] = size
    data.update(settings)
    return data


def write(data, folder, **kw):
    job = Job.from_dict(data)
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    return write_files(job, JobRunner(job, env, specs_from_job(job)), folder, **kw)


def test_parse_and_format_sizes():
    assert parse_size("500 MB") == 500 * 1024 ** 2
    assert parse_size("500mb") == 500 * 1024 ** 2
    assert parse_size(" 1.5 GB ") == int(1.5 * 1024 ** 3)
    assert parse_size("64KB") == 64 * 1024
    for bad in ("500", "MB", "-1 MB", "0 MB", "5 TB", ""):
        with pytest.raises(ConfigError, match="KB, MB or GB"):
            parse_size(bad)
    assert format_size(500 * 1024 ** 2) == "500.00 MB" and format_size(2048) == "2.00 KB" and format_size(10) == "10 bytes"


def test_file_reaches_the_size_and_stops_at_a_row(tmp_path):
    result = write(example("64 KB"), tmp_path)
    table = "CORE.CUSTOMER"
    size = result.sizes[table]
    assert size == result.paths[table].stat().st_size
    assert size >= 64 * 1024  # it reached the target
    lines = result.paths[table].read_bytes().split(b"\r\n")
    assert lines[-1] == b""  # the file ends with a complete row
    assert size - (len(lines[-2]) + 2) < 64 * 1024  # without its last row it would not have reached it
    assert result.counts[table] > 5  # the row count in the job is ignored
    assert result.profilers[table].rows == result.counts[table]


@pytest.mark.parametrize("options", [{"delimiter": "|", "quote_style": "all", "line_ending": "lf"},
                                     {"encoding": "utf-16"}, {"header": False}])
def test_measured_size_matches_the_file(tmp_path, options):
    data = example("16 KB", file_format=options)
    result = write(data, tmp_path)
    size = result.sizes["CORE.CUSTOMER"]
    assert 16 * 1024 <= size < 16 * 1024 + 2000  # about one row over at most
    rows = list(read_rows(result.paths["CORE.CUSTOMER"], FlatFileFormat.from_options(options)))
    assert len(rows) == result.counts["CORE.CUSTOMER"]


def test_children_only_refer_to_rows_in_the_parent_file(tmp_path):
    result = write(example("16 KB"), tmp_path)
    fmt = FlatFileFormat()
    parents = {r[0] for r in read_rows(result.paths["CORE.CUSTOMER"], fmt)}
    with open(result.paths["CORE.ACCOUNT"], encoding="utf-8") as f:
        header = f.readline().strip().split(",")
    fk = header.index("CUST_ID")
    children = {r[fk] for r in read_rows(result.paths["CORE.ACCOUNT"], fmt)}
    assert children and children <= parents


def test_same_seed_same_file_and_other_tables_unchanged(tmp_path):
    first = write(example("16 KB"), tmp_path / "a")
    second = write(example("16 KB"), tmp_path / "b")
    assert first.paths["CORE.CUSTOMER"].read_bytes() == second.paths["CORE.CUSTOMER"].read_bytes()
    plain = write(example(), tmp_path / "c")
    assert plain.counts["CORE.CUSTOMER"] == 5  # without a size the row count applies


def test_progress_and_cancel(tmp_path):
    seen = []
    write(example("16 KB"), tmp_path / "a", size_progress=lambda done, total: seen.append((done, total)))
    assert seen[-1] == (16 * 1024, 16 * 1024)  # complete at the end
    stopped = write(example("16 KB"), tmp_path / "b", keep_going=lambda: False)
    assert stopped.stopped and not stopped.counts


def overflow_job(pattern="{{SEQ:3}}", size="500 MB"):
    data = example(size)
    data["tables"][0]["columns"]["CUST_ID"] = {"policy": "regex", "pattern": pattern}
    return data


def test_column_too_small_for_the_size_is_refused_before_writing(tmp_path):
    with pytest.raises(ConfigError) as caught:
        write(overflow_job(), tmp_path)
    message = str(caught.value)
    assert "CUST_ID" in message and "can make only 999 values" in message and "500 MB" in message
    assert "smaller file size" in message and "[A-Z0-9]{5}" in message
    assert not list(tmp_path.glob("*.csv"))  # nothing was written


def test_preview_check_lists_the_problem(tmp_path):
    job = Job.from_dict(overflow_job())
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    issues = file_size_issues(job, JobRunner(job, env, specs_from_job(job)), tmp_path)
    assert [i.column for i in issues if i.is_error] == ["CUST_ID"]


def test_a_size_that_fits_passes_the_check(tmp_path):
    result = write(overflow_job("{{SEQ:6}}", "16 KB"), tmp_path)
    assert result.sizes["CORE.CUSTOMER"] >= 16 * 1024


def test_a_small_unique_pool_is_refused(tmp_path):
    data = overflow_job("[0-9]{3}")
    data["tables"][0]["columns"]["CUST_ID"]["unique"] = True
    with pytest.raises(ConfigError, match="can make only 1,000 values"):
        write(data, tmp_path)


def test_row_limits():
    job = Job.from_dict(overflow_job("AB{{SEQ:5}}{{SEQ:3}}"))
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    runner = JobRunner(job, env, specs_from_job(job))
    runner.plan()
    plan = runner.plans["CORE.CUSTOMER"]
    assert next(cp for cp in plan.order if cp.name == "CUST_ID").policy.row_limit() == 999  # the narrowest one


def test_overflow_during_a_run_names_the_column(tmp_path):
    data = overflow_job("{{SEQ:2}}", "")
    data["tables"][0]["rows"] = 150
    with pytest.raises(ValueSpaceExhausted, match=r"CORE\.CUSTOMER\.CUST_ID: .*overflowed 2 digits after 99 rows"):
        write(data, tmp_path)


def test_preview_is_not_open_ended():
    data = example("500 MB")
    job = Job.from_dict(data)
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    assert len(JobRunner(job, env, specs_from_job(job)).preview(10)["CORE.CUSTOMER"]) == 10


def test_job_settings():
    data = example("500 MB")
    saved = Job.from_dict(data).to_dict()
    assert saved["tables"][0]["file_size"] == "500 MB"
    assert "file_size" not in Job.from_dict(example()).to_dict()["tables"][0]
    del data["tables"][0]["rows"]
    assert Job.from_dict(data).tables[0].size_bytes == 500 * 1024 ** 2  # rows is optional with a size
    with pytest.raises(ConfigError, match="KB, MB or GB"):
        Job.from_dict(example("lots"))
    bad = example()
    bad["tables"][1]["file_size"] = "1 MB"
    with pytest.raises(ConfigError, match="set the size on the parent"):
        Job.from_dict(bad)


def test_database_load_uses_the_row_count_and_warns(tmp_path):
    data = example("500 MB", load_mode="insert")
    adapter = SqliteAdapter(specs_from(data))
    adapter.connect()
    job = Job.from_dict(strip_schema(data))
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    loader = Loader(job, adapter, env, tmp_path)
    assert any("only applies to File only" in i.message for i in loader.prepare() if not i.is_error)
    assert loader.run().tables["CORE.CUSTOMER"].inserted == 5
    adapter.close()


def test_header_counts_towards_the_size(tmp_path):
    with CsvWriter(tmp_path) as writer:
        assert writer.header_bytes(["A", "B"]) == len(b"A,B\r\n")
        assert writer.row_bytes(["A", "B"], {"A": 1, "B": None}) == len(b"1,\r\n")
        writer.write("T", ["A", "B"], [{"A": 1, "B": None}])
    assert (tmp_path / "t.csv").stat().st_size == len(b"A,B\r\n1,\r\n")
