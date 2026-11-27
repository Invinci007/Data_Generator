"""The shipped dictionaries: at least 1 lakh rows per country, and addresses that agree with themselves."""
import csv
import re
from collections import defaultdict

import pytest

from tdg.engine.dictionaries import _LOADED, DictionaryRegistry, read_csv_rows

from .conftest import ROOT, make_env

MINIMUM = 100_000
PROFILES = ("default_IN", "default_AE", "default_US")
POSTAL = {"default_IN": r"[1-9][0-9]{5}", "default_AE": r"", "default_US": r"[0-9]{5}"}


def rows_of(profile, name):
    with open(ROOT / "dictionaries" / profile / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.mark.parametrize("profile", PROFILES)
def test_names_reach_the_minimum_and_are_unique(profile):
    first = rows_of(profile, "first_names.csv")
    last = rows_of(profile, "last_names.csv")
    assert len(first) >= MINIMUM and len({r["first_name"].upper() for r in first}) == len(first)
    assert len(last) >= MINIMUM and len({r["last_name"].upper() for r in last}) == len(last)
    genders = [r["gender"] for r in first]
    assert genders.count("M") > MINIMUM * 0.45 and genders.count("F") > MINIMUM * 0.45


@pytest.mark.parametrize("profile", PROFILES)
def test_addresses_reach_the_minimum_and_agree(profile):
    rows = rows_of(profile, "addresses.csv")
    assert len(rows) >= MINIMUM
    assert len({(r["street"], r["locality"], r["city"]) for r in rows}) == len(rows)
    states, codes = defaultdict(set), defaultdict(set)
    for r in rows:
        states[r["city"]].add(r["state"])
        codes[(r["city"], r["locality"])].add(r["postal_code"])
        assert re.fullmatch(POSTAL[profile], r["postal_code"]), r
    assert len(states) >= 8
    assert all(len(v) == 1 for v in states.values())  # one state per city
    assert all(len(v) == 1 for v in codes.values())  # one postal code per locality


@pytest.mark.parametrize("profile", PROFILES)
def test_hand_written_rows_are_kept(profile):
    for name, column in (("first_names.csv", "first_name"), ("last_names.csv", "last_name")):
        seed = {r[column] for r in rows_of(f"_seed/{profile}", name)}
        assert seed and seed <= {r[column] for r in rows_of(profile, name)}


def test_seed_folder_is_not_a_profile():
    assert "_seed" not in DictionaryRegistry(ROOT / "dictionaries").ids()


def test_a_large_run_has_few_repeated_addresses():
    env = make_env()
    rng = __import__("random").Random(1)
    table = env.profile.addresses("IN")
    picks = [table.choice(rng) for _ in range(5000)]
    assert len({(r["street"], r["locality"], r["city"]) for r in picks}) > 4500
    assert len({r["city"] for r in picks}) >= 30


def test_quick_check_does_not_load_everything():
    registry = DictionaryRegistry(ROOT / "dictionaries")
    assert registry.get("default_IN").quick_check() == []
    rows, report = read_csv_rows(ROOT / "dictionaries" / "default_IN" / "first_names.csv", ("first_name",), limit=10)
    assert len(rows) == 10 and report.loaded == 10


def test_quick_check_reports_problems(tmp_path):
    from tdg.engine.dictionaries import DictionaryProfile
    (tmp_path / "first_names.csv").write_text("first_name\n", encoding="utf-8")
    (tmp_path / "last_names.csv").write_text("wrong\nx\n", encoding="utf-8")
    problems = " | ".join(DictionaryProfile("P", tmp_path).quick_check())
    assert "first_names has no usable rows" in problems and "missing mandatory column" in problems
    assert "addresses.csv not found" in problems


def test_loaded_rows_are_shared_until_the_file_changes(tmp_path):
    from tdg.engine.dictionaries import DictionaryProfile
    path = tmp_path / "first_names.csv"
    path.write_text("first_name\nAsha\n", encoding="utf-8")
    first = DictionaryProfile("P", tmp_path).table("first_names")
    second = DictionaryProfile("P", tmp_path).table("first_names")
    assert first.rows is second.rows
    path.write_text("first_name\nAsha\nRavi\nMeena\n", encoding="utf-8")
    assert len(DictionaryProfile("P", tmp_path).table("first_names")) == 3
    assert sum(1 for k in _LOADED if k[0] == str(path)) == 1  # the old copy is not kept
