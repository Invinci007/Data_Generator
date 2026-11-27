"""Flat files (format, type detection, adapter), SQL scripts, data profile and the compare engine."""
import json
from datetime import date
from decimal import Decimal

import pytest

from tdg.adapters import create_adapter
from tdg.adapters.base import AdapterError, ConnectionProfile
from tdg.adapters.odbc import canonical_type
from tdg.compare import FileSide, TableSide, compare, normalise, write_report
from tdg.connections import resolve_password
from tdg.engine.errors import ConfigError, ExpressionError
from tdg.engine.expr import SafeExpression
from tdg.engine.file_run import write_files
from tdg.engine.file_writer import CsvWriter
from tdg.engine.flatfile import FlatFileFormat, file_columns, infer_columns, preview_lines, read_rows
from tdg.engine.generator import JobRunner, specs_from_job
from tdg.engine.job import Job
from tdg.engine.model import Column, TableSpec
from tdg.engine.profiler import TableProfiler, profile_rows, write_profile_csv
from tdg.engine.sql_script import column_type, convert_file, create_table_sql, sql_literal
from tdg.loader import Loader

from .conftest import ROOT, make_env
from .fake_adapter import SqliteAdapter


def write(path, text):
    path.write_bytes(text.encode("utf-8"))
    return path


def flat_adapter(folder, output="", **options):
    profile = ConnectionProfile("FILES_TEST", "flatfile", host=str(output), database=str(folder), options=options)
    adapter = create_adapter(profile)
    adapter.connect()
    return adapter


# --- format and reading -----------------------------------------------------------------------------------

def test_read_with_qualifier_null_and_skip(tmp_path):
    path = write(tmp_path / "a.txt", 'junk line\nID|NAME|CITY\n1|"Rao, A|B"|NA\n2|Lee\n')
    fmt = FlatFileFormat.from_options({"delimiter": "pipe", "null_text": "NA", "skip_rows": 1})
    assert file_columns(path, fmt) == ["ID", "NAME", "CITY"]
    assert list(read_rows(path, fmt)) == [["1", "Rao, A|B", None], ["2", "Lee", None]]  # short row is padded
    assert "Rao, A|B" in preview_lines(path, fmt)


def test_no_header_no_qualifier_and_trim(tmp_path):
    path = write(tmp_path / "b.dat", ' 1 ;"x"\n2;y\n')
    fmt = FlatFileFormat(delimiter=";", qualifier="", header=False, trim=True)
    assert file_columns(path, fmt) == ["COL1", "COL2"]
    assert list(read_rows(path, fmt)) == [["1", '"x"'], ["2", "y"]]


def test_duplicate_and_empty_header_names(tmp_path):
    path = write(tmp_path / "c.csv", "A,a,\n1,2,3\n")
    assert file_columns(path, FlatFileFormat()) == ["A", "a_2", "COL3"]


@pytest.mark.parametrize("options", [{"delimiter": "||"}, {"qualifier": "ab"}, {"delimiter": ",", "qualifier": ","},
                                     {"quote_style": "maybe"}, {"line_ending": "cr"}, {"encoding": "nope"},
                                     {"skip_rows": -1}])
def test_bad_format_is_refused(options):
    with pytest.raises(ConfigError):
        FlatFileFormat.from_options(options)


def test_type_detection_keeps_codes_as_text(tmp_path):
    path = write(tmp_path / "t.csv", "ID,PRICE,ZIP,DAY,AT,NOTE,BLANK\n"
                                     "1,1.50,01234,2024-01-02,2024-01-02 03:04:05,x,\n"
                                     "22,10,560038,2024-02-30,2024-01-03 00:00:00,long text,\n")
    kinds = {c.name: c for c in infer_columns(path, FlatFileFormat())}
    assert kinds["ID"].type == "INTEGER" and kinds["ID"].precision == 2 and not kinds["ID"].nullable
    assert kinds["PRICE"].type == "DECIMAL" and kinds["PRICE"].scale == 2
    assert kinds["ZIP"].type == "STRING"  # the leading zero would be lost as a number
    assert kinds["DAY"].type == "STRING"  # 30 February is not a date
    assert kinds["AT"].type == "TIMESTAMP"
    assert kinds["NOTE"].type == "STRING" and kinds["NOTE"].length == 10
    assert kinds["BLANK"].type == "STRING" and kinds["BLANK"].nullable
    with pytest.raises(ConfigError, match="empty"):
        infer_columns(write(tmp_path / "e.csv", ""), FlatFileFormat())


