"""UI logic that does not need a display: parameter forms, auto-configuration, screen wiring."""
import importlib
import json

import pytest

from tdg.engine.errors import ConfigError
from tdg.engine.hints import ColumnHints
from tdg.engine.job import Job
from tdg.engine.model import Column, ForeignKey, TableSpec
from tdg.ui.autoconfig import suggest_table
from tdg.ui.forms import config_from_values, form_params, values_from_config
from tdg.ui.state import AppState, new_template

from .conftest import ROOT


def test_form_round_trip_keeps_only_non_defaults():
    cfg = {"policy": "date", "min": "-1y", "weekdays_only": True, "null_pct": 5.0}
    values = values_from_config("date", cfg)
    assert values["min"] == "-1y" and values["max"] == "" and values["weekdays_only"] is True
    assert config_from_values("date", values) == cfg


def test_form_parses_types_and_entity():
    values = values_from_config("integer", {"policy": "integer"})
    values.update({"min": "5", "max": "50", "unique": True})
    assert config_from_values("integer", values, entity="customer") == {
        "policy": "integer", "min": 5, "max": 50, "unique": True, "entity": "customer"}
    values["min"] = "five"
    with pytest.raises(ConfigError):
        config_from_values("integer", values)


def test_value_list_text_form():
    values = values_from_config("value_list", {"policy": "value_list", "values": {"A": 70, "B": 30}})
    assert values["values"] == "A:70,B:30"
    assert config_from_values("value_list", values)["values"] == "A:70,B:30"


def test_every_policy_has_a_form():
    from tdg.engine.policies import REGISTRY
    for pid in REGISTRY:
        names = [p.name for p in form_params(pid)]
        assert "null_pct" in names and "entity" not in names


def test_suggest_table_builds_a_valid_job():
    spec = TableSpec("APP.CUSTOMER", [
        Column("ID", "INTEGER", precision=10, nullable=False),
        Column("FIRST_NAME", "STRING", length=40, nullable=False),
        Column("EMAIL", "STRING", length=100),
        Column("BRANCH_ID", "INTEGER", precision=5, nullable=False),
        Column("CODE", "STRING", length=4, nullable=False),
        Column("NOTE", "STRING", length=200),
        Column("ROW_VER", "BINARY", generated="rowversion"),
        Column("CREATED", "TIMESTAMP", nullable=False, default="SYSDATE"),
    ], primary_key=["ID"], foreign_keys=[ForeignKey(["BRANCH_ID"], "APP.BRANCH", ["BRANCH_ID"])])
    entry = suggest_table(spec, ColumnHints(ROOT / "config" / "column_hints.csv"))
    cols = entry["columns"]
    assert cols["ID"] == {"policy": "sequence", "start": "auto"}
    assert cols["FIRST_NAME"]["policy"] == "first_name"
    assert cols["BRANCH_ID"] == {"policy": "foreign_key", "ref": "APP.BRANCH.BRANCH_ID"}
    assert cols["CODE"] == {"policy": "regex", "pattern": "[A-Z]{4}"}
    assert "NOTE" not in cols and "ROW_VER" not in cols and "CREATED" in cols
    template = new_template()
    template["tables"] = [entry]
    Job.from_dict(template)  # the generated template is valid


def test_state_offline_specs_and_mapping():
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        template = json.load(f)
    template["schema_map"] = {"CORE": "CORE_UAT"}
    state = AppState(base_dir=ROOT, template=template)
    assert set(state.offline_specs()) == {"CORE.CUSTOMER", "CORE.ACCOUNT"}
    assert state.mapped_name("CORE.CUSTOMER") == "CORE_UAT.CUSTOMER"
    assert state.mapped_name("OTHER.T") == "OTHER.T"


def test_name_hints_cover_common_spellings():
    hints = ColumnHints(ROOT / "config" / "column_hints.csv")
    for name in ("CUSTNAME", "CUSTOMER_NAME", "CLIENT_NAME", "FULL_NAME"):
        assert hints.suggest(Column(name, "STRING", length=60)) == "full_name", name
    assert hints.suggest(Column("PHONE_NUMBER", "STRING", length=20)) == "phone"
    assert hints.suggest(Column("FIRSTNAME", "STRING", length=20)) == "first_name"


def test_suggested_job_name():
    from tdg.ui.jobs import suggest_job_name
    with open(ROOT / "examples" / "customer_offline.json", encoding="utf-8") as f:
        template = json.load(f)
    template["seed"] = 750705974
    name = suggest_job_name(template, database="ORCLPDB1", rows=3000)
    assert name == "ORCLPDB1_CORE_CUSTOMER_plus1_750705974_3000.json"
    one = {"seed": 7, "schema_map": {"APP": "ARAVIND"}, "tables": [{"name": "APP.OPTIM CUSTOMERS$", "rows": 1000}]}
    assert suggest_job_name(one, database="IICS") == "IICS_ARAVIND_OPTIM_CUSTOMERS_7_1000.json"
    assert suggest_job_name({"tables": []}) == "offline_no_tables_0.json"


