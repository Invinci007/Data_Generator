"""File only mode: splitting into several files, parallel generation, and loading the files afterwards."""
import csv
from datetime import date
from decimal import Decimal

import pytest

from tdg.engine import parallel
from tdg.engine.errors import ConfigError
from tdg.engine.file_run import write_files
from tdg.engine.file_source import FileRows
from tdg.engine.file_writer import CsvWriter
from tdg.engine.flatfile import FlatFileFormat
from tdg.engine.generator import JobRunner, TableGenerator, specs_from_job
from tdg.engine.job import Job
from tdg.engine.parallel import parallel_plan, suggested_processes
from tdg.loader import Loader
from tdg.run_registry import RunRegistry

from .conftest import ROOT, make_env
from .fake_adapter import SqliteAdapter

TABLE = "CORE.PERSON"


def job_data(rows=250, **settings):
    data = {
        "reference_date": "2026-10-27", "seed": 11, "country": "IN", "dictionary_profile": "default_IN",
        "load_mode": "file", "batch_size": 40,
        "tables": [{
            "name": TABLE, "rows": rows,
            "schema": {
                "primary_key": ["ID"],
                "columns": [{"name": "ID", "type": "INTEGER", "precision": 10, "nullable": False},
                            {"name": "CODE", "type": "STRING", "length": 12, "nullable": False},
                            {"name": "FIRST_NAME", "type": "STRING", "length": 40},
                            {"name": "AMOUNT", "type": "DECIMAL", "precision": 10, "scale": 2},
                            {"name": "JOINED", "type": "DATE"}]},
            "columns": {"ID": {"policy": "sequence", "start": 1000, "increment": 2},
                        "CODE": {"policy": "regex", "pattern": "AB{{SEQ:8}}", "unique": True},
                        "FIRST_NAME": {"policy": "first_name"},
                        "AMOUNT": {"policy": "decimal", "min": 1, "max": 500, "scale": 2},
                        "JOINED": {"policy": "date", "min": "2020-01-01", "max": "2026-01-01"}}}]}
    data.update(settings)
    return data


def make_job(data):
    job = Job.from_dict(data)
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    return job, JobRunner(job, env, specs_from_job(job))


def write(data, folder, **kw):
    job, runner = make_job(data)
    return write_files(job, runner, folder, **kw)


def read(paths):
    rows = []
    for path in paths:
        with open(path, newline="", encoding="utf-8") as f:
            lines = list(csv.reader(f))
        assert lines[0][:2] == ["ID", "CODE"]  # a header in every file
        rows.extend(lines[1:])
    return rows


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(parallel, "MIN_ROWS", 0)
    monkeypatch.setattr(parallel, "MIN_BYTES", 0)
    monkeypatch.setattr(parallel, "CHUNK_ROWS", 60)


# --- settings -----------------------------------------------------------------------------------------------------

def test_settings_survive_saving():
    data = job_data(file_split={"by": "size", "size": "200 MB"}, generate_processes=4, load_after=True)
    job = Job.from_dict(Job.from_dict(data).to_dict())
    assert job.split_bytes == 200 * 1024 ** 2 and job.split_rows == 0
    assert job.generate_processes == 4 and job.load_after is True


def test_a_job_without_the_settings_is_unchanged():
    job = Job.from_dict(job_data())
    assert (job.file_split, job.generate_processes, job.load_after) == ({}, 1, False)
    saved = job.to_dict()
    assert not {"file_split", "generate_processes", "load_after"} & set(saved)


@pytest.mark.parametrize("settings, message", [
    ({"file_split": {"by": "pages"}}, "file_split must be one of"),
    ({"file_split": {"by": "rows", "rows": 0}}, "Rows per file"),
    ({"file_split": {"by": "size", "size": "lots"}}, "File size"),
    ({"generate_processes": 0}, "Processes must be"),
    ({"load_after": True, "load_method": "bulk"}, "standard or parallel"),
])
def test_bad_settings_are_refused(settings, message):
    with pytest.raises(ConfigError, match=message):
        Job.from_dict(job_data(**settings))


def test_suggested_processes_leaves_one_core_free():
    assert suggested_processes(8) == 7
    assert suggested_processes(1) == 1


# --- splitting on one process ---------------------------------------------------------------------------------------

