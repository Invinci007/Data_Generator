"""File > Load existing file: rows of a file the user already has go into a table through the Loader."""
import csv
import json

import pytest

from tdg.connections import AdminPolicy
from tdg.engine.environment import Environment
from tdg.engine.errors import ConfigError
from tdg.engine.file_source import _loose_value, match_columns
from tdg.engine.flatfile import FlatFileFormat
from tdg.engine.model import Column, TableSpec
from tdg.loader import Loader, existing_file_job
from tdg.run_registry import RunRegistry

from .fake_adapter import SqliteAdapter

TABLE = "CORE.PERSON"


def spec_dict():
    return {"primary_key": ["ID"],
            "columns": [{"name": "ID", "type": "INTEGER", "precision": 10, "nullable": False},
                        {"name": "NAME", "type": "STRING", "length": 8, "nullable": False},
                        {"name": "JOINED", "type": "DATE"},
                        {"name": "AMOUNT", "type": "DECIMAL", "precision": 8, "scale": 2}]}


@pytest.fixture
def db():
    adapter = SqliteAdapter({TABLE: TableSpec.from_dict(TABLE, spec_dict())})
    adapter.connect()
    yield adapter
    adapter.close()


def write_csv(path, rows, header=("ID", "NAME", "JOINED", "AMOUNT")):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if header:
            writer.writerow(header)
        writer.writerows(rows)
    return path


def same_names(header=("ID", "NAME", "JOINED", "AMOUNT")):
    return {h: h for h in header}


def make(adapter, tmp_path, policy=None, clear=False, **settings):
    job = existing_file_job(TABLE, clear=clear, **settings)
    return Loader(job, adapter, Environment(), tmp_path, confirm_clear=True, policy=policy,
                  registry=RunRegistry(tmp_path / "logs" / "registry.sqlite"))


def load(adapter, tmp_path, files, fmt=None, mapping=None, **settings):
    loader = make(adapter, tmp_path, **settings)
    issues = loader.prepare_existing_file(files, fmt or FlatFileFormat(), mapping or same_names())
    assert not [i for i in issues if i.is_error], [str(i) for i in issues]
    return loader.run()


GOOD = [(1, "Asha", "2024-01-15", "10.50"), (2, "Ravi", "2024-02-20", "20.00"), (3, "Mei", "", "")]


def test_rows_go_into_the_table(db, tmp_path):
    report = load(db, tmp_path, [write_csv(tmp_path / "a.csv", GOOD)])
    assert report.status == "done", report.message
    assert report.tables[TABLE].inserted == db.count(TABLE) == 3
    assert report.tables[TABLE].rejected == 0


def test_all_parts_of_a_split_file_load_in_turn(db, tmp_path):
    first = write_csv(tmp_path / "p1.csv", GOOD[:2])
    second = write_csv(tmp_path / "p2.csv", GOOD[2:])
    report = load(db, tmp_path, [first, second])
    assert report.status == "done" and db.count(TABLE) == 3


def test_parts_with_different_columns_stop_the_load(db, tmp_path):
    first = write_csv(tmp_path / "p1.csv", GOOD[:1])
    second = write_csv(tmp_path / "p2.csv", [(9,)], header=("OTHER",))
    report = load(db, tmp_path, [first, second])
    assert report.status == "failed" and "columns differ" in report.message


def test_columns_can_be_mapped_and_left_out(db, tmp_path):
    path = write_csv(tmp_path / "a.csv", [(7, "x", "Lee")], header=("KEY", "NOTE", "PERSON"))
    report = load(db, tmp_path, [path], mapping={"KEY": "ID", "NOTE": "", "PERSON": "NAME"})
    assert report.status == "done", report.message
    assert db.query(f"SELECT ID, NAME FROM {db.qualified('CORE', 'PERSON')}") == [(7, "Lee")]


