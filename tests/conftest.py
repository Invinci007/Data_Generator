from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tdg.engine.country_rules import CountryRules  # noqa: E402
from tdg.engine.dictionaries import DictionaryRegistry  # noqa: E402
from tdg.engine.environment import Environment  # noqa: E402


@pytest.fixture
def root() -> Path:
    return ROOT


def make_env(country: str = "IN", profile: str | None = "default_IN", seed: int = 7) -> Environment:
    return Environment(
        seed=seed,
        country=country,
        reference_date=date(2026, 10, 27),
        profile=DictionaryRegistry(ROOT / "dictionaries").get(profile) if profile else None,
        country_rules=CountryRules(ROOT / "config" / "country_rules.csv"),
        config_dir=ROOT / "config",
    )


@pytest.fixture
def env() -> Environment:
    return make_env()
