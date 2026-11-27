import random

import pytest

from tdg.engine.country_rules import CountryRules, apply_format
from tdg.engine.dictionaries import DictionaryRegistry, read_csv_rows
from tdg.engine.errors import DictionaryError


def test_profiles_load_and_validate(root):
    registry = DictionaryRegistry(root / "dictionaries")
    assert {"default_IN", "default_AE", "default_US"} <= set(registry.ids())
    for pid in registry.ids():
        assert registry.get(pid).validate() == []


def test_loader_trims_dedupes_and_rejects(tmp_path):
    path = tmp_path / "first_names.csv"
    path.write_text("﻿first_name,gender,weight\n Asha ,F,2\nAsha,F,2\n,M,1\n\nRavi,M,abc\nKiran,,\n",
                    encoding="utf-8")
    rows, report = read_csv_rows(path, ("first_name",))
    assert [r["first_name"] for r in rows] == ["Asha", "Kiran"]
    assert rows[1]["weight"] == 1.0
    assert report.duplicates == 1
    assert len(report.rejected) == 2 and report.rejected[0].startswith("line 4")


def test_missing_mandatory_column(tmp_path):
    path = tmp_path / "x.csv"
    path.write_text("name\nA\n", encoding="utf-8")
    with pytest.raises(DictionaryError):
        read_csv_rows(path, ("first_name",))


def test_weighted_choice_and_filters(root):
    profile = DictionaryRegistry(root / "dictionaries").get("default_IN")
    rng = random.Random(1)
    women = profile.first_names("IN", "F")
    assert all(women.choice(rng)["gender"] == "F" for _ in range(50))
    assert profile.first_names("ZZ").rows == profile.table("first_names").rows  # no match -> all rows


def test_country_rules(root):
    rules = CountryRules(root / "config" / "country_rules.csv")
    assert {"IN", "US", "GB", "AE", "CA"} <= set(rules.codes())
    assert rules.get("ae").dial_code == "971"
    assert rules.get("GB").id_exclude_prefixes[:2] == ("BG", "GB")
    assert apply_format("(###) ###-####", "2125550123") == "(212) 555-0123"
    assert apply_format("##", "123") == "123"
