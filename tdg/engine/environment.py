"""Job-wide state shared by policies: seed, country, reference date, dictionaries, rules, key sources."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .country_rules import CountryRule, CountryRules
from .dictionaries import DictionaryProfile, DictionaryRegistry, read_csv_rows
from .errors import ConfigError


def add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 Feb in a non-leap year
        return d.replace(year=d.year + years, day=28)


@dataclass
class Environment:
    seed: int = 1
    country: str = "US"
    reference_date: date = date(2026, 1, 1)
    profile: DictionaryProfile | None = None
    country_rules: CountryRules | None = None
    config_dir: Path | None = None
    date_min: date | None = None
    date_max: date | None = None
    max_repeat: int = 8
    max_attempts: int = 100
    entity_retries: int = 20
    unique_retries: int = 50
    row_retries: int = 50
    # Supplied by database adapters; None means "no database" (file-only runs).
    key_allocator: Callable[[str, str], int] | None = None
    existing_keys: Callable[[str, str], Sequence] | None = None
    existing_unique: Callable[[str, Sequence[str]], Iterable] | None = None
    # Filled while a job runs.
    generated_keys: dict = field(default_factory=dict)
    entity_cache: dict = field(default_factory=dict)
    _csv_cache: dict = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.country = (self.country or "").upper()
        if self.date_max is None:
            self.date_max = self.reference_date
        if self.date_min is None:
            self.date_min = add_years(self.date_max, -5)
        if self.date_min > self.date_max:
            raise ConfigError(f"date_min {self.date_min} is after date_max {self.date_max}")

    @property
    def date_range(self) -> tuple[date, date]:
        return self.date_min, self.date_max

    def require_profile(self) -> DictionaryProfile:
        if self.profile is None:
            raise ConfigError("No dictionary profile selected")
        return self.profile

    def rule(self, code: str | None = None) -> CountryRule:
        if self.country_rules is None:
            raise ConfigError("Country rules are not loaded")
        return self.country_rules.get(code or self.country)

    def key_start(self, table: str, column: str) -> int:
        """First value for a sequence with start = auto (adapters reserve a range above MAX)."""
        return self.key_allocator(table, column) if self.key_allocator else 1

    def parent_keys(self, ref_table: str, ref_column: str, source: str = "generated") -> list:
        key = (ref_table.upper(), ref_column.upper())
        keys: list = []
        if source in ("generated", "both"):
            keys.extend(self.generated_keys.get(key, ()))
        if source in ("existing", "both"):
            if self.existing_keys is None:
                raise ConfigError(f"{ref_table}.{ref_column}: existing parent keys need a database connection")
            keys.extend(self.existing_keys(ref_table, ref_column))
        return keys

    def config_path(self, name: str) -> Path:
        path = Path(name)
        if not path.is_absolute() and self.config_dir is not None:
            path = self.config_dir / path
        return path

    def config_rows(self, name: str, mandatory: tuple[str, ...] = ()) -> list[dict]:
        """Rows of a CSV under config/ (cached). Missing file -> empty list."""
        path = self.config_path(name)
        if path not in self._csv_cache:
            self._csv_cache[path] = read_csv_rows(path, mandatory)[0] if path.exists() else []
        return self._csv_cache[path]

    def list_values(self, name: str) -> list[str]:
        """First column of a CSV list file (header row skipped), for {{LIST:...}} and value lists."""
        path = self.config_path(name)
        if not path.exists():
            raise ConfigError(f"List file {path} not found")
        rows = self.config_rows(name)
        if not rows:
            return []
        first = next(iter(rows[0]))
        return [r[first] for r in rows if r.get(first)]

    @classmethod
    def from_job(cls, job, base_dir: Path) -> "Environment":
        base_dir = Path(base_dir)
        config_dir = base_dir / "config"
        rules_path = config_dir / "country_rules.csv"
        profile = None
        if job.dictionary_profile:
            profile = DictionaryRegistry(base_dir / "dictionaries").get(job.dictionary_profile)
        return cls(
            seed=job.seed,
            country=job.country,
            reference_date=job.reference_date,
            profile=profile,
            country_rules=CountryRules(rules_path) if rules_path.exists() else None,
            config_dir=config_dir,
            date_min=job.date_min,
            date_max=job.date_max,
        )
