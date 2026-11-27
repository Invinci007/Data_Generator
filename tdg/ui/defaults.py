"""Tools > Configuration: the starting values of new jobs, kept in config/defaults.json.

Only new jobs, new tables and new windows use them. A saved job keeps its own values, so it gives the same data
whatever these say."""
from __future__ import annotations

import json
import secrets
from datetime import date
from pathlib import Path

from ..engine.environment import add_years
from ..engine.errors import ConfigError
from ..engine.flatfile import FlatFileFormat
from ..engine.job import FILE_SPLITS, LOAD_METHODS, MAX_PARALLEL_CONNECTIONS, ON_ERROR, _file_split

DEFAULTS: dict = {
    "rows_per_table": 1000,
    "batch_size": 2000,
    "commit_interval": 10,
    "on_error": "limit",
    "max_errors": 1000,
    "load_method": "insert",
    "parallel_connections": 4,
    "generate_processes": 1,
    "split_by": "single",
    "split_value": "",
    "output_dir": "",
    "country": "IN",
    "dictionary_profile": "",
    "seed_mode": "fixed",  # fixed: the seed below; random: a new one for each new job
    "seed": 20261027,
    "years_back": 5,  # dates from this many years before the reference date
    "delimiter": ",",
    "qualifier": '"',
    "encoding": "utf-8",
    "header": True,
    "preview_rows": 25,
    "max_jobs": 3,  # jobs running at the same time; more wait their turn
}
MAX_JOBS = 10
_RANGES = {"rows_per_table": (0, None), "batch_size": (1, None), "commit_interval": (1, None), "max_errors": (0, None),
           "parallel_connections": (1, MAX_PARALLEL_CONNECTIONS), "generate_processes": (1, MAX_PARALLEL_CONNECTIONS),
           "seed": (0, None), "years_back": (1, 100), "preview_rows": (1, 1000), "max_jobs": (1, MAX_JOBS)}
_LABELS = {"rows_per_table": "Rows per table", "batch_size": "Batch size", "commit_interval": "Commit every N batches",
           "max_errors": "Limit of rejected rows", "parallel_connections": "Connections", "generate_processes": "Processes",
           "seed": "Seed", "years_back": "Years of dates", "preview_rows": "Preview rows", "max_jobs": "Most jobs at once"}


def defaults_path(base_dir: Path) -> Path:
    return Path(base_dir) / "config" / "defaults.json"


def validate(values: dict) -> dict:
    """Every value checked; ConfigError names the first one that is wrong."""
    out = dict(DEFAULTS)
    out.update({k: v for k, v in values.items() if k in DEFAULTS})
    for key, (low, high) in _RANGES.items():
        try:
            number = int(str(out[key]).replace(",", "").strip())
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{_LABELS[key]} must be a whole number") from exc
        if number < low or (high is not None and number > high):
            limit = f"from {low} to {high}" if high is not None else f"{low} or more"
            raise ConfigError(f"{_LABELS[key]} must be a whole number {limit}")
        out[key] = number
    for key, allowed in (("on_error", ON_ERROR), ("load_method", LOAD_METHODS), ("split_by", FILE_SPLITS),
                         ("seed_mode", ("fixed", "random"))):
        if out[key] not in allowed:
            raise ConfigError(f"{key} must be one of {allowed}")
    if out["split_by"] == "size":
        out["split_value"] = str(out["split_value"]).strip()
    _file_split({"by": out["split_by"], "size": out["split_value"], "rows": out["split_value"]})
    country = str(out["country"]).strip().upper()
    if not country.isalpha():
        raise ConfigError("Country must be a code such as IN or US")
    out["country"] = country
    out["header"] = bool(out["header"])
    FlatFileFormat.from_options(_format_options(out))
    out["output_dir"] = str(out["output_dir"] or "").strip()
    out["dictionary_profile"] = str(out["dictionary_profile"] or "").strip()
    return out


def load_defaults(base_dir: Path) -> dict:
    """The saved values, or the built-in ones for anything missing. A damaged file is ignored, so the tool still starts;
    the Configuration window reports it."""
    path = defaults_path(base_dir)
    try:
        with open(path, encoding="utf-8-sig") as f:
            return validate(json.load(f))
    except (OSError, ValueError, ConfigError, AttributeError, TypeError):
        return dict(DEFAULTS)


def read_problem(base_dir: Path) -> str:
    """Why the saved file cannot be used, or '' when it can (or does not exist)."""
    path = defaults_path(base_dir)
    if not path.exists():
        return ""
    try:
        with open(path, encoding="utf-8-sig") as f:
            validate(json.load(f))
    except (OSError, ValueError, ConfigError, AttributeError, TypeError) as exc:
        return f"{path} cannot be used, so the built-in values apply: {exc}"
    return ""


def save_defaults(base_dir: Path, values: dict) -> dict:
    checked = validate(values)
    path = defaults_path(base_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(checked, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot write {path}: {exc}") from exc
    return checked


def reset_defaults(base_dir: Path) -> None:
    path = defaults_path(base_dir)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ConfigError(f"Cannot remove {path}: {exc}") from exc


def _format_options(values: dict) -> dict:
    return {"delimiter": values["delimiter"], "qualifier": values["qualifier"], "encoding": values["encoding"],
            "header": values["header"]}


def template_from(values: dict | None = None, today: date | None = None) -> dict:
    """A new job filled in from the configuration."""
    v = validate(values or {})
    today = today or date.today()
    template = {
        "template_version": "1.1",
        "connection_profile": None,
        "dictionary_profile": v["dictionary_profile"] or None,
        "country": v["country"],
        "seed": secrets.randbelow(10 ** 9) if v["seed_mode"] == "random" else v["seed"],
        "reference_date": today.isoformat(),
        "schema_map": {},
        "load_mode": "insert",
        "batch_size": v["batch_size"],
        "commit_interval": v["commit_interval"],
        "max_errors": v["max_errors"],
        "tables": [],
    }
    if v["on_error"] != "limit":
        template["on_error"] = v["on_error"]
    if v["load_method"] != "insert":
        template["load_method"] = v["load_method"]
        template["parallel_connections"] = v["parallel_connections"]
    if v["generate_processes"] != 1:
        template["generate_processes"] = v["generate_processes"]
    if v["split_by"] != "single":
        key = "size" if v["split_by"] == "size" else "rows"
        template["file_split"] = {"by": v["split_by"], key: v["split_value"] if key == "size" else int(v["split_value"])}
    if v["years_back"] != DEFAULTS["years_back"]:
        template["date_min"] = add_years(today, -v["years_back"]).isoformat()
    options = _format_options(v)
    if options != _format_options(DEFAULTS):
        template["file_format"] = options
    return template
