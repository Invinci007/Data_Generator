import json
import re
from copy import deepcopy

import pytest

from tdg.engine import checksums
from tdg.engine.errors import ConfigError
from tdg.engine.generator import JobRunner, specs_from_job
from tdg.engine.job import Job
from tdg.engine.planner import table_order

from .conftest import ROOT, make_env


def load_example():
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        return json.load(f)


def run(data, seed=None):
    job = Job.from_dict(data)
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=seed or job.seed)
    runner = JobRunner(job, env, specs_from_job(job))
    out = {}
    for plan, batch in runner.run():
        out.setdefault(plan.name, []).extend(batch)
    return out, runner


@pytest.fixture(scope="module")
def example_rows():
    return run(load_example())


def test_example_has_no_validation_errors(example_rows):
    _, runner = example_rows
    assert [i for i in runner.issues if i.is_error] == []


def test_full_name_matches_first_and_last(example_rows):
    rows, _ = example_rows
    for r in rows["CORE.CUSTOMER"]:
        assert r["FULL_NAME"] == f"{r['FIRST_NAME']} {r['LAST_NAME']}"


def test_email_derived_from_person_and_unique(example_rows):
    rows, _ = example_rows
    emails = [r["EMAIL"] for r in rows["CORE.CUSTOMER"]]
    assert len(set(emails)) == len(emails)
    for r in rows["CORE.CUSTOMER"]:
        assert r["EMAIL"].startswith(f"{r['FIRST_NAME'].lower()}.")


def test_address_fields_come_from_one_record(example_rows):
    rows, _ = example_rows
    records = set()
    with open(ROOT / "dictionaries" / "default_IN" / "addresses.csv", encoding="utf-8") as f:
        next(f)
        for line in f:
            parts = line.strip().split(",")
            records.add((parts[4], parts[5], parts[6]))
    for r in rows["CORE.CUSTOMER"]:
        assert (r["CITY"], r["STATE"], r["PIN_CODE"]) in records


def test_conditional_rule_and_dependent_date(example_rows):
    rows, _ = example_rows
    for r in rows["CORE.CUSTOMER"]:
        if r["STATUS"] != "CLOSED":
            assert r["CLOSED_ON"] is None
        else:
            assert r["CLOSED_ON"] > r["OPENED_ON"]


def test_generated_and_omitted_columns_not_output(example_rows):
    rows, _ = example_rows
    assert "ROW_VERSION" not in rows["CORE.CUSTOMER"][0]
    assert "CREATED_AT" not in rows["CORE.CUSTOMER"][0]


def test_children_reference_parents_and_copy_entity(example_rows):
    rows, _ = example_rows
    customers = {r["CUST_ID"]: r for r in rows["CORE.CUSTOMER"]}
    accounts = rows["CORE.ACCOUNT"]
    assert len(customers) <= len(accounts) <= 3 * len(customers)
    for a in accounts:
        assert a["CUST_ID"] in customers
        assert a["HOLDER_NAME"] == customers[a["CUST_ID"]]["FULL_NAME"]
        assert a["ACCT_NO"].startswith(a["BRANCH_CODE"])
        assert checksums.luhn_check_digit(a["ACCT_NO"][:-1]) == a["ACCT_NO"][-1]
        assert a["INTEREST"] == (a["BALANCE"] * 35 / 1000).quantize(a["INTEREST"])
        assert len(a["CARD_CVV"]) == (4 if a["CARD_TYPE"] == "AMERICAN EXPRESS" else 3)
        assert a["CARD_TYPE"] == {"4": "VISA", "5": "MASTERCARD", "2": "MASTERCARD", "3": "AMERICAN EXPRESS"}[
            a["CARD_NO"][0]]
    assert len({a["ACCT_NO"] for a in accounts}) == len(accounts)


def test_formats(example_rows):
    rows, _ = example_rows
    for r in rows["CORE.CUSTOMER"]:
        assert re.fullmatch(r"\+91[6-9]\d{9}", r["MOBILE"])
        assert re.fullmatch(r"CIF\d{10}", r["CIF_NO"])
        assert checksums.verhoeff_valid(r["AADHAAR_NO"].replace(" ", ""))


def test_same_seed_same_data(example_rows):
    rows, _ = example_rows
    again, _ = run(load_example())
    assert again == rows
    different, _ = run(load_example(), seed=99)
    assert different != rows


def test_not_null_column_must_be_selected():
    data = load_example()
    del data["tables"][0]["columns"]["STATUS"]
    with pytest.raises(ConfigError, match="STATUS"):
        run(data)


def test_unique_value_space_too_small():
    data = load_example()
    data["tables"][0]["columns"]["CIF_NO"] = {"policy": "regex", "pattern": "[0-9]{2}"}
    with pytest.raises(ConfigError, match="value space"):
        run(data)


def test_dependency_cycle_detected():
    data = load_example()
    cols = data["tables"][0]["columns"]
    cols["OPENED_ON"] = {"policy": "dependent_date", "base": "CLOSED_ON"}
    with pytest.raises(ConfigError, match="cycle"):
        run(data)


def test_unsafe_expression_rejected():
    data = load_example()
    data["tables"][1]["columns"]["INTEREST"] = {"policy": "expression", "expr": "__import__('os').system('x')"}
    with pytest.raises(ConfigError):
        run(data)


def test_number_too_large_for_the_column_is_reported():
    data = load_example()  # INTEREST is DECIMAL(15,2): 13 digits before the point at most
    data["tables"][1]["columns"]["INTEREST"] = {"policy": "expression", "expr": "BALANCE + 10000000000000"}
    with pytest.raises(ConfigError, match=r"INTEREST: .* does not fit DECIMAL\(15,2\) \(largest 9999999999999.99\)"):
        run(data)


def test_table_order_parents_first():
    data = load_example()
    data["tables"].reverse()
    job = Job.from_dict(data)
    assert [t.name for t in table_order(job)] == ["CORE.CUSTOMER", "CORE.ACCOUNT"]


def test_template_round_trip_and_migration(tmp_path):
    job = Job.from_dict(load_example())
    path = tmp_path / "job.json"
    job.save(path)
    again = Job.load(path)
    assert again.to_dict() == job.to_dict()
    old = deepcopy(load_example())
    old.pop("template_version")
    old["load_mode"] = "truncate"
    migrated = Job.from_dict(old)
    assert migrated.load_mode == "clear_and_insert"
    assert all(t.clear.enabled for t in migrated.tables)


def test_preview_limits_rows():
    job = Job.from_dict(load_example())
    runner = JobRunner(job, make_env(), specs_from_job(job))
    preview = runner.preview(5)
    assert len(preview["CORE.CUSTOMER"]) == 5
    assert 1 <= len(preview["CORE.ACCOUNT"]) <= 5
