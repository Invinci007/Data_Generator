"""WHEN ... THEN rules text, and Pause / Resume / Cancel during a load."""
import threading
import time

from tdg.engine.rules_text import format_rules, parse_rules

from .fake_adapter import SqliteAdapter
from .test_loader import CUSTOMER, example, make_loader, specs_from

COLUMNS = {"STATUS", "CLOSED_ON", "COUNTRY", "NATIONAL_ID", "LIMIT", "CODE"}


def test_parse_spec_examples():
    text = """
    # comments and blank lines are ignored
    WHEN COUNTRY = 'US' THEN NATIONAL_ID USE policy=SSN
    WHEN COUNTRY = 'IN' THEN NATIONAL_ID USE policy=regex pattern=[A-Z]{5}[0-9]{4}[A-Z]
    when status != 'CLOSED' then closed_on = null
    WHEN STATUS != 'CLOSED' THEN LIMIT = 0
    """
    rules, errors = parse_rules(text, COLUMNS)
    assert errors == []
    assert rules[0] == {"when": "COUNTRY = 'US'",
                        "then": {"NATIONAL_ID": {"policy": "national_id", "country": "US"}}}
    assert rules[1]["then"]["NATIONAL_ID"] == {"policy": "regex", "pattern": "[A-Z]{5}[0-9]{4}[A-Z]"}
    assert rules[2] == {"when": "status != 'CLOSED'", "then": {"CLOSED_ON": {"policy": "constant", "value": None}}}
    assert rules[3]["then"]["LIMIT"] == {"policy": "constant", "value": "0"}


def test_is_null_conditions():
    rules, errors = parse_rules("WHEN CODE IS NULL THEN LIMIT = 0\nWHEN CODE IS NOT NULL THEN LIMIT = 1", COLUMNS)
    assert errors == [] and len(rules) == 2
    from tdg.engine.expr import SafeExpression
    assert SafeExpression("CODE IS NULL").evaluate({"CODE": None}) is True
    assert SafeExpression("CODE IS NOT NULL AND STATUS = 'A'").evaluate({"CODE": 1, "STATUS": "A"}) is True


def test_values_follow_parameter_types():
    rules, errors = parse_rules(
        "WHEN CODE = 'Z' THEN CODE USE policy=regex pattern=123 null_pct=5 unique=true\n"
        "WHEN CODE = 'A' THEN LIMIT USE policy=integer min=10 max=20\n"
        "WHEN CODE = 'B' THEN STATUS USE policy=value_list values='A:70,B:30'\n"
        "WHEN CODE = 'C' THEN CODE USE policy=regex pattern='\\d{3} [A-Z]'", COLUMNS)
    assert errors == []
    assert rules[0]["then"]["CODE"] == {"policy": "regex", "pattern": "123", "null_pct": 5.0, "unique": True}
    assert rules[1]["then"]["LIMIT"] == {"policy": "integer", "min": 10, "max": 20}
    assert rules[2]["then"]["STATUS"]["values"] == "A:70,B:30"
    assert rules[3]["then"]["CODE"]["pattern"] == "\\d{3} [A-Z]"


def test_merging_and_duplicates():
    rules, errors = parse_rules("WHEN STATUS = 'X' THEN CLOSED_ON = NULL\n"
                                "WHEN  STATUS = 'X'  THEN LIMIT = 5\n"
                                "WHEN STATUS = 'X' THEN LIMIT = 6", COLUMNS)
    assert len(rules) == 1 and set(rules[0]["then"]) == {"CLOSED_ON", "LIMIT"}
    assert rules[0]["then"]["LIMIT"] == {"policy": "constant", "value": "5"}
    assert [e.line for e in errors] == [3]


def test_errors_carry_line_numbers():
    text = ("IF X THEN Y = 1\n"
            "WHEN STATUS = 'A' CLOSED_ON = NULL\n"
            "WHEN STATUS = 'A' THEN NOPE = NULL\n"
            "WHEN STATUS = 'A' THEN CLOSED_ON USE policy=nope\n"
            "WHEN __import__('os') THEN CLOSED_ON = NULL\n"
            "WHEN STATUS = 'A' THEN CLOSED_ON USE pattern=x\n"
            "WHEN STATUS = 'THEN' THEN CLOSED_ON = NULL")
    rules, errors = parse_rules(text, COLUMNS)
    assert [e.line for e in errors] == [1, 2, 3, 4, 5, 6]
    assert rules == [{"when": "STATUS = 'THEN'", "then": {"CLOSED_ON": {"policy": "constant", "value": None}}}]


def test_format_round_trip_and_json_fallback():
    rules = [
        {"when": "STATUS != 'CLOSED'", "then": {"CLOSED_ON": {"policy": "constant", "value": None}}},
        {"when": "COUNTRY = 'IN'", "then": {"NATIONAL_ID": {"policy": "regex", "pattern": "[A-Z]{5} x",
                                                            "unique": True, "null_pct": 2.5}}},
        {"when": "CODE = 'O''B'", "then": {"STATUS": {"policy": "constant", "value": "it's"}}},
    ]
    text = format_rules(rules)
    again, errors = parse_rules(text, COLUMNS)
    assert errors == [] and again == rules
    json_rules, errors = parse_rules('[{"when": "A = 1", "then": {}}]')
    assert errors == [] and json_rules == [{"when": "A = 1", "then": {}}]


def _loader(tmp_path, pause=None, cancel=None):
    data = example(rows=400)
    data["batch_size"] = 50
    adapter = SqliteAdapter(specs_from(data))
    adapter.connect()
    loader = make_loader(data, adapter, tmp_path)
    if pause is not None:
        loader.pause = pause
    if cancel is not None:
        loader.cancel = cancel
    assert not [i for i in loader.prepare() if i.is_error]
    return loader, adapter


def test_pause_commits_then_resumes(tmp_path):
    pause = threading.Event()
    pause.set()
    loader, adapter = _loader(tmp_path, pause=pause)
    threading.Timer(0.5, pause.clear).start()
    started = time.time()
    report = loader.run()
    assert report.status == "done" and time.time() - started >= 0.5
    assert report.tables[CUSTOMER].inserted == 400 == adapter.count(CUSTOMER)


def test_cancel_while_paused(tmp_path):
    pause, cancel = threading.Event(), threading.Event()
    pause.set()
    loader, adapter = _loader(tmp_path, pause=pause, cancel=cancel)
    threading.Timer(0.3, cancel.set).start()
    report = loader.run()
    assert report.status == "cancelled"
    assert report.tables[CUSTOMER].inserted == 0 == adapter.count(CUSTOMER)
