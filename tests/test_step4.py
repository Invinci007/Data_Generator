"""Pattern library / regex editor logic, dictionary manager logic, and frozen-build paths."""
import csv
import sys
from pathlib import Path

import pytest

from tdg.engine.dictionaries import DictionaryRegistry
from tdg.engine.dictionary_admin import (create_profile, file_summary, guess_mapping, import_csv, preview_rows,
                                         read_header)
from tdg.engine.errors import DictionaryError
from tdg.engine.patterns import PatternEntry, PatternLibrary, try_pattern

from .conftest import ROOT


# --- patterns -------------------------------------------------------------------------------------

def test_try_pattern_reports_samples_length_and_space():
    r = try_pattern("[A-Z]{3}[0-9]{2}", column_length=4, rows=10_000_000)
    assert r.ok and len(r.samples) == 10 and all(len(s) == 5 for s in r.samples)
    assert (r.min_len, r.max_len, r.value_space) == (5, 5, 26 ** 3 * 100)
    assert any("do not fit length 4" in w for w in r.warnings)
    assert any("distinct values" in w for w in r.warnings)


def test_try_pattern_tokens_and_errors():
    r = try_pattern("EMP{{SEQ:4}}")
    assert r.ok and r.samples[:2] == ["EMP0001", "EMP0002"] and r.value_space is None
    r = try_pattern("{{COL:BRANCH}}-[0-9]{2}")
    assert r.ok and r.samples[0].startswith("<BRANCH>-") and r.dependencies == ["BRANCH"] and r.max_len is None
    bad = try_pattern("[A-Z")
    assert not bad.ok and "Invalid regular expression" in bad.error


def test_library_round_trip(tmp_path):
    lib = PatternLibrary(tmp_path / "patterns.csv")
    lib.put(PatternEntry("EMP", "acme", "Employee", "EMP{{SEQ:5}}", "EMP00001"))
    lib.put(PatternEntry("EMP", "acme", "Employee v2", "EMP{{SEQ:6}}"))
    lib.save()
    again = PatternLibrary(tmp_path / "patterns.csv")
    assert len(again.entries) == 1 and again.get("EMP").pattern == "EMP{{SEQ:6}}"
    again.remove("EMP")
    assert again.get("EMP") is None


def test_shipped_library_patterns_all_work():
    lib = PatternLibrary(ROOT / "config" / "patterns.csv")
    loader = lambda name: ["BLR01", "MUM02"]  # noqa: E731
    for entry in lib.entries:
        assert try_pattern(entry.pattern, list_loader=loader).ok, entry.pattern_id


# --- dictionary manager --------------------------------------------------------------------------------

@pytest.fixture
def dict_root(tmp_path):
    import shutil
    root = tmp_path / "dictionaries"
    shutil.copytree(ROOT / "dictionaries", root)
    return root


def test_template_folder_is_not_a_profile(dict_root):
    assert "_template" not in DictionaryRegistry(dict_root).ids()


def test_create_profile_from_template_and_copy(dict_root):
    create_profile(dict_root, "acme_GB", "gb", "Acme UK")
    registry = DictionaryRegistry(dict_root)
    assert "acme_GB" in registry.ids()
    summary = {s.kind: s for s in file_summary(registry.get("acme_GB"))}
    assert summary["first_names"].exists and summary["first_names"].rows == 0
    assert summary["email_domains"].rows == 3
    create_profile(dict_root, "copy_IN", "IN", "", copy_from="default_IN")
    assert DictionaryRegistry(dict_root).get("copy_IN").validate() == []
    with pytest.raises(DictionaryError):
        create_profile(dict_root, "acme_GB")
    with pytest.raises(DictionaryError):
        create_profile(dict_root, "bad id!")


def test_import_with_mapping(dict_root, tmp_path):
    create_profile(dict_root, "acme_GB", "GB")
    source = tmp_path / "people.csv"
    with open(source, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Given Name", "Sex", "Freq", "Ignored"])
        w.writerows([["Oliver", "M", "50", "x"], ["Amelia", "F", "45", "y"], ["", "F", "1", "z"]])
    header = read_header(source)
    mapping = guess_mapping("first_names", header)
    assert mapping == {"first_name": "Given Name", "gender": "Sex", "country_code": None, "weight": "Freq"}
    profile = DictionaryRegistry(dict_root).get("acme_GB")
    result = import_csv(profile, "first_names", source, mapping)
    assert (result.imported, result.skipped) == (2, 1)
    result = import_csv(profile, "first_names", source, mapping, mode="append")
    columns, rows = preview_rows(profile, "first_names")
    assert columns[:2] == ["first_name", "gender"] and len(rows) == 2  # duplicates are dropped when loading
    import_csv(profile, "first_names", source, mapping, mode="replace")
    assert len(profile.table("first_names")) == 2
    with pytest.raises(DictionaryError):
        import_csv(profile, "first_names", source, {"first_name": None})


# --- frozen build paths ---------------------------------------------------------------------------------

def test_base_dir_when_frozen(monkeypatch, tmp_path):
    from tdg import paths
    assert paths.base_dir() == ROOT
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "tdg.exe"))
    assert paths.base_dir() == tmp_path.resolve()
    assert paths.is_frozen()


def test_ui_step4_modules_import():
    pytest.importorskip("tkinter")
    import importlib
    for name in ("tdg.ui.regex_editor", "tdg.ui.dictionary_manager"):
        importlib.import_module(name)