def test_one_file_keeps_the_old_name(tmp_path):
    result = write(job_data(), tmp_path)
    assert [p.name for p in result.part_paths[TABLE]] == ["core_person.csv"]
    assert result.paths[TABLE] == result.part_paths[TABLE][0]


def test_split_by_rows_gives_exact_files_with_headers(tmp_path):
    result = write(job_data(file_split={"by": "rows", "rows": 100}), tmp_path)
    paths = result.part_paths[TABLE]
    assert [p.name for p in paths] == ["core_person_part0001.csv", "core_person_part0002.csv",
                                       "core_person_part0003.csv"]
    assert [len(read([p])) for p in paths] == [100, 100, 50]
    assert result.counts[TABLE] == 250
    assert result.sizes[TABLE] == sum(p.stat().st_size for p in paths)


def test_split_by_size_keeps_each_file_within_it(tmp_path):
    result = write(job_data(file_split={"by": "size", "size": "4 KB"}), tmp_path)
    paths = result.part_paths[TABLE]
    assert len(paths) > 1
    assert all(p.stat().st_size <= 4 * 1024 for p in paths)
    assert len(read(paths)) == 250


def test_split_files_hold_the_same_rows_as_one_file(tmp_path):
    single = write(job_data(), tmp_path / "one")
    split = write(job_data(file_split={"by": "rows", "rows": 70}), tmp_path / "many")
    assert read(single.part_paths[TABLE]) == read(split.part_paths[TABLE])


def test_utf16_parts_each_have_their_own_mark(tmp_path):
    writer = CsvWriter(tmp_path, FlatFileFormat(encoding="utf-16"), split_rows=1)
    with writer:
        writer.write("T", ["A"], [{"A": "x"}, {"A": "y"}])
    assert all(p.read_text(encoding="utf-16").startswith("A") for p in writer.paths["T"])


# --- which tables can run in parallel ---------------------------------------------------------------------------------

def reasons(data):
    job, runner = make_job(dict(data, generate_processes=4))
    runner.plan()
    return parallel_plan(job, runner)


def test_a_table_of_sequences_runs_in_parallel(small_chunks):
    assert reasons(job_data()) == ([TABLE], [])


def test_random_unique_values_stay_on_one_process(small_chunks):
    data = job_data()
    data["tables"][0]["columns"]["CODE"] = {"policy": "regex", "pattern": "[A-Z]{12}", "unique": True}
    tables, notes = reasons(data)
    assert tables == []
    assert "CODE must be unique" in notes[0].message and "one process" in notes[0].message


def test_small_tables_stay_on_one_process_without_a_warning():
    assert reasons(job_data(rows=10)) == ([], [])


def test_linked_tables_stay_on_one_process(small_chunks):
    import json
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        data = json.load(f)
    data["load_mode"] = "file"
    tables, notes = reasons(data)
    assert tables == []
    assert len(notes) == len(data["tables"])


def test_one_process_when_no_base_folder_is_given(small_chunks, tmp_path):
    result = write(job_data(generate_processes=4), tmp_path)
    assert result.parallel_tables == []


# --- chunks -------------------------------------------------------------------------------------------------------

def chunk_rows(plan, env, chunk, first, count):
    generator = TableGenerator(plan, env, chunk=chunk, first_row=first)
    return [generator.next_row() for _ in range(count)]


def test_a_chunk_continues_every_sequence_from_its_first_row():
    job, runner = make_job(job_data())
    runner.plan()
    rows = chunk_rows(runner.plans[TABLE], runner.env, 3, 500, 2)
    assert [r["ID"] for r in rows] == [2000, 2002]  # 1000 + 500 x 2
    assert [r["CODE"] for r in rows] == ["AB00000501", "AB00000502"]


def test_a_chunk_is_the_same_whichever_process_builds_it():
    job, runner = make_job(job_data())
    runner.plan()
    plan = runner.plans[TABLE]
    assert chunk_rows(plan, runner.env, 2, 100, 5) == chunk_rows(plan, runner.env, 2, 100, 5)
    assert chunk_rows(plan, runner.env, 2, 100, 5)[0]["FIRST_NAME"] is not None


