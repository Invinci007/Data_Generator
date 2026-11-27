"""Load methods: background writer, parallel tables, parallel connections and bulk files."""
import sqlite3

import pytest

from tdg.adapters import create_adapter
from tdg.adapters.base import ConnectionProfile
from tdg.engine.bulk_load import BulkWriter
from tdg.engine.errors import ConfigError
from tdg.engine.job import Job
from tdg.engine.model import Column, TableSpec
from tdg.loader import Loader

from .conftest import make_env
from .fake_adapter import SqliteAdapter
from .test_loader import ACCOUNT, CUSTOMER, example, make_loader, specs_from

WRITER_METHODS = ("background", "parallel_tables", "parallel")


class FileSqlite(SqliteAdapter):
    """A database several connections can reach, unlike the in-memory one."""

    def __init__(self, specs, path, create=False):
        super().__init__(specs)
        self.path, self.create = path, create

    def connect(self):
        self.conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.create:
            for spec in self.specs.values():
                self.conn.execute(self._ddl(spec))
            self.conn.commit()
        self.mode = "sqlite"


def database(tmp_path, name="db.sqlite"):
    specs = specs_from(example())
    adapter = FileSqlite(specs, tmp_path / name, create=True)
    adapter.connect()

    def another():
        extra = FileSqlite(specs, tmp_path / name)
        extra.connect()
        return extra

    return adapter, another


def load(data, adapter, tmp_path, factory=None):
    loader = make_loader(data, adapter, tmp_path)
    loader.connection_factory = factory
    issues = loader.prepare()
    assert not [i for i in issues if i.is_error], [str(i) for i in issues]
    return loader.run()


def rows_of(adapter, table):
    """Generated values only: a column the database fills itself holds the time of the run."""
    s, t = table.split(".")
    names = ", ".join(adapter.quote(c.name) for c in adapter.specs[table].columns if c.default is None)
    return sorted(adapter.query(f"SELECT {names} FROM {adapter.qualified(s, t)}"), key=repr)


@pytest.mark.parametrize("method", WRITER_METHODS)
def test_same_rows_as_the_standard_insert(tmp_path, method):
    plain, _ = database(tmp_path, "plain.sqlite")
    expected_report = load(example(rows=150), plain, tmp_path)
    assert expected_report.status == "done"

    data = example(rows=150)
    data["load_method"], data["parallel_connections"], data["batch_size"] = method, 3, 20
    adapter, another = database(tmp_path, f"{method}.sqlite")
    report = load(data, adapter, tmp_path, another)
    assert report.status == "done", report.message
    assert report.tables[CUSTOMER].inserted == 150 and report.tables[CUSTOMER].rejected == 0
    assert report.tables[ACCOUNT].rejected == 0  # parents were committed before the children needed them
    for table in (CUSTOMER, ACCOUNT):
        assert rows_of(adapter, table) == rows_of(plain, table)  # same seed, same rows
    assert {p.table for p in report.profiles} == {CUSTOMER, ACCOUNT}
    plain.close()
    adapter.close()


def test_keys_are_recorded_for_purge(tmp_path):
    data = example(rows=40)
    data["load_method"], data["batch_size"] = "parallel", 10
    adapter, another = database(tmp_path)
    loader = make_loader(data, adapter, tmp_path)
    loader.connection_factory = another
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    columns, keys = loader.registry.keys(adapter.profile.name, CUSTOMER, report.run_id)
    assert columns and len(keys) == 40
    adapter.close()


def test_a_connection_failure_fails_the_run(tmp_path):
    data = example(rows=10)
    data["load_method"] = "parallel"
    adapter, _ = database(tmp_path)

    def refuse():
        raise RuntimeError("no more connections")

    report = load(data, adapter, tmp_path, refuse)
    assert report.status == "failed" and "no more connections" in report.message
    adapter.close()


def test_a_writer_failure_fails_the_run(tmp_path):
    data = example(rows=50)
    data["load_method"], data["batch_size"] = "parallel", 10
    adapter, another = database(tmp_path)

    def broken():
        extra = another()

        def fail(*args):
            raise RuntimeError("disk full")

        extra.insert_batch = fail
        extra.insert_rows_one_by_one = fail
        return extra

    report = load(data, adapter, tmp_path, broken)
    assert report.status == "failed" and "disk full" in report.message
    adapter.close()


def test_flat_files_fall_back_to_the_standard_insert(tmp_path):
    (tmp_path / "people.csv").write_bytes(b"ID,CITY\n1,Chennai\n")
    profile = ConnectionProfile("FILES", "flatfile", database=str(tmp_path))
    adapter = create_adapter(profile)
    adapter.connect()
    job = Job.from_dict({"tables": [{"name": "FILES.people", "rows": 3, "columns": {
        "ID": {"policy": "sequence", "start": "10"}, "CITY": {"policy": "constant", "value": "Pune"}}}],
        "seed": 1, "country": "IN", "dictionary_profile": "default_IN", "reference_date": "2026-01-01",
        "load_method": "parallel"})
    loader = Loader(job, adapter, make_env(), tmp_path)
    issues = loader.prepare()
    assert any("one writer" in i.message for i in issues if not i.is_error) and loader.load_method == "insert"
    assert loader.run().tables["FILES.PEOPLE"].inserted == 3


def test_job_settings():
    data = example(rows=1)
    data["load_method"], data["parallel_connections"] = "parallel", 8
    job = Job.from_dict(data)
    assert (job.load_method, job.parallel_connections) == ("parallel", 8)
    assert Job.from_dict(job.to_dict()).parallel_connections == 8
    assert "load_method" not in Job.from_dict(example(rows=1)).to_dict()  # the default is not written
    for bad in ({"load_method": "magic"}, {"parallel_connections": 0}, {"parallel_connections": 33},
                {"parallel_connections": "many"}):
        with pytest.raises(ConfigError):
            Job.from_dict({**example(rows=1), **bad})


