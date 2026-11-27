import json
from copy import deepcopy

import pytest

from tdg.connections import AdminPolicy
from tdg.engine.errors import ConfigError
from tdg.engine.job import Job
from tdg.engine.model import TableSpec
from tdg.loader import Loader, purge_run
from tdg.run_registry import RunRegistry

from .conftest import ROOT, make_env
from .fake_adapter import SqliteAdapter

CUSTOMER, ACCOUNT = "CORE.CUSTOMER", "CORE.ACCOUNT"


def example(rows=150, mode="insert", clear=None):
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        data = json.load(f)
    data["load_mode"] = mode
    data["tables"][0]["rows"] = rows
    for t in data["tables"]:
        if clear:
            t["clear"] = dict(clear)
    return data


def specs_from(data):
    specs = {}
    for t in data["tables"]:
        spec = TableSpec.from_dict(t["name"], t["schema"])
        specs[t["name"].upper()] = spec
    specs[ACCOUNT].foreign_keys = []  # added below with the real reference
    from tdg.engine.model import ForeignKey
    specs[ACCOUNT].foreign_keys.append(ForeignKey(["CUST_ID"], CUSTOMER, ["CUST_ID"]))
    return specs


def strip_schema(data):
    """Database runs read metadata from the database, not the template."""
    data = deepcopy(data)
    for t in data["tables"]:
        t.pop("schema", None)
    return data


@pytest.fixture
def db():
    adapter = SqliteAdapter(specs_from(example()))
    adapter.connect()
    yield adapter
    adapter.close()


def make_loader(data, adapter, tmp_path, confirm=False, policy=None, registry=None):
    job = Job.from_dict(strip_schema(data))
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=job.seed)
    return Loader(job, adapter, env, tmp_path, confirm_clear=confirm, policy=policy,
                  registry=registry or RunRegistry(tmp_path / "logs" / "registry.sqlite"))


def run(data, adapter, tmp_path, **kw):
    loader = make_loader(data, adapter, tmp_path, **kw)
    issues = loader.prepare()
    assert not [i for i in issues if i.is_error], [str(i) for i in issues]
    return loader.run(), loader


def test_load_inserts_every_row(db, tmp_path):
    report, loader = run(example(), db, tmp_path)
    assert report.status == "done", report.message
    assert report.tables[CUSTOMER].inserted == db.count(CUSTOMER) == 150
    assert report.tables[ACCOUNT].inserted == db.count(ACCOUNT) >= 150
    assert report.tables[CUSTOMER].rejected == 0
    cols, keys = loader.registry.keys(db.profile.name, CUSTOMER)
    assert cols == ["CUST_ID"] and len(keys) == 150


def test_rejected_rows_are_isolated_and_written(tmp_path):
    data = example()
    data["tables"][0]["accepted_checks"] = ["CK_1"]
    adapter = SqliteAdapter(specs_from(data), checks={CUSTOMER: ['length("CITY") < 9']})
    adapter.connect()
    report, _ = run(data, adapter, tmp_path)
    cust = report.tables[CUSTOMER]
    assert cust.rejected > 0 and cust.inserted + cust.rejected == 150
    assert adapter.count(CUSTOMER) == cust.inserted
    lines = open(cust.reject_file, encoding="utf-8").read().splitlines()
    assert lines[0].endswith("ERROR") and len(lines) == cust.rejected + 1
    # children of rejected customers fail their foreign key and are rejected too
    assert adapter.count(ACCOUNT) == report.tables[ACCOUNT].inserted


def test_unverifiable_check_blocks_until_accepted(tmp_path):
    data = example()
    adapter = SqliteAdapter(specs_from(data), checks={CUSTOMER: ['length("CITY") < 9']})
    adapter.connect()
    issues = make_loader(data, adapter, tmp_path).prepare()
    assert any("could not be verified" in str(i) for i in issues if i.is_error)


def test_check_violated_by_preview_blocks(tmp_path):
    data = example()
    adapter = SqliteAdapter(specs_from(data), checks={CUSTOMER: ["\"STATUS\" IN ('INACTIVE', 'CLOSED')"]})
    adapter.connect()
    issues = make_loader(data, adapter, tmp_path).prepare()
    assert any("violate check" in str(i) for i in issues if i.is_error)