def test_a_pattern_with_two_sequences_does_not_overlap():
    data = job_data()
    data["tables"][0]["columns"]["CODE"]["pattern"] = "{{SEQ:5}}{{SEQ:5}}"
    job, runner = make_job(data)
    runner.plan()
    plan = runner.plans[TABLE]
    first = chunk_rows(plan, runner.env, 0, 0, 3)
    second = chunk_rows(plan, runner.env, 1, 3, 1)
    assert first[-1]["CODE"] == "0000500006" and second[0]["CODE"] == "0000700008"


# --- real worker processes ------------------------------------------------------------------------------------------

def run_parallel(tmp_path, **settings):
    return write(job_data(generate_processes=2, **settings), tmp_path, base_dir=ROOT)


def test_parallel_run_makes_one_file_with_every_row_once(small_chunks, tmp_path):
    result = run_parallel(tmp_path)
    assert result.parallel_tables == [TABLE]
    rows = read(result.part_paths[TABLE])
    assert len(rows) == result.counts[TABLE] == 250
    assert [int(r[0]) for r in rows] == [1000 + 2 * i for i in range(250)]  # in order, no repeats, no gaps
    assert len({r[1] for r in rows}) == 250
    assert not (tmp_path / parallel.PARTS_FOLDER).exists()
    assert "sample" in result.profile_note


def test_same_seed_gives_the_same_data_with_any_number_of_processes(small_chunks, tmp_path):
    two = write(job_data(generate_processes=2), tmp_path / "two", base_dir=ROOT)
    three = write(job_data(generate_processes=3), tmp_path / "three", base_dir=ROOT)
    assert read(two.part_paths[TABLE]) == read(three.part_paths[TABLE])


def test_parallel_split_by_rows_gives_exact_files(small_chunks, tmp_path):
    result = run_parallel(tmp_path, file_split={"by": "rows", "rows": 100})
    assert [len(read([p])) for p in result.part_paths[TABLE]] == [100, 100, 50]


def test_parallel_split_by_size_stays_within_it(small_chunks, tmp_path):
    result = run_parallel(tmp_path, file_split={"by": "size", "size": "4 KB"})
    paths = result.part_paths[TABLE]
    assert len(paths) > 1 and all(p.stat().st_size <= 4 * 1024 for p in paths)
    assert len(read(paths)) == 250


def test_parallel_file_size_ends_just_over_it(small_chunks, tmp_path):
    data = job_data(generate_processes=2)
    data["tables"][0]["file_size"] = "64 KB"
    result = write(data, tmp_path, base_dir=ROOT)
    size = result.sizes[TABLE]
    assert 64 * 1024 <= size < 64 * 1024 * 1.05


def test_parallel_dml_is_one_script_with_every_row(small_chunks, tmp_path):
    script = {"dialect": "oracle", "ddl": True, "dml": True, "commit_every": 50}
    result = run_parallel(tmp_path, sql_script=script, file_split={"by": "rows", "rows": 100})
    names = sorted(p.name for p in result.sql_paths)
    assert names == ["core_person_ddl.sql", "core_person_dml.sql"]
    text = (tmp_path / "core_person_dml.sql").read_text(encoding="utf-8")
    assert text.count("INSERT INTO") == 250 and text.count("SET DEFINE OFF") == 1
    assert text.rstrip().endswith("COMMIT;")


def test_cancel_keeps_only_whole_rows_and_removes_the_chunks(small_chunks, tmp_path):
    answers = iter([True])
    result = write(job_data(generate_processes=2), tmp_path, base_dir=ROOT, keep_going=lambda: next(answers, False))
    assert result.stopped is True
    rows = read(result.part_paths.get(TABLE, []))  # the one chunk under way either finishes or is cancelled in time
    assert len(rows) in (0, 60)
    assert not (tmp_path / parallel.PARTS_FOLDER).exists()


def test_a_failure_in_a_process_reaches_the_user(small_chunks, tmp_path):
    data = job_data(generate_processes=2, file_split={})
    data["tables"][0]["columns"]["CODE"]["pattern"] = "AB{{SEQ:1}}"
    data["tables"][0]["columns"]["CODE"].pop("unique")
    with pytest.raises(Exception, match="overflowed 1 digits"):
        write(data, tmp_path, base_dir=ROOT)
    assert not (tmp_path / parallel.PARTS_FOLDER).exists()


# --- reading the files back -------------------------------------------------------------------------------------------