def test_writer_uses_the_format(tmp_path):
    fmt = FlatFileFormat(delimiter="tab", quote_style="all", line_ending="lf", null_text="NULL", extension="txt")
    with CsvWriter(tmp_path, fmt) as writer:
        writer.write("CORE.T", ["A", "B"], [{"A": 1, "B": None}])
    assert writer.path_for("CORE.T").name == "core_t.txt"
    assert (tmp_path / "core_t.txt").read_bytes() == b'"A"\t"B"\n"1"\t"NULL"\n'


# --- flat file adapter --------------------------------------------------------------------------------------

def test_adapter_lists_and_reads_files(tmp_path):
    write(tmp_path / "people.csv", "ID,CITY\n1,Chennai\n2,Mumbai\n2,Mumbai\n,Pune\n")
    write(tmp_path / "my.data.txt", "A\n1\n")
    write(tmp_path / "skip.log", "A\n1\n")
    adapter = flat_adapter(tmp_path)
    assert adapter.list_schemas() == ["FILES"]
    assert {t for _, t, _ in adapter.list_tables("FILES")} == {"people", "my_data"}
    assert [t for _, t, _ in adapter.list_tables("FILES", "%PEO%")] == ["people"]
    spec = adapter.get_table_spec("FILES.PEOPLE")
    assert spec.name == "FILES.people" and spec.primary_key == []
    id_column = spec.find("ID")
    assert id_column.type == "INTEGER" and id_column.nullable and id_column.precision is None
    assert spec.find("CITY").length >= 100
    assert adapter.row_count("FILES", "people") == 4 and adapter.has_rows("FILES", "people")
    assert adapter.max_value("FILES", "people", "ID") == Decimal(2)
    assert adapter.fetch_existing_values("FILES", "people", ["CITY"]) == [("Chennai",), ("Mumbai",), ("Pune",)]
    with pytest.raises(AdapterError):
        adapter.resolve("FILES.missing")


def test_adapter_commit_rollback_and_clear(tmp_path):
    source = write(tmp_path / "t.csv", "ID,CITY,NOTE\n1,Chennai,x\n")
    adapter = flat_adapter(tmp_path)
    adapter.insert_batch("FILES", "t", ["ID", "CITY"], [(2, "Pune")])
    adapter.rollback()
    adapter.commit()
    assert adapter.row_count("FILES", "t") == 1
    adapter.insert_batch("FILES", "t", ["CITY", "ID"], [("Delhi", 3)])
    adapter.commit()
    assert list(read_rows(source, adapter.fmt)) == [["1", "Chennai", "x"], ["3", "Delhi", None]]
    with pytest.raises(AdapterError, match="no column"):
        adapter.insert_batch("FILES", "t", ["ID", "OTHER"], [(4, "x")])
    removed, method = adapter.clear_table("FILES", "t")
    assert removed == 2 and "bak" in method
    assert source.read_text(encoding="utf-8").strip() == "ID,CITY,NOTE"
    assert (tmp_path / "t.csv.bak").exists()


