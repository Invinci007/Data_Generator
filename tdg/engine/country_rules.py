"""Country-specific formats from config/country_rules.csv (phone, postal code, national ID, IBAN)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .checksums import ALGORITHMS
from .dictionaries import read_csv_rows
from .errors import ConfigError

MANDATORY = ("country_code", "dial_code")


@dataclass
class CountryRule:
    code: str
    name: str
    dial_code: str
    mobile_pattern: str
    national_format: str
    postal_pattern: str
    id_name: str
    id_pattern: str
    id_check: str
    id_format: str
    id_exclude_prefixes: tuple[str, ...]
    iban_length: int | None
    bban_pattern: str

    @classmethod
    def from_row(cls, row: dict) -> "CountryRule":
        check = (row.get("id_check") or "none").lower()
        if check not in ALGORITHMS:
            raise ConfigError(f"country_rules.csv {row['country_code']}: unknown id_check {check!r}")
        iban_length = row.get("iban_length") or ""
        return cls(
            code=row["country_code"].upper(),
            name=row.get("name") or row["country_code"].upper(),
            dial_code=row["dial_code"].lstrip("+"),
            mobile_pattern=row.get("mobile_pattern", ""),
            national_format=row.get("national_format", ""),
            postal_pattern=row.get("postal_pattern", ""),
            id_name=row.get("id_name", ""),
            id_pattern=row.get("id_pattern", ""),
            id_check=check,
            id_format=row.get("id_format", ""),
            id_exclude_prefixes=tuple(p for p in (row.get("id_exclude_prefixes") or "").split("|") if p),
            iban_length=int(iban_length) if iban_length.isdigit() else None,
            bban_pattern=row.get("bban_pattern", ""),
        )


def apply_format(fmt: str, chars: str) -> str:
    """Fill '#' placeholders in fmt with chars; returns chars unchanged if the counts differ."""
    if not fmt or fmt.count("#") != len(chars):
        return chars
    it = iter(chars)
    return "".join(next(it) if c == "#" else c for c in fmt)


class CountryRules:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        rows, report = read_csv_rows(self.path, MANDATORY)
        if report.rejected:
            raise ConfigError(f"{self.path}: " + "; ".join(report.rejected))
        self._rules = {r.code: r for r in (CountryRule.from_row(row) for row in rows)}

    def codes(self) -> list[str]:
        return sorted(self._rules)

    def get(self, code: str) -> CountryRule:
        rule = self._rules.get((code or "").upper())
        if rule is None:
            raise ConfigError(f"No country rules for {code!r}; add a row to {self.path.name}")
        return rule

    def __contains__(self, code: str) -> bool:
        return (code or "").upper() in self._rules