def test_a_file_with_no_header_loads_by_position(db, tmp_path):
    path = write_csv(tmp_path / "a.csv", [(5, "Ana", "2024-01-01", "1.00")], header=None)
    fmt = FlatFileFormat(header=False)
    names = ["COL1", "COL2", "COL3", "COL4"]
    mapping = match_columns(names, ["ID", "NAME", "JOINED", "AMOUNT"], has_header=False)
    report = load(db, tmp_path, [path], fmt=fmt, mapping=mapping)
    assert report.status == "done" and db.count(TABLE) == 1


def test_other_delimiters_work(db, tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("ID|NAME|JOINED|AMOUNT\n1|Asha|2024-01-15|10.50\n", encoding="utf-8")
    report = load(db, tmp_path, [path], fmt=FlatFileFormat(delimiter="|"))
    assert report.status == "done" and db.count(TABLE) == 1


def test_a_bad_value_rejects_its_row_and_not_the_load(db, tmp_path):
    rows = GOOD + [(4, None, "2024-01-01", "1.00")]  # NAME is NOT NULL
    report = load(db, tmp_path, [write_csv(tmp_path / "a.csv", rows)], on_error="continue")
    table = report.tables[TABLE]
    assert report.status == "done"
    assert (table.inserted, table.rejected) == (3, 1)
    lines = open(table.reject_file, encoding="utf-8").read().splitlines()
    assert lines[0].endswith("ERROR") and len(lines) == 2
    assert any("rows were rejected" in i.message for i in report.issues)


def test_on_error_stop_ends_the_load(db, tmp_path):
    rows = [(1, None, "", "")] + GOOD[1:]
    report = load(db, tmp_path, [write_csv(tmp_path / "a.csv", rows)], on_error="stop")
    assert report.status == "failed" and "first rejected row" in report.message


def test_uneven_rows_are_reported(db, tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("ID,NAME,JOINED,AMOUNT\n1,Asha,2024-01-15,1.00\n2,Ravi\n3,Mei,2024-01-15,1.00,extra\n",
                    encoding="utf-8")
    report = load(db, tmp_path, [path])
    assert db.count(TABLE) == 3
    note = next(i.message for i in report.issues if "different number of values" in i.message)
    assert note.startswith("2 rows") and "a.csv, row 2" in note


def test_clear_empties_the_table_first(db, tmp_path):
    load(db, tmp_path, [write_csv(tmp_path / "a.csv", GOOD)])
    report = load(db, tmp_path, [write_csv(tmp_path / "b.csv", GOOD[:1])], clear=True)
    assert report.status == "done" and db.count(TABLE) == 1
    assert report.tables[TABLE].cleared == 3


def test_rows_are_recorded_so_purge_can_remove_them(db, tmp_path):
    loader = make(db, tmp_path)
    loader.prepare_existing_file([write_csv(tmp_path / "a.csv", GOOD)], FlatFileFormat(), same_names())
    report = loader.run()
    cols, keys = loader.registry.keys(db.profile.name, TABLE)
    assert report.status == "done" and cols == ["ID"] and len(keys) == 3


@pytest.mark.parametrize("mapping, message", [
    ({"ID": "", "NAME": "", "JOINED": "", "AMOUNT": ""}, "at least one file column"),
    ({"ID": "ID", "NAME": "NAME", "JOINED": "NAME", "AMOUNT": ""}, "more than one file column"),
    ({"ID": "ID", "NAME": "", "JOINED": "", "AMOUNT": ""}, "must have a value"),
    ({"ID": "ID", "NAME": "NAME", "JOINED": "NOPE", "AMOUNT": ""}, "not a column of the table"),
])
def test_a_bad_mapping_is_refused_before_loading(db, tmp_path, mapping, message):
    path = write_csv(tmp_path / "a.csv", GOOD)
    issues = make(db, tmp_path).prepare_existing_file([path], FlatFileFormat(), mapping)
    assert any(i.is_error and message in i.message for i in issues)
    assert db.count(TABLE) == 0


def test_leaving_out_the_key_warns_about_purge(db, tmp_path):
    adapter = SqliteAdapter({TABLE: TableSpec(name=TABLE, primary_key=[], columns=[
        Column(name="ID", type="INTEGER", precision=10), Column(name="NAME", type="STRING", length=8)])})
    adapter.connect()
    path = write_csv(tmp_path / "a.csv", [(1, "x")], header=("ID", "NAME"))
    issues = make(adapter, tmp_path).prepare_existing_file([path], FlatFileFormat(), {"ID": "ID", "NAME": "NAME"})
    assert any("Purge this run cannot" in i.message for i in issues)
    adapter.close()


def test_the_row_limit_of_the_policy_applies(db, tmp_path):
    policy = AdminPolicy(max_rows_per_run=2)
    report = load(db, tmp_path, [write_csv(tmp_path / "a.csv", GOOD)], policy=policy)
    assert report.status == "failed" and "max_rows_per_run" in report.message


def test_no_limit_loads_every_row(db, tmp_path):
    report = load(db, tmp_path, [write_csv(tmp_path / "a.csv", GOOD)], policy=AdminPolicy(max_rows_per_run=None))
    assert report.status == "done" and db.count(TABLE) == 3


@pytest.mark.parametrize("value, expected", [(None, None), (0, None), (500, 500), ("2000", 2000)])
def test_the_policy_file_reads_no_limit(tmp_path, value, expected):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"allow_production": True, "max_rows_per_run": value}), encoding="utf-8")
    policy = AdminPolicy.load(path)
    assert policy.max_rows_per_run == expected and policy.allow_production is True


