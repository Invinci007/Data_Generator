"""Errors explain themselves: why, what to do, written to the log, with no passwords or row values."""
import json
import logging
from logging.handlers import RotatingFileHandler

import pytest

from tdg.engine.errors import ConfigError, Issue
from tdg.engine.generator import JobRunner, specs_from_job
from tdg.engine.job import Job
from tdg.explain import describe, explain, guidance, hide_values, log_error, reject_reason, scrub, short_advice
from tdg.loader import RunReport, TableReport, summarise_rejects
from tdg.tdg import main

from .conftest import ROOT, make_env


@pytest.mark.parametrize("message, expected", [
    ("{{SEQ:5}} overflowed 5 digits after 99,999 rows", "stops at 99,999"),
    ("T.ID: no new unique value after 50 attempts; the value space is exhausted", "cannot make enough"),
    ("no valid row after 100 attempts", "could not build a row"),
    ("Invalid regular expression: bad", "Regex editor"),
    ("{{SEQ:n}} needs a positive width, e.g. {{SEQ:6}}", "Regex editor"),
    ("Name 'FOO' is not allowed", "Expressions allow"),
    ("'abc' is text, not a number", "arithmetic"),
    ("regex policy needs 'pattern'", "needs a setting"),
    ("value list is empty", "nothing to choose from"),
    ("C:\\data\\a.csv is empty", "no rows"),
    ("[Errno 13] Permission denied: 'a.csv'", "open in another program"),
    ("ORA-12899: value too large for column", "longer than the column"),
    ("ORA-00001: unique constraint violated", "already holds"),
    ("ORA-01017: invalid username/password", "user name or password"),
    ("DPY-6001: cannot connect", "service name"),
    ("Violation of PRIMARY KEY constraint 'PK_A'. (2627)", "already holds"),
    ("Invalid object name 'dbo.X'. (208)", "does not exist"),
    ("Login failed for user 'a'. (18456)", "user name or password"),
    ("SQL0803N  One or more values", "already holds"),
    ("SQL0204N  'A.B' is an undefined name", "does not exist"),
    ("Oracle connection failed: refused", "could not open a connection"),
    ("oracledb is not installed (no module)", "Prerequisites"),
    ("Cannot read x.json: bad", "could not be used"),
    ("T: 2000 rejected rows exceed max_errors (1000); see r.csv", "Too many rows"),
])
def test_a_message_gets_the_right_explanation(message, expected):
    assert expected in guidance(message)


@pytest.mark.parametrize("message", ["208 rows were read", "loaded 2627 rows in 515 seconds", "Saved a.txt"])
def test_numbers_in_ordinary_text_are_not_error_codes(message):
    assert explain(message) == []


def test_an_empty_value_list_is_not_an_empty_file():
    assert "no rows" not in guidance("value list is empty")


def test_at_most_three_explanations():
    assert len(explain("ORA-00001 ORA-01400 ORA-12899 ORA-01438 ORA-02291")) == 3


def test_guidance_says_why_and_lists_steps():
    text = guidance("ORA-12899: value too large")
    assert text.startswith("Why this happened:") and "What to do:" in text and "  1. " in text


def test_exceptions_fall_back_by_kind():
    assert "memory" in guidance(MemoryError())
    assert "file, folder or network" in guidance(OSError("something else"))
    assert "unexpected problem" in guidance(ValueError("boom"))


def test_the_tools_own_unmatched_error_is_left_alone():
    assert guidance(ConfigError("Choose a country")) == ""


def test_a_driver_error_is_not_called_a_problem_in_the_tool():
    driver_error = type("DatabaseError", (Exception,), {"__module__": "oracledb.exceptions"})
    assert "database refused" in guidance(driver_error("XYZ-1"))


def test_describe_puts_the_message_first():
    assert describe("ORA-00942: no table").startswith("ORA-00942: no table\n\nWhy this happened:")


@pytest.mark.parametrize("text", ["PWD=secret;UID=a", "password = 'secret' x", "Pwd={sec ret};", 'passwd:"secret"'])
def test_passwords_are_scrubbed(text):
    assert "sec" not in scrub(text) and "***" in scrub(text)


def test_values_are_hidden():
    assert "12345" not in hide_values("The duplicate key value is (12345).")
    assert "Bob" not in hide_values("Truncated value: 'Bob'.")