def test_generate_into_a_flat_file_folder(tmp_path):
    source_dir, out_dir = tmp_path / "in", tmp_path / "out"
    source_dir.mkdir()
    source = write(source_dir / "people.csv", "ID,CITY\n1,Chennai\n2,Mumbai\n")
    adapter = flat_adapter(source_dir, out_dir)
    job = Job.from_dict({"tables": [{"name": "FILES.people", "rows": 3, "columns": {
        "ID": {"policy": "sequence", "start": "10"}, "CITY": {"policy": "constant", "value": "Pune"}}}],
        "seed": 1, "country": "IN", "dictionary_profile": "default_IN", "reference_date": "2026-01-01"})
    loader = Loader(job, adapter, make_env(), tmp_path, confirm_clear=True)
    issues = loader.prepare()
    assert not [i for i in issues if i.is_error]
    report = loader.run()
    assert report.status == "done" and report.tables["FILES.PEOPLE"].inserted == 3
    assert source.read_text(encoding="utf-8").count("\n") == 3  # the source file is untouched
    written = list(read_rows(out_dir / "people.csv", FlatFileFormat()))
    assert written == [["10", "Pune"], ["11", "Pune"], ["12", "Pune"]]
    profile = report.profiles[0]
    city = next(c for c in profile.columns if c.name == "CITY")
    assert profile.rows == 3 and (city.distinct, city.duplicates, city.unique) == (1, 2, 0)
    assert report.profile_file.endswith("profile.csv")


def test_flat_files_need_no_password():
    assert resolve_password(ConnectionProfile("F", "flatfile")) == ""
    assert resolve_password(ConnectionProfile("O", "odbc")) == ""  # a DSN holds its own login


def test_flat_file_needs_a_folder(tmp_path):
    with pytest.raises(AdapterError, match="folder"):
        create_adapter(ConnectionProfile("F", "flatfile")).connect()
    with pytest.raises(AdapterError, match="not found"):
        flat_adapter(tmp_path / "missing")


def test_odbc_type_map():
    assert canonical_type(12) == "STRING" and canonical_type(-9) == "STRING" and canonical_type(4) == "INTEGER"
    assert canonical_type(3) == "DECIMAL" and canonical_type(8) == "FLOAT" and canonical_type(91) == "DATE"
    assert canonical_type(93) == "TIMESTAMP" and canonical_type(-7) == "BOOLEAN" and canonical_type(-11) == "UUID"
    with pytest.raises(AdapterError, match="DSN|pyodbc"):
        create_adapter(ConnectionProfile("O", "odbc")).connect()


# --- SQL scripts --------------------------------------------------------------------------------------------

def test_sql_literals_per_database():
    text = Column("T")
    assert sql_literal(None, text, "oracle") == "NULL"
    assert sql_literal("O'Neil", text, "oracle") == "'O''Neil'"
    assert sql_literal("O'Neil", text, "sqlserver") == "N'O''Neil'"
    assert sql_literal("12.50", Column("N", "DECIMAL"), "db2") == "12.50"
    assert sql_literal("abc", Column("N", "DECIMAL"), "db2") == "'abc'"
    assert sql_literal(Decimal("1.50"), Column("N", "DECIMAL"), "oracle") == "1.50"
    assert sql_literal(date(2024, 1, 2), Column("D", "DATE"), "oracle") == "DATE '2024-01-02'"
    assert sql_literal("2024-01-02", Column("D", "DATE"), "sqlserver") == "'2024-01-02'"
    assert sql_literal("2024-01-02 03:04:05", Column("S", "TIMESTAMP"), "oracle") == "TIMESTAMP '2024-01-02 03:04:05'"
    assert sql_literal(True, Column("B", "BOOLEAN"), "oracle") == "1"
    assert sql_literal(b"\x01\xff", Column("B", "BINARY"), "sqlserver") == "0x01ff"


@pytest.mark.parametrize("dialect, text, number, stamp", [
    ("oracle", "VARCHAR2(50 CHAR)", "NUMBER(19)", "TIMESTAMP"),
    ("sqlserver", "NVARCHAR(50)", "BIGINT", "DATETIME2"),
    ("db2", "VARCHAR(50)", "BIGINT", "TIMESTAMP")])
def test_column_types_per_database(dialect, text, number, stamp):
    assert column_type(Column("A", "STRING", length=50), dialect) == text
    assert column_type(Column("A", "INTEGER"), dialect) == number
    assert column_type(Column("A", "TIMESTAMP"), dialect) == stamp
    assert "18,2" in column_type(Column("A", "DECIMAL", precision=7, scale=2), dialect)