def test_parsed_check_that_holds_passes(tmp_path):
    data = example()
    adapter = SqliteAdapter(specs_from(data), checks={CUSTOMER: ["[GENDER] = 'M' OR [GENDER] = 'F'"]})
    adapter.connect()
    issues = make_loader(data, adapter, tmp_path).prepare()
    assert not [i for i in issues if i.is_error]


def test_clear_needs_confirmation_and_dependents(db, tmp_path):
    run(example(), db, tmp_path)
    only_parent = example(mode="clear_and_insert")
    only_parent["tables"][0]["clear"] = {"enabled": True, "scope": "all", "method": "auto"}
    issues = make_loader(only_parent, db, tmp_path, confirm=True).prepare()
    assert any("dependent table" in str(i) for i in issues)
    both = example(mode="clear_and_insert", clear={"enabled": True, "scope": "all", "method": "auto"})
    issues = make_loader(both, db, tmp_path, confirm=False).prepare()
    assert any("--confirm-clear" in str(i) for i in issues)
    report, _ = run(both, db, tmp_path, confirm=True)
    assert report.tables[CUSTOMER].clear_method == "delete"  # referenced by ACCOUNT -> TRUNCATE not allowed
    assert report.tables[ACCOUNT].clear_method == "truncate"
    assert report.tables[CUSTOMER].cleared == 150
    assert db.count(CUSTOMER) == 150


def test_tdg_rows_scope_keeps_other_data_and_purge(db, tmp_path):
    registry = RunRegistry(tmp_path / "logs" / "registry.sqlite")
    run(example(), db, tmp_path, registry=registry)
    db.execute('INSERT INTO "CORE_CUSTOMER" ("CUST_ID", "FIRST_NAME", "LAST_NAME", "STATUS", "OPENED_ON") '
               "VALUES (999999999, 'Manual', 'Row', 'ACTIVE', '2020-01-01')")
    db.commit()
    data = example(mode="clear_and_insert", clear={"enabled": True, "scope": "tdg_rows", "method": "auto"})
    data["tables"][0]["columns"]["CUST_ID"] = {"policy": "sequence", "start": "auto"}
    report, loader = run(data, db, tmp_path, confirm=True, registry=registry)
    assert report.tables[CUSTOMER].cleared == 150
    assert db.count(CUSTOMER) == 151  # 150 new + the manual row
    removed = purge_run(report.run_id, db, registry)
    assert removed[CUSTOMER] == 150
    assert db.count(CUSTOMER) == 1 and db.count(ACCOUNT) == 0


def test_sequence_auto_starts_above_existing_keys(db, tmp_path):
    data = example()
    data["tables"][0]["columns"]["CUST_ID"] = {"policy": "sequence", "start": "auto"}
    run(data, db, tmp_path)
    assert db.query('SELECT MIN("CUST_ID") FROM "CORE_CUSTOMER"')[0][0] == 1
    run(data, db, tmp_path)
    assert db.query('SELECT MAX("CUST_ID") FROM "CORE_CUSTOMER"')[0][0] == 1_000_149


def test_existing_unique_values_are_avoided(db, tmp_path):
    data = example()
    run(data, db, tmp_path)
    data["tables"][0]["columns"]["CUST_ID"] = {"policy": "sequence", "start": 500000}
    report, _ = run(data, db, tmp_path)  # same seed: same emails would clash without the preload
    assert report.tables[CUSTOMER].rejected == 0
    assert db.query('SELECT COUNT(DISTINCT "EMAIL") FROM "CORE_CUSTOMER"')[0][0] == 300


def test_production_is_blocked(tmp_path):
    adapter = SqliteAdapter(specs_from(example()), production=True)
    adapter.connect()
    issues = make_loader(example(), adapter, tmp_path).prepare()
    assert any("Production" in str(i) for i in issues if i.is_error)
    ok = make_loader(example(), adapter, tmp_path, policy=AdminPolicy(allow_production=True)).prepare()
    assert not [i for i in ok if i.is_error]


def test_run_refuses_when_validation_failed(tmp_path):
    adapter = SqliteAdapter(specs_from(example()), production=True)
    adapter.connect()
    loader = make_loader(example(), adapter, tmp_path)
    loader.prepare()
    with pytest.raises(ConfigError):
        loader.run()