def test_reject_reason_is_one_short_line_without_values():
    reason = reject_reason("Violation. The duplicate key value is (12345).\nThe statement has been terminated.")
    assert "12345" not in reason and "terminated" not in reason
    assert len(reject_reason("x" * 500)) < 210


def test_log_error_writes_where_message_advice_and_details(caplog):
    with caplog.at_level(logging.ERROR, logger="tdg"):
        log_error("Preview", "ORA-00942: unique one PWD=hunter2", "Traceback line")
    text = caplog.text
    assert "[Preview] ORA-00942" in text and "What to do:" in text and "Traceback line" in text
    assert "hunter2" not in text


def test_the_same_error_is_logged_once_in_a_row(caplog):
    with caplog.at_level(logging.ERROR, logger="tdg"):
        log_error("Task", "only once please", "with traceback")
        log_error("Dialog", "only once please")
    assert len(caplog.records) == 1


def job_with_id(pattern, length=5):
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        data = json.load(f)
    data["load_mode"] = "file"
    data["tables"] = data["tables"][:1]
    table = data["tables"][0]
    table["rows"] = 5
    column = next(c for c in table["schema"]["columns"] if c["name"] == "CUST_ID")
    column.clear()
    column.update({"name": "CUST_ID", "type": "STRING", "length": length, "nullable": False})
    table["columns"]["CUST_ID"] = {"policy": "regex", "pattern": pattern}
    return data


def issues_for(data):
    job = Job.from_dict(data)
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    return JobRunner(job, env, specs_from_job(job)).plan()


def cust_id_errors(data):
    return [i for i in issues_for(data) if i.is_error and i.column == "CUST_ID"]


def test_a_sequence_cut_to_fit_a_unique_column_is_refused():
    errors = cust_id_errors(job_with_id("{{SEQ:8}}"))
    assert len(errors) == 1
    message = errors[0].message
    assert "values repeat" in message and "{{SEQ:5}}" in message and "[A-Z0-9]{5}" in message
    assert "cut" in guidance(message)


@pytest.mark.parametrize("pattern", ["{{SEQ:5}}", "{{SEQ:5}}[A-Z]{3}", "[A-Z]{5}", "AB{{SEQ:3}}"])
def test_a_sequence_that_survives_is_allowed(pattern):
    assert cust_id_errors(job_with_id(pattern)) == []


def test_a_prefix_counts():
    data = job_with_id("{{SEQ:5}}")
    data["tables"][0]["columns"]["CUST_ID"]["prefix"] = "AB"
    assert len(cust_id_errors(data)) == 1


def test_rejected_rows_are_summarised():
    table = TableReport("T", "T", rejected=3, reject_file="rejects.csv")
    table.count_rejects(["ORA-12899: value too large", "ORA-12899: value too large", "ORA-02291: no parent"])
    report = RunReport("r1", tables={"T": table}, issues=[Issue("warning", "an earlier warning")])
    summarise_rejects(report)
    first = report.issues[0]
    assert first.table == "T" and "3 rows were rejected" in first.message and "(2 rows)" in first.message
    assert "ORA-12899" in first.message and "longer than the column" in first.message
    assert "rejects.csv" in first.message and len(report.issues) == 2


def test_no_summary_without_rejects():
    report = RunReport("r1", tables={"T": TableReport("T", "T")})
    summarise_rejects(report)
    assert report.issues == []


def test_short_advice_is_reason_and_first_step():
    assert short_advice("ORA-28000: locked") == "This account is locked. Ask a DBA to unlock it."
    assert short_advice("nothing known") == ""


def _drop_file_logs(log):
    for handler in [h for h in log.handlers if isinstance(h, RotatingFileHandler)]:
        log.removeHandler(handler)
        handler.close()


def test_command_line_explains_and_logs(tmp_path, capsys):
    log = logging.getLogger("tdg")
    _drop_file_logs(log)  # another test's log file would be kept otherwise
    try:
        code = main(["--template", str(tmp_path / "missing.json"), "--base-dir", str(tmp_path)])
        assert code == 1
        err = capsys.readouterr().err
        assert err.startswith("ERROR: ") and "Traceback" not in err
        assert "missing.json" in (tmp_path / "logs" / "tdg.log").read_text(encoding="utf-8")
    finally:
        _drop_file_logs(log)
