"""Card types (networks) and mixes, email options, column presets, seeds and the per-run job copy."""
import random
import re
from collections import Counter
from datetime import date

import pytest

from tdg.engine import checksums
from tdg.engine.entities import Person
from tdg.engine.errors import ConfigError
from tdg.engine.generator import JobRunner, specs_from_job
from tdg.engine.job import Job
from tdg.engine.model import Column, TableSpec
from tdg.engine.policies import create_policy
from tdg.engine.policies.cards import NETWORKS
from tdg.engine.presets import PresetLibrary, apply_preset
from tdg.loader import save_job_copy

from .conftest import make_env
from .test_generator import load_example


def policy(cfg, col=None, env=None):
    col = col or Column("C", "STRING", length=100)
    return create_policy(col, cfg, env or make_env(), TableSpec("T", [col]))


# --- cards ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("network", sorted(NETWORKS))
def test_every_network_has_right_prefix_length_and_luhn(network):
    pol = policy({"policy": "card_number", "network": network, "test_bins_only": False})
    rng = random.Random(4)
    for _ in range(50):
        card = pol.build_entity(rng)
        assert card.network == network
        assert len(card.number) == NETWORKS[network].length
        assert card.number.startswith(NETWORKS[network].prefixes)
        assert checksums.luhn_valid(card.number)


def test_test_prefixes_by_default():
    rng = random.Random(1)
    discover = policy({"policy": "card_number", "network": "discover"})
    assert all(discover.build_entity(rng).number[:6] in ("601111", "601100") for _ in range(20))
    diners = policy({"policy": "card_number", "network": "diners"})
    assert all(len(diners.build_entity(rng).number) == 14 for _ in range(20))
    with pytest.raises(ConfigError):
        policy({"policy": "card_number", "network": "maestro"})
    mixed = policy({"policy": "card_number", "network": "mixed"})  # maestro / rupay left out, with a warning
    assert {n for n, _ in mixed.choices} == {"visa", "mastercard", "amex", "discover", "diners", "jcb"}
    assert mixed.validate() and "maestro" in mixed.validate()[0].message


def test_mix_weights_and_bad_names():
    pol = policy({"policy": "card_number", "network": "mixed", "mix": "visa:80,amex:20"})
    rng = random.Random(2)
    counts = Counter(pol.build_entity(rng).network for _ in range(2000))
    assert set(counts) == {"visa", "amex"} and 0.75 < counts["visa"] / 2000 < 0.85
    with pytest.raises(ConfigError):
        policy({"policy": "card_number", "network": "mixed", "mix": "visa:50,bogus:50"})


def _card_job(rows=400):
    return {
        "seed": 11, "reference_date": "2026-10-28", "country": "IN", "load_mode": "file",
        "tables": [{
            "name": "T.CARDS", "rows": rows,
            "schema": {"columns": [
                {"name": "ISSUED", "type": "DATE"},
                {"name": "CARD_NO", "type": "STRING", "length": 19},
                {"name": "CARD_TYPE", "type": "STRING", "length": 20},
                {"name": "CARD_NAME", "type": "STRING", "length": 20},
                {"name": "CVV", "type": "STRING", "length": 4},
                {"name": "EXPIRY", "type": "DATE"},
            ], "unique_keys": [["CARD_NO"]]},
            "columns": {
                "ISSUED": {"policy": "date", "min": "-1y", "max": "+1y"},
                "CARD_NO": {"policy": "card_number", "network": "mixed", "mix": "visa:60,mastercard:30,amex:10",
                            "formatted": True},
                "CARD_TYPE": {"policy": "card_type"},
                "CARD_NAME": {"policy": "card_type", "style": "name"},
                "CVV": {"policy": "cvv"},
                "EXPIRY": {"policy": "card_expiry", "issue_column": "ISSUED"},
            },
        }],
    }


def _run(data, seed=None):
    job = Job.from_dict(data)
    env = make_env(country=job.country, profile=job.dictionary_profile, seed=seed if seed is not None else job.seed)
    out = {}
    for plan, batch in JobRunner(job, env, specs_from_job(job)).run():
        out.setdefault(plan.name, []).extend(batch)
    return out