# --- bulk files ------------------------------------------------------------------------------------------------

class OracleLike(SqliteAdapter):
    db_type = "oracle"


def bulk_loader(tmp_path, adapter, clear=None):
    data = example(rows=30, mode="clear_and_insert" if clear else "insert", clear=clear)
    data["load_method"] = "bulk"
    loader = make_loader(data, adapter, tmp_path, confirm=False)
    loader.bulk_dir = tmp_path / "bulk"
    return loader


def test_bulk_writes_files_and_loads_nothing(tmp_path):
    adapter = OracleLike(specs_from(example()))
    adapter.connect()
    adapter.profile.user, adapter.profile.host, adapter.profile.port = "tdg", "dbhost", 1521
    adapter.profile.database, adapter.profile.password = "ORCLPDB1", "S3cret!"
    loader = bulk_loader(tmp_path, adapter)
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    assert report.status == "done" and "Nothing is loaded yet" in report.message
    assert report.tables[CUSTOMER].inserted == 30
    assert adapter.count(CUSTOMER) == 0
    folder = tmp_path / "bulk" / report.run_id
    data_lines = (folder / "core_customer.dat").read_text(encoding="utf-8").splitlines()
    assert len(data_lines) == 30
    control = (folder / "core_customer.ctl").read_text(encoding="utf-8")
    assert 'INTO TABLE "CORE"."CUSTOMER"' in control and "CHARACTERSET UTF8" in control and "APPEND" in control
    bat = (folder / "load_all.bat").read_text(encoding="utf-8")
    assert "sqlldr userid=tdg@//dbhost:1521/ORCLPDB1 control=core_customer.ctl" in bat
    assert bat.index("core_customer.ctl") < bat.index("core_account.ctl")  # parents first
    assert "SQLLDR_DIRECT=false" in bat and "direct=%SQLLDR_DIRECT%" in bat
    assert "$SQLLDR_DIRECT" in (folder / "load_all.sh").read_text(encoding="utf-8")
    for path in folder.iterdir():
        assert "S3cret!" not in path.read_text(encoding="utf-8", errors="replace")
    assert report.extra_files and report.tables[CUSTOMER].physical.endswith("core_customer.dat")
    adapter.close()


def test_bulk_does_not_clear_tables(tmp_path):
    adapter = OracleLike(specs_from(example()))
    adapter.connect()
    loader = bulk_loader(tmp_path, adapter, clear={"enabled": True, "scope": "all", "method": "auto"})
    issues = loader.prepare()
    assert not [i for i in issues if i.is_error] and any("do not clear" in i.message for i in issues)
    assert loader.tables_to_clear() == [] and loader.describe_clear() == []
    adapter.close()


def test_bulk_needs_a_supported_database(tmp_path):
    adapter = SqliteAdapter(specs_from(example()))
    adapter.connect()
    loader = bulk_loader(tmp_path, adapter)
    assert any("Bulk files are for" in i.message for i in loader.prepare() if i.is_error)
    adapter.close()
    with pytest.raises(ConfigError, match="Bulk files are for"):
        BulkWriter(tmp_path, "odbc", ConnectionProfile("X", "odbc"))


SPEC = TableSpec("S.T", [Column("ID", "INTEGER"), Column("SKIPPED", "STRING", length=5),
                         Column("NAME", "STRING", length=10)])
OUTPUT = [SPEC.columns[0], SPEC.columns[2]]


def test_bcp_files(tmp_path):
    profile = ConnectionProfile("X", "sqlserver", host="sqlhost", port=1433, database="DB", user="tdg")
    writer = BulkWriter(tmp_path, "sqlserver", profile, commit_rows=500)
    writer.write("S", "T", SPEC, OUTPUT, [{"ID": 1, "NAME": "a|~|b"}, {"ID": 2, "NAME": None}, {"ID": 3, "NAME": "x\ny"}])
    result = writer.finish()
    assert result.changed_values == 2
    assert (tmp_path / "s_t.dat").read_bytes() == b"1|~|a b\r\n2|~|\r\n3|~|x y\r\n"
    fmt = (tmp_path / "s_t.fmt").read_text().splitlines()
    assert fmt[:2] == ["11.0", "2"]
    assert fmt[2].split("\t")[:6] == ["1", "SQLCHAR", "0", "0", '"|~|"', "1"]
    assert fmt[3].split("\t")[4:6] == ['"\\r\\n"', "3"]  # NAME is the table's third column
    bat = (tmp_path / "load_all.bat").read_text()
    assert 'bcp "[S].[T]" in s_t.dat -f s_t.fmt -S sqlhost,1433 -d DB -U tdg -C 65001 -k -b 500' in bat


def test_db2_load_file(tmp_path):
    profile = ConnectionProfile("X", "db2", host="h", database="DB", user="tdg")
    writer = BulkWriter(tmp_path, "db2", profile)
    writer.write("S", "T", SPEC, OUTPUT, [{"ID": 1, "NAME": 'a,"b'}])
    writer.finish()
    assert (tmp_path / "s_t.dat").read_bytes() == b'1,"a,""b"\n'
    clp = (tmp_path / "load_all.clp").read_text()
    assert "CONNECT TO DB USER tdg;" in clp and 'LOAD CLIENT FROM "s_t.dat" OF DEL' in clp
    assert 'INSERT INTO "S"."T" ("ID", "NAME")' in clp and 'SET INTEGRITY FOR "S"."T" IMMEDIATE CHECKED;' in clp
    assert "db2 -tvf load_all.clp" in (tmp_path / "load_all.bat").read_text()