def test_create_table_keeps_key_and_not_null():
    spec = TableSpec("CORE.T", [Column("ID", "INTEGER", nullable=False), Column("N", "STRING", length=10)], ["ID"])
    sql = create_table_sql(spec, "oracle")
    assert sql.startswith('CREATE TABLE "CORE"."T" (')
    assert '"ID" NUMBER(19) NOT NULL' in sql and 'PRIMARY KEY ("ID")' in sql
    assert "[S].[T]" in create_table_sql(spec, "sqlserver", "S")
    with pytest.raises(ConfigError):
        create_table_sql(spec, "mysql")


def test_convert_file_to_ddl_and_dml(tmp_path):
    path = write(tmp_path / "my file.csv", "ID,NAME,AMT\n1,O'Neil,1.5\n2,,2\n3,Lee,3\n")
    result = convert_file(path, FlatFileFormat(), tmp_path / "sql", "oracle", primary_key=["id"], commit_every=2)
    assert result.rows == 3 and {p.name for p in result.paths} == {"my_file_ddl.sql", "my_file_dml.sql"}
    ddl = (tmp_path / "sql" / "my_file_ddl.sql").read_text(encoding="utf-8")
    assert 'CREATE TABLE "MY_FILE"' in ddl and 'PRIMARY KEY ("ID")' in ddl and '"ID" NUMBER(19) NOT NULL' in ddl
    dml = (tmp_path / "sql" / "my_file_dml.sql").read_text(encoding="utf-8").splitlines()
    assert dml[0] == "SET DEFINE OFF;"
    assert dml[1] == """INSERT INTO "MY_FILE" ("ID", "NAME", "AMT") VALUES (1, 'O''Neil', 1.5);"""
    assert dml[2] == """INSERT INTO "MY_FILE" ("ID", "NAME", "AMT") VALUES (2, NULL, 2);"""
    assert dml.count("COMMIT;") == 2 and dml[-1] == "COMMIT;"
    with pytest.raises(ConfigError, match="no column"):
        convert_file(path, FlatFileFormat(), tmp_path, "oracle", primary_key=["NOPE"])
    with pytest.raises(ConfigError, match="DDL, DML"):
        convert_file(path, FlatFileFormat(), tmp_path, "oracle", ddl=False, dml=False)


def test_file_run_writes_format_scripts_and_profile(tmp_path):
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        data = json.load(f)
    data["file_format"] = {"delimiter": "|", "extension": "txt"}
    data["sql_script"] = {"dialect": "sqlserver", "ddl": True, "dml": True, "commit_every": 10}
    job = Job.from_dict(data)
    assert Job.from_dict(job.to_dict()).sql_script["dialect"] == "sqlserver"  # saved with the job
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    result = write_files(job, JobRunner(job, env, specs_from_job(job)), tmp_path)
    assert "|" in (tmp_path / "core_customer.txt").read_text(encoding="utf-8").splitlines()[0]
    assert {p.name for p in result.sql_paths} >= {"core_customer_ddl.sql", "core_customer_dml.sql"}
    dml = (tmp_path / "core_customer_dml.sql").read_text(encoding="utf-8")
    assert "INSERT INTO [CORE].[CUSTOMER]" in dml and "GO" in dml
    assert result.profilers["CORE.CUSTOMER"].rows == result.counts["CORE.CUSTOMER"]


def test_file_run_can_be_stopped(tmp_path):
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        job = Job.from_dict(json.load(f))
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    result = write_files(job, JobRunner(job, env, specs_from_job(job)), tmp_path, keep_going=lambda: False)
    assert result.stopped and not result.counts


# --- data profile -------------------------------------------------------------------------------------------