def test_saved_job_listing(tmp_path):
    from tdg.ui.jobs import jobs_dir, list_saved_jobs, remember_recent
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "ex.json").write_text('{"seed": 1, "tables": [{"name": "A.B", "rows": 5}]}')
    jobs_dir(tmp_path).mkdir()
    (jobs_dir(tmp_path) / "mine.json").write_text('{"seed": 2, "tables": [{"name": "S.T", "rows": 10}]}')
    (jobs_dir(tmp_path) / "broken.json").write_text("{not json")
    (tmp_path / "logs" / "20261028-abc").mkdir(parents=True)
    (tmp_path / "logs" / "20261028-abc" / "job.json").write_text('{"seed": 3, "tables": []}')
    ui = {}
    remember_recent(ui, tmp_path / "examples" / "ex.json")
    jobs = list_saved_jobs(tmp_path, ui["recent_templates"])
    by_name = {j.name: j for j in jobs}
    assert by_name["mine.json"].source == "Saved" and by_name["mine.json"].rows == 10
    assert by_name["broken.json"].error
    assert by_name["ex.json"].source == "Recent"  # listed once, as recent
    assert by_name["20261028-abc/job.json"].source == "Run copy"
    assert [j.source for j in jobs][0] == "Saved"
    assert not any(j.source == "Run copy" for j in list_saved_jobs(tmp_path, [], include_runs=False))


def test_default_dictionary_profile():
    pytest.importorskip("tkinter")
    from tdg.ui.screens.settings import default_profile
    profiles = ["acme_GB", "default_AE", "default_IN", "default_US"]
    assert default_profile(profiles, "IN") == "default_IN"
    assert default_profile(profiles, "gb") == "acme_GB"
    assert default_profile(profiles, "FR") == "acme_GB"
    assert default_profile([], "IN") is None


def test_ui_classes_do_not_shadow_tkinter_names():
    """Overriding a tkinter method by accident (e.g. _options) breaks widget creation."""
    pytest.importorskip("tkinter")
    import inspect
    import tkinter as tk
    from tkinter import ttk

    from tdg.ui import dictionary_manager, presets_ui, regex_editor, repository_ui, start_dialog, widgets
    from tdg.ui.screens import STEPS, columns

    classes = [cls for _, cls in STEPS] + [columns.TableTab, widgets.ParamForm, widgets.LabeledEntries, widgets.ScrollFrame,
                                           widgets.ErrorDialog, regex_editor.RegexEditor,
                                           regex_editor.PatternLibraryWindow, dictionary_manager.DictionaryManager,
                                           dictionary_manager.ImportDialog, presets_ui.PresetChooser,
                                           presets_ui.PresetWindow, presets_ui._PresetList, start_dialog.StartDialog,
                                           repository_ui.RepositoryWindow, repository_ui.RunHistoryWindow]
    from tdg.ui import compare_ui, flatfile_ui, profile_ui, target_ui
    classes += [target_ui.TargetWindow, compare_ui.CompareWindow, compare_ui.SidePanel, flatfile_ui.FormatDialog, flatfile_ui.ConvertWindow,
                profile_ui.ProfileWindow, widgets.StatTile, widgets.StatRow, widgets.ScrollHost]
    from tdg.ui import configuration_ui, jobs_ui, load_file_ui, row_limit_ui
    classes += [configuration_ui.ConfigurationWindow, jobs_ui.JobsWindow, jobs_ui.JobLogWindow,
                load_file_ui.LoadFileWindow, row_limit_ui.RowLimitWindow]
    tk_names = set()
    for base in (ttk.Frame, tk.Toplevel):
        for klass in inspect.getmro(base):
            if klass.__module__.startswith("tkinter"):
                tk_names |= set(vars(klass))
    for cls in classes:
        ours = set()
        for klass in inspect.getmro(cls):
            if klass.__module__.startswith("tdg."):
                ours |= {n for n in vars(klass) if not n.startswith("__")}
        clashes = ours & tk_names
        assert not clashes, f"{cls.__name__} overrides tkinter names: {sorted(clashes)}"


def test_ui_modules_import():
    pytest.importorskip("tkinter")
    for name in ("tdg.ui.main_window", "tdg.ui.screens.columns", "tdg.ui.screens.run", "tdg.ui.screens.report"):
        importlib.import_module(name)
    from tdg.ui.screens import STEPS
    assert [s for s, _ in STEPS][:2] == ["Prerequisites", "Connect"]
