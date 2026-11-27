"""Column presets (config/presets.json): a named column configuration (policy + parameters) that can be
applied to any column of any table or job, e.g. "Indian full name" or "Visa/Mastercard mix"."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .errors import ConfigError
from .policies import REGISTRY

COMMON_FOR_PRESET = ("entity",)  # not stored: the entity group belongs to the column it is applied to


@dataclass
class Preset:
    name: str
    config: dict
    description: str = ""
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @property
    def policy(self) -> str:
        return self.config.get("policy", "")


class PresetLibrary:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.presets: list[Preset] = []
        if self.path.exists():
            try:
                with open(self.path, encoding="utf-8-sig") as f:
                    data = json.load(f)
            except (OSError, ValueError) as exc:
                raise ConfigError(f"Cannot read {self.path}: {exc}") from exc
            for item in data.get("presets", []):
                self.presets.append(Preset(item["name"], dict(item["config"]), item.get("description", ""),
                                           item.get("created", "")))

    def names(self) -> list[str]:
        return [p.name for p in self.presets]

    def get(self, name: str) -> Preset | None:
        return next((p for p in self.presets if p.name == name), None)

    def put(self, name: str, config: dict, description: str = "") -> Preset:
        name = name.strip()
        if not name:
            raise ConfigError("A preset needs a name")
        if config.get("policy") not in REGISTRY:
            raise ConfigError(f"Unknown policy {config.get('policy')!r}")
        clean = {k: v for k, v in config.items() if k not in COMMON_FOR_PRESET}
        preset = Preset(name, clean, description.strip())
        for i, p in enumerate(self.presets):
            if p.name == name:
                self.presets[i] = preset
                return preset
        self.presets.append(preset)
        return preset

    def rename(self, old: str, new: str) -> None:
        new = new.strip()
        if not new or self.get(new):
            raise ConfigError(f"Preset name {new!r} is empty or already used")
        preset = self.get(old)
        if preset is None:
            raise ConfigError(f"No preset {old!r}")
        preset.name = new

    def remove(self, name: str) -> None:
        self.presets = [p for p in self.presets if p.name != name]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"presets": [{"name": p.name, "description": p.description, "created": p.created, "config": p.config}
                            for p in self.presets]}
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")


def apply_preset(preset: Preset, current: dict | None) -> dict:
    """Preset config for a column, keeping the column's own entity group when the policy uses one."""
    config = dict(preset.config)
    entity = (current or {}).get("entity")
    if entity and REGISTRY[config["policy"]].entity_kind:
        config["entity"] = entity
    return config
