"""Read the structure from one schema or database, create the target from it, and load generated rows there."""
import re
import sqlite3

import pytest

from tdg.engine.errors import ConfigError
from tdg.engine.job import Job
from tdg.engine.model import Column, ForeignKey, TableSpec
from tdg.engine.table_copy import copy_table, native_type, script_text
from tdg.loader import Loader

from .conftest import make_env
from .fake_adapter import SqliteAdapter

PARENT = TableSpec("SRC.PARENT", [Column("ID", "INTEGER", nullable=False, native_type="int", precision=10),
                                  Column("NAME", "STRING", length=20, native_type="nvarchar")], ["ID"])
CHILD = TableSpec("SRC.CHILD", [Column("ID", "INTEGER", nullable=False, native_type="int", precision=10),
                                Column("PARENT_ID", "INTEGER", nullable=False, native_type="int", precision=10)],
                  ["ID"], foreign_keys=[ForeignKey(["PARENT_ID"], "SRC.PARENT", ["ID"])])


class FakeSqlServer(SqliteAdapter):
    db_type = "sqlserver"

    def __init__(self, specs, path, create=True, name="SOURCE"):
        super().__init__(specs)
        self.path, self.create = path, create
        self.profile.name = name

    def connect(self):
        self.conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.create:
            for spec in self.specs.values():
                self.conn.execute(self._ddl(spec))
            self.conn.commit()

    def execute(self, sql, params=()):
        """SQLite has no ALTER TABLE ... ADD FOREIGN KEY: rebuild the table, which is empty at that point."""
        match = re.match(r"ALTER TABLE (\S+) ADD (FOREIGN KEY .*)", sql)
        if not match:
            return super().execute(sql, params)
        created = self.query("SELECT sql FROM sqlite_master WHERE name = ?", (match.group(1).strip('"'),))[0][0]
        super().execute(f"DROP TABLE {match.group(1)}")
        return super().execute(f"{created.rstrip()[:-1]}, {match.group(2)})")

    def _table_name(self, schema, table):
        return f"{schema}_{table}".upper()

    def table_exists(self, schema, table):
        return bool(self.query("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                               (self._table_name(schema, table),)))

    def list_schemas(self):
        return ["SRC", "QA"]

    def get_columns(self, schema, table):
        if f"{schema}.{table}".upper() in self.specs:
            return super().get_columns(schema, table)
        rows = self.query(f"PRAGMA table_info({self._table_name(schema, table)})")
        return [Column(r[1], "INTEGER" if "int" in r[2].lower() else "STRING") for r in rows]

    def rows(self, schema, table):
        return self.query(f"SELECT * FROM {self.qualified(schema, table)} ORDER BY 1")


@pytest.fixture
def source(tmp_path):
    adapter = FakeSqlServer({"P": PARENT, "C": CHILD}, tmp_path / "source.sqlite")
    adapter.connect()
    yield adapter
    adapter.close()


@pytest.fixture
def target(tmp_path):
    adapter = FakeSqlServer({}, tmp_path / "target.sqlite", name="TARGET")
    adapter.connect()
    yield adapter
    adapter.close()


def job(**target):
    return Job.from_dict({
        "tables": [
            {"name": "SRC.PARENT", "rows": 3, "columns": {"ID": {"policy": "sequence", "start": "1"},
                                                          "NAME": {"policy": "constant", "value": "x"}}},
            {"name": "SRC.CHILD", "driving_parent": "SRC.PARENT", "children_per_parent": 2, "columns": {
                "ID": {"policy": "sequence", "start": "100"},
                "PARENT_ID": {"policy": "foreign_key", "ref": "SRC.PARENT.ID", "source": "generated"}}}],
        "seed": 1, "country": "IN", "dictionary_profile": "default_IN", "reference_date": "2026-01-01",
        "target": target})


def loader_for(source, tmp_path, target=None, **settings):
    return Loader(job(**settings), source, make_env(), tmp_path, confirm_clear=True, target_adapter=target)


# --- CREATE TABLE ----------------------------------------------------------------------------------------------

def test_oracle_native_types_are_kept():
    def text(**kw):
        return native_type(Column("C", **kw), "oracle")

    assert text(type="STRING", length=30, native_type="VARCHAR2", char_semantics=True) == "VARCHAR2(30 CHAR)"
    assert text(type="STRING", length=30, native_type="VARCHAR2", char_semantics=False) == "VARCHAR2(30 BYTE)"
    assert text(type="STRING", length=8, native_type="NVARCHAR2") == "NVARCHAR2(8)"
    assert text(type="DECIMAL", native_type="NUMBER") == "NUMBER"
    assert text(type="INTEGER", precision=10, scale=0, native_type="NUMBER") == "NUMBER(10,0)"
    assert text(type="DECIMAL", precision=7, scale=2, native_type="NUMBER") == "NUMBER(7,2)"
    assert text(type="DECIMAL", scale=0, native_type="NUMBER") == "NUMBER(*,0)"
    assert text(type="TIMESTAMP", native_type="DATE") == "DATE"
    assert text(type="TIMESTAMP", native_type="TIMESTAMP(6)") == "TIMESTAMP(6)"
    assert text(type="BINARY", length=16, native_type="RAW") == "RAW(16)"
    assert text(type="STRING", native_type="CLOB") == "CLOB"


def test_sqlserver_native_types_are_kept():
    def text(**kw):
        return native_type(Column("C", **kw), "sqlserver")

    assert text(type="STRING", length=30, native_type="varchar") == "varchar(30)"
    assert text(type="STRING", native_type="nvarchar") == "nvarchar(max)"
    assert text(type="DECIMAL", precision=7, scale=2, native_type="decimal") == "decimal(7,2)"
    assert text(type="DECIMAL", precision=19, scale=4, native_type="money") == "money"
    assert text(type="INTEGER", precision=10, scale=0, native_type="int") == "int"
    assert text(type="TIMESTAMP", native_type="datetime2") == "datetime2"
    assert text(type="BINARY", native_type="varbinary") == "varbinary(max)"


def test_copy_oracle_table():
    spec = TableSpec("HR.EMP", [
        Column("ID", "INTEGER", nullable=False, identity="by_default", default='"HR"."ISEQ$$_1".nextval',
               precision=10, scale=0, native_type="NUMBER"),
        Column("CODE", "STRING", length=5, nullable=False, default="'A'", native_type="VARCHAR2"),
        Column("SEQ_NO", "INTEGER", default="HR.S1.NEXTVAL", precision=5, scale=0, native_type="NUMBER"),
        Column("FULL", "STRING", length=9, generated="virtual", native_type="VARCHAR2"),
        Column("DEPT", "INTEGER", precision=4, scale=0, native_type="NUMBER")],
        ["ID"], [["CODE"], ["FULL"]],
        [ForeignKey(["DEPT"], "HR.DEPT", ["ID"]), ForeignKey(["DEPT"], "HR.OTHER", ["ID"])])
    copy = copy_table(spec, "oracle", '"QA"."EMP2"', {"HR.DEPT": '"QA"."DEPT"'})
    assert copy.create.startswith('CREATE TABLE "QA"."EMP2" (')
    assert '"ID" NUMBER(10,0) GENERATED BY DEFAULT AS IDENTITY' in copy.create and "ISEQ" not in copy.create
    assert """"CODE" VARCHAR2(5 CHAR) DEFAULT 'A' NOT NULL""" in copy.create
    assert "S1.NEXTVAL" not in copy.create and '"FULL"' not in copy.create.replace('UNIQUE ("FULL")', "")
    assert 'PRIMARY KEY ("ID")' in copy.create and 'UNIQUE ("CODE")' in copy.create
    assert copy.foreign_keys == ['ALTER TABLE "QA"."EMP2" ADD FOREIGN KEY ("DEPT") REFERENCES "QA"."DEPT" ("ID")']
    notes = " | ".join(copy.notes)
    assert "SEQ_NO uses a sequence" in notes and "computed column FULL" in notes and "HR.OTHER" in notes
    assert "was not copied" in notes
    assert script_text([copy], "oracle").count(";\n") == 2


def test_copy_sqlserver_identity_and_batches():
    spec = TableSpec("dbo.T", [Column("ID", "INTEGER", nullable=False, identity="always", native_type="int"),
                               Column("AT", "TIMESTAMP", nullable=False, default="(getdate())",
                                      native_type="datetime2"),
                               Column("VER", "BINARY", generated="rowversion", native_type="timestamp")], ["ID"])
    copy = copy_table(spec, "sqlserver", "[qa].[T]", {})
    assert "[ID] int IDENTITY(1,1) NOT NULL" in copy.create
    assert "[AT] datetime2 DEFAULT (getdate()) NOT NULL" in copy.create and "[VER] timestamp" in copy.create
    assert script_text([copy], "sqlserver").rstrip().endswith("GO")


# --- running ------------------------------------------------------------------------------------------------------

def test_creates_tables_on_another_database_and_loads_generated_rows(tmp_path, source, target):
    loader = loader_for(source, tmp_path, target, connection="TARGET", schema="QA")
    issues = loader.prepare()
    assert not [i for i in issues if i.is_error], [str(i) for i in issues]
    assert not target.table_exists("QA", "PARENT")  # validation writes nothing
    assert any("will be created" in i.message for i in issues)
    assert "CREATE TABLE" in loader.target_ddl()
    report = loader.run()
    assert report.status == "done", report.message
    assert target.rows("QA", "PARENT") == [(1, "x"), (2, "x"), (3, "x")]
    assert len(target.rows("QA", "CHILD")) == 6
    assert source.rows("SRC", "PARENT") == []  # rows go only to the target
    assert report.tables["SRC.PARENT"].physical == "QA.PARENT"
    assert report.tables["SRC.PARENT"].clear_method == "table created"
    with pytest.raises(sqlite3.IntegrityError):  # the foreign key came across
        target.execute(f"INSERT INTO {target.qualified('QA', 'CHILD')} VALUES (999, 12345)")
    target.rollback()


def test_another_schema_and_table_name_on_the_same_connection(tmp_path, source):
    data = job(schema="QA").to_dict()
    data["tables"][0]["target"] = {"table": "PARENT_COPY"}
    loader = Loader(Job.from_dict(data), source, make_env(), tmp_path, confirm_clear=True)
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    assert report.status == "done", report.message
    assert len(source.rows("QA", "PARENT_COPY")) == 3 and source.rows("SRC", "PARENT") == []
    assert report.tables["SRC.CHILD"].physical == "QA.CHILD"


def make_existing(target, rows=0):
    target.execute(f"CREATE TABLE {target.qualified('QA', 'PARENT')} (ID INTEGER PRIMARY KEY, NAME TEXT)")
    target.execute(f"CREATE TABLE {target.qualified('QA', 'CHILD')} (ID INTEGER PRIMARY KEY, PARENT_ID INTEGER)")
    for i in range(rows):
        target.execute(f"INSERT INTO {target.qualified('QA', 'PARENT')} VALUES (?, ?)", (500 + i, "old"))
    target.commit()


def test_existing_table_stops_by_default(tmp_path, source, target):
    make_existing(target)
    issues = loader_for(source, tmp_path, target, connection="TARGET", schema="QA").prepare()
    assert any("already exists" in i.message for i in issues if i.is_error)


def test_existing_table_append(tmp_path, source, target):
    make_existing(target, rows=2)
    loader = loader_for(source, tmp_path, target, connection="TARGET", schema="QA", if_exists="append")
    assert not [i for i in loader.prepare() if i.is_error]
    assert loader.describe_clear() == [] and loader.run().status == "done"
    assert len(target.rows("QA", "PARENT")) == 5


def test_existing_table_clear(tmp_path, source, target):
    make_existing(target, rows=2)
    loader = loader_for(source, tmp_path, target, connection="TARGET", schema="QA", if_exists="clear")
    assert not [i for i in loader.prepare() if i.is_error]
    assert {row[0] for row in loader.describe_clear()} == {"QA.PARENT", "QA.CHILD"}
    assert loader.run().status == "done"
    assert [r[0] for r in target.rows("QA", "PARENT")] == [1, 2, 3]


def test_existing_table_with_missing_column(tmp_path, source, target):
    target.execute(f"CREATE TABLE {target.qualified('QA', 'PARENT')} (ID INTEGER)")
    target.commit()
    issues = loader_for(source, tmp_path, target, connection="TARGET", schema="QA", if_exists="append").prepare()
    assert any("column NAME is not in the existing target" in i.message for i in issues if i.is_error)


def test_only_the_same_database_type(tmp_path, source, target):
    target.db_type = "oracle"
    issues = loader_for(source, tmp_path, target, connection="TARGET").prepare()
    assert any("Oracle to Oracle" in i.message for i in issues if i.is_error)


def test_other_database_types_are_refused(tmp_path):
    adapter = SqliteAdapter({"P": PARENT, "C": CHILD})
    adapter.connect()
    issues = loader_for(adapter, tmp_path, schema="QA").prepare()
    assert any("Oracle to Oracle" in i.message for i in issues if i.is_error)
    adapter.close()


def test_target_connection_must_be_connected(tmp_path, source):
    issues = loader_for(source, tmp_path, connection="TARGET").prepare()
    assert any("not connected" in i.message for i in issues if i.is_error)


def test_unknown_schema_is_reported(tmp_path, source, target):
    issues = loader_for(source, tmp_path, target, connection="TARGET", schema="NOPE").prepare()
    assert any("schema NOPE does not exist" in i.message for i in issues if i.is_error)


def test_two_tables_with_one_target_are_refused(tmp_path, source):
    data = job(schema="QA").to_dict()
    data["tables"][0]["target"] = {"table": "SAME"}
    data["tables"][1]["target"] = {"table": "SAME"}
    loader = Loader(Job.from_dict(data), source, make_env(), tmp_path, confirm_clear=True)
    assert any("also the target" in i.message for i in loader.prepare() if i.is_error)


def test_check_target_generates_nothing(tmp_path, source, target):
    loader = loader_for(source, tmp_path, target, connection="TARGET", schema="QA")
    loader.check_target()
    assert loader.runner is None and loader.target_exists == {"SRC.PARENT": False, "SRC.CHILD": False}
    assert "ALTER TABLE" in loader.target_ddl()


def test_parallel_load_waits_for_new_parents(tmp_path, source, target):
    data = job(connection="TARGET", schema="QA").to_dict()
    data["load_method"], data["parallel_connections"], data["batch_size"] = "parallel", 3, 2

    def another():
        extra = FakeSqlServer({}, tmp_path / "target.sqlite", create=False, name="TARGET")
        extra.connect()
        return extra

    loader = Loader(Job.from_dict(data), source, make_env(), tmp_path, confirm_clear=True, target_adapter=target,
                    connection_factory=another)
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    assert report.status == "done", report.message
    assert report.tables["SRC.CHILD"].rejected == 0 and len(target.rows("QA", "CHILD")) == 6


def test_bulk_writes_the_ddl_and_creates_nothing(tmp_path, source, target):
    data = job(connection="TARGET", schema="QA").to_dict()
    data["load_method"] = "bulk"
    loader = Loader(Job.from_dict(data), source, make_env(), tmp_path, confirm_clear=True, target_adapter=target,
                    bulk_dir=tmp_path / "bulk")
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    assert report.status == "done", report.message
    assert not target.table_exists("QA", "PARENT")
    assert any(p.endswith("create_tables.sql") for p in report.extra_files)
    assert any("do not exist yet" in i.message for i in report.issues)


def test_job_settings():
    saved = job(connection="T", schema="QA", if_exists="append").to_dict()
    assert saved["target"]["if_exists"] == "append"
    assert Job.from_dict(saved).target["schema"] == "QA"
    assert "target" not in Job.from_dict({**saved, "target": {}}).to_dict()
    with pytest.raises(ConfigError, match="if_exists"):
        Job.from_dict({**saved, "target": {"if_exists": "drop"}})