def test_profile_counts(tmp_path):
    rows = [{"ID": 1, "CITY": "Pune", "AMT": Decimal("10")}, {"ID": 2, "CITY": "Pune", "AMT": Decimal("20")},
            {"ID": 3, "CITY": None, "AMT": None}, {"ID": 3, "CITY": "Goa", "AMT": None}]
    t = profile_rows("T", rows, {"ID": "INTEGER"})
    by_name = {c.name: c for c in t.columns}
    i, c, a = by_name["ID"], by_name["CITY"], by_name["AMT"]
    assert (t.rows, t.duplicate_rows) == (4, 0)
    assert (i.type, i.distinct, i.unique, i.duplicates, i.minimum, i.maximum) == ("INTEGER", 3, 2, 1, 1, 3)
    assert (c.nulls, c.null_pct, c.distinct, c.unique, c.duplicates) == (1, 25.0, 2, 1, 1)
    assert (c.min_length, c.max_length, c.top_values[0]) == (3, 4, ("Pune", 2))
    assert c.top_pattern.startswith("Aaaa")
    assert a.mean == pytest.approx(15) and a.stddev == pytest.approx(5)
    assert profile_rows("T", [dict(rows[0]), dict(rows[0])]).duplicate_rows == 1
    cells = c.cells()
    assert cells[0] == "CITY" and cells[3] == "1" and cells[4] == "25.0"
    path = tmp_path / "p.csv"
    write_profile_csv(path, [t])
    assert "CITY" in path.read_text(encoding="utf-8")


def test_profile_limits_memory(monkeypatch):
    monkeypatch.setattr("tdg.engine.profiler.MAX_DISTINCT", 2)
    profiler = TableProfiler("T", [("A", "")])
    profiler.add({"A": n} for n in range(5))
    column = profiler.result().columns[0]
    assert column.capped and column.distinct == 2 and column.unique is None and column.duplicates is None
    assert column.cells()[5] == "2+" and column.cells()[6] == "?"


# --- expressions used as file filters ------------------------------------------------------------------------

def test_filters_treat_numeric_text_as_numbers():
    assert SafeExpression("AMOUNT > 5").evaluate({"AMOUNT": "12"}) is True
    assert SafeExpression("5 < AMOUNT").evaluate({"AMOUNT": "12"}) is True
    assert SafeExpression("ZIP = 560038").evaluate({"ZIP": "560038"}) is True
    assert SafeExpression("CITY <> 'Pune'").evaluate({"CITY": "Goa"}) is True
    assert SafeExpression("CITY = 5").evaluate({"CITY": "Goa"}) is False
    assert SafeExpression("AMOUNT > 5").evaluate({"AMOUNT": None}) is False
    with pytest.raises(ExpressionError):
        SafeExpression("CITY > 5").evaluate({"CITY": "Goa"})


# --- compare ---------------------------------------------------------------------------------------------------

def test_normalise_makes_sources_comparable():
    assert normalise("12.50") == normalise(Decimal("12.5")) == normalise(12.5) == "12.5"
    assert normalise(7) == normalise("7") == normalise("7.0") == "7"
    assert normalise("007") == "007"  # a code, not a number
    assert normalise(date(2024, 1, 2)) == normalise("2024-01-02 00:00:00") == "2024-01-02"
    assert normalise(" x ") == "x" and normalise(" x ", trim=False) == " x "
    assert normalise("") is None and normalise("", empty_is_null=False) == ""
    assert normalise("Ab", ignore_case=True) == "AB" and normalise(0.0) == "0"


