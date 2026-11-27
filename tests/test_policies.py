import random
import re
from datetime import date
from decimal import Decimal

import pytest

from tdg.engine import checksums
from tdg.engine.errors import ConfigError
from tdg.engine.model import Column, TableSpec
from tdg.engine.policies import REGISTRY, create_policy
from tdg.engine.policies.names import email_part

from .conftest import make_env


class FakeRow:
    def __init__(self, values=None, entities=None):
        self.values = values or {}
        self.driving = {}
        self._entities = entities or {}

    def has_entity(self, kind, group="default"):
        return (kind, group) in self._entities

    def entity(self, kind, group="default"):
        return self._entities[(kind, group)]


def policy(cfg, col=None, env=None):
    col = col or Column("C", "STRING", length=100)
    return create_policy(col, cfg, env or make_env(), TableSpec("T", [col]))


def sample(cfg, n=200, col=None, env=None, row=None):
    pol = policy(cfg, col, env)
    rng = random.Random(3)
    return [pol.generate(row or FakeRow(), rng) for _ in range(n)]


def test_registry_has_catalogue():
    expected = {"first_name", "last_name", "full_name", "email", "address_line1", "city", "postal_code", "phone",
                "date", "dob", "timestamp", "dependent_date", "integer", "decimal", "sequence", "uuid",
                "card_number", "card_expiry", "cvv", "national_id", "iban", "boolean", "value_list",
                "foreign_key", "lookup", "regex", "expression", "constant", "default"}
    assert expected <= set(REGISTRY)


def test_unknown_parameter_rejected():
    with pytest.raises(ConfigError):
        policy({"policy": "integer", "minimum": 3})


def test_email_part_folds():
    assert email_part("Al Mansouri") == "almansouri"
    assert email_part("O'Brien") == "obrien"
    assert email_part("José") == "jose"


def test_phone_formats():
    assert all(re.fullmatch(r"\+91[6-9]\d{9}", v) for v in sample({"policy": "phone"}))
    us = sample({"policy": "phone", "country": "US", "format": "national", "fictional_only": True})
    assert all(re.fullmatch(r"\([2-9]\d\d\) 555-01\d\d", v) for v in us)


def test_national_ids_validate():
    assert all(checksums.verhoeff_valid(v.replace(" ", "")) for v in sample({"policy": "national_id"}))
    ae = sample({"policy": "national_id", "country": "AE"})
    assert all(re.fullmatch(r"784-\d{4}-\d{7}-\d", v) and checksums.luhn_valid(v) for v in ae)
    ca = sample({"policy": "national_id", "country": "CA", "formatted": False})
    assert all(checksums.luhn_valid(v) and v[0] not in "08" for v in ca)
    gb = sample({"policy": "national_id", "country": "GB"})
    assert all(v[:2] not in ("BG", "GB", "KN", "NK", "NT", "TN", "ZZ") for v in gb)


def test_ssn_rules():
    for v in sample({"policy": "national_id", "country": "US"}, n=500):
        area, group, serial = v.split("-")
        assert area not in ("000", "666") and int(area) < 900 and group != "00" and serial != "0000"
    safe = sample({"policy": "national_id", "country": "US", "safe_range": True})
    assert all(int(v[:3]) >= 900 for v in safe)


def test_iban_valid():
    assert all(checksums.iban_valid(v) and len(v) == 22 for v in sample({"policy": "iban", "country": "GB"}))


def test_card_issuer_any_still_means_mixed():
    pol = policy({"policy": "card_number", "issuer": "any"})
    assert pol.p["network"] == "mixed"
    with pytest.raises(ConfigError):
        policy({"policy": "card_number", "issuer": "rupay"})  # no published test prefixes


def test_cvv_follows_card():
    row = FakeRow({"CARD": "378282000000000"})
    assert all(len(v) == 4 for v in sample({"policy": "cvv", "card_column": "CARD"}, row=row))


def test_integer_and_decimal_ranges():
    ints = sample({"policy": "integer", "min": 10, "max": 20, "step": 5}, col=Column("N", "INTEGER"))
    assert set(ints) <= {10, 15, 20}
    decs = sample({"policy": "decimal", "min": 1, "max": 2}, col=Column("D", "DECIMAL", precision=5, scale=2))
    assert all(Decimal("1") <= d <= Decimal("2") and d == d.quantize(Decimal("0.01")) for d in decs)
    with pytest.raises(ConfigError):
        policy({"policy": "integer", "max": 1000}, col=Column("N", "INTEGER", precision=2))


def test_dates_are_relative_to_reference_date():
    col = Column("D", "DATE")
    values = sample({"policy": "date", "min": "-1y", "max": "reference_date", "weekdays_only": True}, col=col)
    assert all(date(2025, 10, 27) <= v <= date(2026, 10, 27) and v.weekday() < 5 for v in values)
    dob = sample({"policy": "dob", "min_age": 18, "max_age": 20}, col=col, env=make_env(profile=None))
    assert all(date(2005, 10, 28) <= v <= date(2008, 10, 27) for v in dob)


def test_dependent_date():
    row = FakeRow({"START": date(2026, 1, 1)})
    values = sample({"policy": "dependent_date", "base": "START", "offset_min": 1, "offset_max": 5},
                    col=Column("E", "DATE"), row=row)
    assert all(date(2026, 1, 2) <= v <= date(2026, 1, 6) for v in values)
    assert sample({"policy": "dependent_date", "base": "START"}, col=Column("E", "DATE"), row=FakeRow({}))[0] is None


def test_value_list_weights():
    values = sample({"policy": "value_list", "values": "A:90,B:10"}, n=2000)
    assert 0.85 < values.count("A") / 2000 < 0.95


def test_boolean_styles():
    assert set(sample({"policy": "boolean", "style": "Y/N"})) == {"Y", "N"}
    assert set(sample({"policy": "boolean"}, col=Column("B", "BOOLEAN"))) == {True, False}


def test_sequence_and_uuid():
    pol = policy({"policy": "sequence", "start": 5, "increment": 2, "padding": 4})
    assert [pol.generate(FakeRow(), None) for _ in range(3)] == ["0005", "0007", "0009"]
    assert len(set(sample({"policy": "uuid"}))) == 200