def file_rows(data, folder):
    job, runner = make_job(data)
    result = write_files(job, runner, folder)
    fmt = FlatFileFormat.from_options(job.file_format)
    source = FileRows(runner, result.part_paths, fmt)
    return [row for _, batch in source.run() for row in batch]


def test_rows_come_back_with_the_right_types(tmp_path):
    rows = file_rows(job_data(file_split={"by": "rows", "rows": 100}), tmp_path)
    assert len(rows) == 250
    first = rows[0]
    assert first["ID"] == 1000 and first["CODE"] == "AB00000001"
    assert isinstance(first["AMOUNT"], Decimal) and isinstance(first["JOINED"], date)


@pytest.mark.parametrize("options", [{"delimiter": "|"}, {"qualifier": ""}, {"quote_style": "all"},
                                     {"header": False}, {"encoding": "utf-16"}, {"null_text": "NULL"}])
def test_every_file_format_reads_back(tmp_path, options):
    data = job_data(rows=20, file_format=options)
    data["tables"][0]["columns"]["FIRST_NAME"]["null_pct"] = 50
    rows = file_rows(data, tmp_path)
    assert len(rows) == 20
    assert any(r["FIRST_NAME"] is None for r in rows) and any(r["FIRST_NAME"] for r in rows)


def test_a_changed_file_is_reported(tmp_path):
    job, runner = make_job(job_data(rows=5))
    result = write_files(job, runner, tmp_path)
    path = result.paths[TABLE]
    path.write_text("WRONG,HEADER\n1,2\n", encoding="utf-8")
    source = FileRows(runner, result.part_paths, FlatFileFormat())
    with pytest.raises(ConfigError, match="header does not match"):
        list(source.run())


# --- loading after generating ---------------------------------------------------------------------------------------

def load_after(tmp_path, adapter, **settings):
    data = job_data(load_after=True, **settings)
    job = Job.from_dict(data).for_load_after()
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    loader = Loader(job, adapter, env, tmp_path, registry=RunRegistry(tmp_path / "logs" / "registry.sqlite"))
    assert not [i for i in loader.prepare() if i.is_error]
    result = write_files(job, loader.runner, tmp_path / "out", base_dir=ROOT)
    loader.load_from_files(result.part_paths)
    return result, loader.run()


@pytest.fixture
def database():
    data = job_data()
    adapter = SqliteAdapter(specs_from_job(Job.from_dict(data)))
    adapter.connect()
    yield adapter
    adapter.close()


def test_load_after_inserts_exactly_what_the_files_hold(tmp_path, database):
    result, report = load_after(tmp_path, database, file_split={"by": "rows", "rows": 100})
    assert report.status == "done", report.message
    assert report.tables[TABLE].inserted == database.count(TABLE) == 250
    assert len(read(result.part_paths[TABLE])) == 250


def test_load_after_works_with_parallel_generation(small_chunks, tmp_path, database):
    result, report = load_after(tmp_path, database, generate_processes=2)
    assert result.parallel_tables == [TABLE]
    assert report.status == "done", report.message
    assert database.count(TABLE) == 250


def test_load_after_uses_the_on_error_setting(tmp_path):
    data = job_data()
    specs = specs_from_job(Job.from_dict(data))
    adapter = SqliteAdapter(specs, checks={TABLE: ['"ID" < 1100']})
    adapter.connect()
    data = job_data(load_after=True, on_error="continue")
    data["tables"][0]["accepted_checks"] = ["CK_1"]
    job = Job.from_dict(data).for_load_after()
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    loader = Loader(job, adapter, env, tmp_path, registry=RunRegistry(tmp_path / "logs" / "registry.sqlite"))
    assert not [i for i in loader.prepare() if i.is_error]
    result = write_files(job, loader.runner, tmp_path / "out")
    loader.load_from_files(result.part_paths)
    report = loader.run()
    table = report.tables[TABLE]
    assert report.status == "done" and table.rejected > 0 and table.inserted + table.rejected == 250
    assert table.reject_file
    adapter.close()


def test_for_load_after_clears_only_when_tables_are_marked():
    data = job_data()
    assert Job.from_dict(data).for_load_after().load_mode == "insert"
    data["tables"][0]["clear"] = {"enabled": True}
    assert Job.from_dict(data).for_load_after().load_mode == "clear_and_insert"
