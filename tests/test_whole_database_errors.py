"""A full tablespace or a lost connection stops the run, instead of rejecting every row one by one."""
import pytest

from tdg.adapters.base import LoadResult, whole_database_problem
from tdg.explain import guidance

from .fake_adapter import SqliteAdapter
from .test_loader import CUSTOMER, example, make_loader, run, specs_from

FULL = "ORA-01653: unable to extend table ARAVIND.T by 8192 in tablespace USERS"


@pytest.mark.parametrize("message", [
    FULL, "ORA-01654: unable to extend index", "ORA-30036: unable to extend segment", "ORA-01536: space quota exceeded",
    "ORA-03113: end-of-file on communication channel", "DPY-4011: the database or network closed the connection",
    "Could not allocate space for object 'dbo.T' in database 'X' because the 'PRIMARY' filegroup is full. (1105)",
    "The transaction log for database 'X' is full due to 'LOG_BACKUP'. (9002)",
    "[08S01] Communication link failure", "SQL0289N Unable to allocate new pages in table space",
    "SQL30081N A communication error has been detected"])
def test_whole_database_errors_are_recognised(message):
    assert whole_database_problem(message)


@pytest.mark.parametrize("message", [
    "ORA-00001: unique constraint violated", "ORA-12899: value too large for column", "ORA-01400: cannot insert NULL",
    "Violation of PRIMARY KEY constraint. (2627)", "SQL0803N One or more values", "1105 rows loaded", ""])
def test_row_errors_are_not(message):
    assert not whole_database_problem(message)


class FullDatabase(SqliteAdapter):
    """Every batch fails the way Oracle does when the tablespace is full."""

    def __init__(self, *args, batch_error=FULL, row_error=FULL, **kw):
        super().__init__(*args, **kw)
        self.batch_error, self.row_error = batch_error, row_error
        self.row_calls = 0

    def insert_batch(self, schema, table, columns, params):
        raise RuntimeError(self.batch_error)

    def insert_rows_one_by_one(self, schema, table, columns, params):
        self.row_calls += 1
        return LoadResult(inserted=0, rejected=[(i, self.row_error) for i in range(len(params))])


def database(**kw):
    adapter = FullDatabase(specs_from(example()), **kw)
    adapter.connect()
    return adapter


@pytest.mark.parametrize("on_error", ["continue", "limit"])
def test_a_full_tablespace_stops_the_run_without_retrying_rows(tmp_path, on_error):
    adapter = database()
    report, _ = run(dict(example(), on_error=on_error), adapter, tmp_path)
    assert report.status == "failed"
    assert "cannot take more rows" in report.message and "ORA-01653" in report.message
    assert adapter.row_calls == 0
    assert report.tables[CUSTOMER].rejected == 0 and not report.tables[CUSTOMER].reject_file
    advice = guidance(report.message)
    assert "Fix the cause first" in advice and "tablespace" in advice


def test_found_while_retrying_rows_it_also_stops(tmp_path):
    adapter = database(batch_error="ORA-00001: unique constraint violated")
    report, _ = run(dict(example(), on_error="continue"), adapter, tmp_path)
    assert report.status == "failed" and "cannot take more rows" in report.message
    assert adapter.row_calls == 1  # the first batch only


def test_parallel_load_methods_stop_too(tmp_path):
    adapter = database()
    data = dict(example(), on_error="continue", load_method="background")
    loader = make_loader(data, adapter, tmp_path)
    loader.connection_factory = lambda: database()
    assert not [i for i in loader.prepare() if i.is_error]
    report = loader.run()
    assert report.status == "failed" and "cannot take more rows" in report.message


def test_row_by_row_stops_at_the_first_whole_database_error():
    class Cursor:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, row):
            self.calls += 1
            raise RuntimeError(FULL)

        def close(self):
            pass

    adapter = SqliteAdapter(specs_from(example()))
    adapter.connect()
    cursor = Cursor()
    adapter.conn = type("Conn", (), {"cursor": lambda self: cursor})()
    result = adapter.insert_rows_one_by_one("CORE", "CUSTOMER", ["CUST_ID"], [(1,), (2,), (3,)])
    assert cursor.calls == 1 and len(result.rejected) == 1
