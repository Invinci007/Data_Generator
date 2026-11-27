from tdg.prereq import best_odbc_driver, connection_hint, format_report, run_checks


def test_run_checks_reports_every_database(root):
    results = run_checks(root)
    names = [r.name for r in results]
    assert names[0] == "Python"
    assert any("oracledb" in n for n in names)
    assert any("ibm_db" in n for n in names)
    assert any("pyodbc" in n for n in names)
    report = format_report(results)
    assert "Prerequisite check" in report
    for r in results:
        if not r.ok and r.guide:
            assert r.guide.splitlines()[0] in report


def test_best_odbc_driver_preference():
    assert best_odbc_driver(["SQL Server", "ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server"]) \
        == "ODBC Driver 18 for SQL Server"
    assert best_odbc_driver(["SQL Server"]) == "SQL Server"
    assert best_odbc_driver(["PostgreSQL Unicode"]) is None


def test_connection_hints():
    assert "Instant Client" in connection_hint("oracle", Exception("DPI-1047: Cannot locate a 64-bit Oracle Client"))
    assert "ODBC Driver 18" in connection_hint("sqlserver", Exception("[IM002] Data source name not found"))
    assert connection_hint("oracle", Exception("ORA-01017: invalid username/password")) == ""
