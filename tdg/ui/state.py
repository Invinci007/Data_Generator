"""Everything the screens share: the template being edited, the connection, metadata and results."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from ..adapters.base import ConnectionProfile, DatabaseAdapter
from ..engine.model import TableSpec
from .defaults import template_from

SETTINGS_PATH = Path.home() / ".tdg" / "ui_settings.json"


def new_template(defaults: dict | None = None) -> dict:
    """A new job; defaults are the values of Tools > Configuration (the built-in ones when None)."""
    return template_from(defaults, date.today())


@dataclass
class AppState:
    base_dir: Path
    template: dict = field(default_factory=new_template)
    template_path: Path | None = None
    repo_job: tuple[str, int] | None = None  # (name, version) when the job came from the repository
    profiles: dict[str, ConnectionProfile] = field(default_factory=dict)
    profile: ConnectionProfile | None = None
    adapter: DatabaseAdapter | None = None
    target_adapter: DatabaseAdapter | None = None  # a separate target connection (Settings > Target)
    offline: bool = False
    specs: dict[str, TableSpec] = field(default_factory=dict)  # template table name (upper) -> metadata
    schemas: list[str] = field(default_factory=list)  # schemas on the connected database
    schema: str | None = None  # schema chosen on the Connect screen; the Tables step opens it
    prereq_results: list | None = None
    preview_ok: bool = False
    last_report: Any = None
    last_job: Any = None  # the RunningJob behind last_report: Purge uses its connection
    output_dir: Path | None = None
    ui: dict = field(default_factory=dict)  # remembered window size, last profile/template

    @property
    def connections_file(self) -> Path:
        return self.base_dir / "config" / "connections.json"

    def target_for_job(self) -> DatabaseAdapter | None:
        """The separate target connection this job names, if it is connected; None = rows go to the job's connection."""
        wanted = (self.template.get("target") or {}).get("connection")
        adapter = self.target_adapter
        return adapter if wanted and adapter is not None and adapter.profile.name == wanted else None

    def load_adapter(self) -> DatabaseAdapter | None:
        """The connection rows are written to."""
        return self.target_for_job() or self.adapter

    def table(self, name: str) -> dict | None:
        for t in self.template.get("tables", []):
            if t["name"].upper() == name.upper():
                return t
        return None

    def mapped_name(self, table: str) -> str:
        """Apply the template's schema_map (logical schema -> physical schema)."""
        schema, _, name = table.rpartition(".")
        for src, dst in (self.template.get("schema_map") or {}).items():
            if schema and src.upper() == schema.upper():
                return f"{dst}.{name}"
        return table

    def offline_specs(self) -> dict[str, TableSpec]:
        out = {}
        for t in self.template.get("tables", []):
            if t.get("schema") is not None:
                out[t["name"].upper()] = TableSpec.from_dict(t["name"], t["schema"])
        return out

    def all_specs(self) -> dict[str, TableSpec]:
        specs = self.offline_specs()
        specs.update(self.specs)
        return specs

    # --- remembered UI settings -------------------------------------------------------------

    def load_ui(self) -> None:
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                self.ui = json.load(f)
        except (OSError, ValueError):
            self.ui = {}

    def save_ui(self) -> None:
        try:
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.ui, f, indent=2)
        except OSError:
            pass