def test_a_bad_limit_in_the_policy_file_is_explained(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text('{"max_rows_per_run": "lots"}', encoding="utf-8")
    with pytest.raises(ConfigError, match="whole number, or null for no limit"):
        AdminPolicy.load(path)


def test_saving_the_limit_keeps_the_other_settings(tmp_path):
    path = tmp_path / "config" / "policy.json"
    path.parent.mkdir()
    path.write_text('{"allow_production": true, "max_rows_per_run": 10000000, "note": "kept"}', encoding="utf-8")
    AdminPolicy.save_row_limit(path, None)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"allow_production": True, "max_rows_per_run": None, "note": "kept"}
    AdminPolicy.save_row_limit(path, 50_000_000)
    assert AdminPolicy.load(path).max_rows_per_run == 50_000_000


def test_saving_the_limit_creates_the_file(tmp_path):
    path = tmp_path / "config" / "policy.json"
    AdminPolicy.save_row_limit(path, 5)
    assert AdminPolicy.load(path).max_rows_per_run == 5


def test_the_limit_message_points_to_the_window(db, tmp_path):
    from tdg.explain import guidance
    report = load(db, tmp_path, [write_csv(tmp_path / "a.csv", GOOD)], policy=AdminPolicy(max_rows_per_run=2))
    assert "Tools > Row limit" in guidance(report.message) and "No limit" in guidance(report.message)


def test_matching_ignores_case_and_spaces():
    assert match_columns(["id", " Name ", "OTHER"], ["ID", "NAME"], True) == {"id": "ID", " Name ": "NAME", "OTHER": ""}


def test_matching_by_position_stops_at_the_last_table_column():
    assert match_columns(["COL1", "COL2"], ["A"], False) == {"COL1": "A", "COL2": ""}


def test_a_value_that_will_not_convert_stays_text():
    column = Column(name="D", type="DATE")
    assert _loose_value("15/01/2024", column, FlatFileFormat()) == "15/01/2024"
    number = Column(name="N", type="DECIMAL", precision=8, scale=2)
    assert _loose_value("abc", number, FlatFileFormat()) == "abc"
    assert _loose_value("", column, FlatFileFormat()) is None
    assert _loose_value("NULL", column, FlatFileFormat(null_text="NULL")) is None