def test_compare_two_files(tmp_path):
    left = write(tmp_path / "l.csv", "ID,NAME,AMT,ONLYL\n1,Asha,1.50,a\n2,Ravi,2,b\n3,Lee,3,c\n3,Dup,3,d\n")
    right = write(tmp_path / "r.txt", "amt|ID|NAME|ONLYR\n1.5|1|Asha|x\n9|2|RAVI|y\n4|4|Kim|z\n")
    fmt = FlatFileFormat(delimiter="|")
    result = compare(FileSide(left, FlatFileFormat()), FileSide(right, fmt), ["id"])
    assert (result.left_rows, result.right_rows) == (4, 3)
    assert (result.matched, result.different, result.only_left, result.only_right) == (1, 1, 1, 1)
    assert result.duplicate_left == 1 and not result.identical
    assert result.only_left_columns == ["ONLYL"] and result.only_right_columns == ["ONLYR"]
    assert result.column_differences == {"NAME": 1, "AMT": 1}
    kinds = {d.kind for d in result.samples}
    assert kinds == {"different", "only left", "only right", "duplicate left"}
    assert next(d for d in result.samples if d.column == "AMT").left == "2"
    # options and the choice of columns change what counts as different
    result = compare(FileSide(left, FlatFileFormat()), FileSide(right, fmt), ["ID"], columns=["NAME"], ignore_case=True)
    assert (result.matched, result.different) == (2, 0)
    report = tmp_path / "report.csv"
    write_report(report, result)
    assert "only right" in report.read_text(encoding="utf-8")


@pytest.fixture
def table_side():
    spec = TableSpec("MAIN.T", [Column("ID", "INTEGER", nullable=False), Column("AMT", "DECIMAL"), Column("D", "DATE")],
                     ["ID"])
    adapter = SqliteAdapter({"T": spec})
    adapter.connect()
    for row in ((1, 12.5, "2024-01-02"), (2, 6, "2024-01-03"), (3, 1, "2024-01-04")):
        adapter.execute(f"INSERT INTO {adapter.qualified('MAIN', 'T')} VALUES (?, ?, ?)", row)
    adapter.commit()
    yield adapter
    adapter.close()


def test_compare_table_with_file_filter_and_limit(tmp_path, table_side):
    path = write(tmp_path / "f.csv", "ID,AMT,D\n1,12.50,2024-01-02\n2,5,2024-01-03\n4,1,2024-01-05\n")
    side = TableSide(table_side, "MAIN.T")
    assert side.primary_key() == ["ID"] and side.columns() == ["ID", "AMT", "D"]
    file_side = FileSide(path, FlatFileFormat())
    assert file_side.primary_key() == []
    result = compare(side, file_side, ["ID"])
    assert (result.matched, result.different, result.only_left, result.only_right) == (1, 1, 1, 1)
    assert result.column_differences == {"AMT": 1} and not result.left_limited

    # the filter reduces what is read on each side
    result = compare(TableSide(table_side, "MAIN.T", "ID <= 2"), FileSide(path, FlatFileFormat(), "ID < 3"), ["ID"])
    assert (result.left_rows, result.right_rows, result.only_left, result.only_right) == (2, 2, 0, 0)

    # the row limit is respected and reported
    result = compare(TableSide(table_side, "MAIN.T"), FileSide(path, FlatFileFormat()), ["ID"], max_rows=2)
    assert (result.left_rows, result.right_rows) == (2, 2) and result.left_limited and result.right_limited
    assert "row limit" in result.summary()


def test_compare_refuses_bad_input(tmp_path, table_side):
    path = write(tmp_path / "f.csv", "ID,AMT\n1,2\n")
    with pytest.raises(ConfigError, match="key"):
        compare(FileSide(path, FlatFileFormat()), FileSide(path, FlatFileFormat()), [])
    with pytest.raises(ConfigError, match="no column"):
        compare(FileSide(path, FlatFileFormat()), FileSide(path, FlatFileFormat()), ["NOPE"])
    with pytest.raises(ConfigError, match="no column"):
        FileSide(path, FlatFileFormat(), "NOPE = 1")
    with pytest.raises(ConfigError, match="not found"):
        FileSide(tmp_path / "missing.csv", FlatFileFormat())
    with pytest.raises(ConfigError, match=";"):
        TableSide(table_side, "MAIN.T", "1 = 1; DROP TABLE X")


def test_compare_can_be_cancelled(tmp_path):
    import threading
    path = write(tmp_path / "f.csv", "ID\n1\n2\n")
    cancel = threading.Event()
    cancel.set()
    result = compare(FileSide(path, FlatFileFormat()), FileSide(path, FlatFileFormat()), ["ID"], cancel=cancel)
    assert result.cancelled and result.left_rows == 0