def test_card_columns_describe_the_same_card():
    rows = _run(_card_job())["T.CARDS"]
    by_prefix = {"4": "visa", "5": "mastercard", "2": "mastercard", "3": "amex"}
    for r in rows:
        number = r["CARD_NO"].replace(" ", "")
        network = by_prefix[number[0]]
        assert checksums.luhn_valid(number)
        assert r["CARD_TYPE"] == NETWORKS[network].label.upper()
        assert r["CARD_NAME"] == NETWORKS[network].label
        assert len(r["CVV"]) == (4 if network == "amex" else 3)
        assert r["EXPIRY"] > max(date(2026, 10, 28), r["ISSUED"])
        if network == "amex":
            assert [len(g) for g in r["CARD_NO"].split()] == [4, 6, 5]
    counts = Counter(r["CARD_TYPE"] for r in rows)
    assert 0.5 < counts["VISA"] / len(rows) < 0.7


# --- email ----------------------------------------------------------------------------------------------

class PersonRow:
    def __init__(self, person):
        self.values, self.driving, self.person = {}, {}, person

    def has_entity(self, kind, group="default"):
        return kind == "person"

    def entity(self, kind, group="default"):
        return self.person


PRIYA = Person("F", "Priya", "Devi", "Sharma", "Ms")


def emails(cfg, n=30, person=PRIYA):
    pol = policy({"policy": "email", "domains": "example.com", **cfg})
    rng = random.Random(3)
    return [pol.generate(PersonRow(person), rng) for _ in range(n)]


@pytest.mark.parametrize("cfg, pattern", [
    ({}, r"priya\.sharma\d{2}@example\.com"),
    ({"separator": "_", "first_chars": 1}, r"p_sharma\d{2}@example\.com"),
    ({"separator": "none"}, r"priyasharma\d{2}@example\.com"),
    ({"separator": "-", "last_chars": 3, "digits": 0}, r"priya-sha@example\.com"),
    ({"last_chars": 0, "digits": 4}, r"priya\d{4}@example\.com"),
    ({"order": "last_first", "first_chars": 1}, r"sharma\.p\d{2}@example\.com"),
    ({"format": "{last}{first_initial}@{domain}"}, r"sharmap@example\.com"),
])
def test_email_options(cfg, pattern):
    assert all(re.fullmatch(pattern, e) for e in emails(cfg)), emails(cfg)[:3]


def test_email_domains_and_folding():
    out = emails({"domains": "acme.com, @Acme.IN"}, person=Person("M", "José", "", "Al Mansouri", "Mr"))
    assert {e.split("@")[1] for e in out} == {"acme.com", "acme.in"}
    assert all(e.startswith("jose.almansouri") for e in out)


@pytest.mark.parametrize("cfg", [{"separator": "@"}, {"first_chars": 0, "last_chars": 0}, {"digits": 9}])
def test_email_bad_settings(cfg):
    with pytest.raises(ConfigError):
        policy({"policy": "email", **cfg})


# --- presets ----------------------------------------------------------------------------------------------

def test_presets_round_trip(tmp_path):
    lib = PresetLibrary(tmp_path / "presets.json")
    lib.put("Card mix", {"policy": "card_number", "network": "mixed", "mix": "visa:70,amex:30", "entity": "x"},
            "70/30")
    lib.put("Short email", {"policy": "email", "first_chars": 1, "separator": "_"})
    lib.save()
    again = PresetLibrary(tmp_path / "presets.json")
    assert again.names() == ["Card mix", "Short email"]
    assert "entity" not in again.get("Card mix").config  # entity group belongs to the column
    applied = apply_preset(again.get("Short email"), {"policy": "first_name", "entity": "customer"})
    assert applied == {"policy": "email", "first_chars": 1, "separator": "_", "entity": "customer"}
    again.rename("Card mix", "Cards 70/30")
    again.remove("Short email")
    assert again.names() == ["Cards 70/30"]
    with pytest.raises(ConfigError):
        again.put("Bad", {"policy": "nope"})
    with pytest.raises(ConfigError):
        again.rename("Cards 70/30", "")


# --- seeds and the job copy ---------------------------------------------------------------------------------

def test_table_seed_overrides_only_that_table():
    base = load_example()
    first = _run(base)
    changed = load_example()
    changed["tables"][1]["seed"] = 999
    second = _run(changed)
    assert first["CORE.CUSTOMER"] == second["CORE.CUSTOMER"]
    assert first["CORE.ACCOUNT"] != second["CORE.ACCOUNT"]
    assert Job.from_dict(changed).to_dict()["tables"][1]["seed"] == 999


def test_same_seed_same_cards_new_seed_new_cards():
    a, b, c = _run(_card_job(50)), _run(_card_job(50)), _run(_card_job(50), seed=12)
    assert a == b and a != c


def test_job_copy_can_be_reopened(tmp_path):
    job = Job.from_dict(load_example())
    path = save_job_copy(job, tmp_path / "run1")
    assert path and Job.load(path).to_dict() == job.to_dict()
