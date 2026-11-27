"""Country-rule policies: phone, national ID, IBAN. (Card policies live in cards.py.)"""
from __future__ import annotations

from .. import checksums
from ..country_rules import apply_format
from ..errors import ConfigError
from ..regex_gen import cached_generator
from .base import Param, Policy, register


class _CountryPolicy(Policy):
    """Country comes from the parameter, the row's address (country = from_address) or the job."""

    def country_for(self, row) -> str:
        wanted = (self.p.get("country") or "").strip()
        if wanted.lower() == "from_address":
            if row.has_entity("address", self.group):
                code = row.entity("address", self.group).country_code
                if code:
                    return code
            return self.p.get("fallback_country") or self.env.country
        return wanted.upper() or self.env.country

    def static_country(self) -> str | None:
        wanted = (self.p.get("country") or "").strip()
        if wanted.lower() == "from_address":
            return None
        return wanted.upper() or self.env.country

    def validate(self):
        code = self.static_country()
        if self.env.country_rules is None:
            return [self.issue("error", "config/country_rules.csv is not loaded")]
        if code and code not in self.env.country_rules:
            return [self.issue("error", f"no country rules for {code}")]
        return []

    def regex(self, pattern: str):
        return cached_generator(pattern, self.env.max_repeat, self.env.max_attempts)


@register
class PhonePolicy(_CountryPolicy):
    id, label = "phone", "Phone / mobile"
    params = (
        Param("country", "str", "Country (code, or from_address)", None),
        Param("fallback_country", "str", "Fallback when the row has no address", None),
        Param("format", "choice", "Format", "e164", ("e164", "national", "digits")),
        Param("fictional_only", "bool", "US/CA: only 555-0100..0199 (reserved for fiction)", False),
    )

    def generate(self, row, rng):
        rule = self.env.rule(self.country_for(row))
        if not rule.mobile_pattern:
            raise ConfigError(f"country_rules.csv has no mobile_pattern for {rule.code}")
        nsn = self.regex(rule.mobile_pattern).generate(rng)
        if self.p["fictional_only"] and rule.dial_code == "1" and len(nsn) == 10:
            nsn = f"{nsn[:3]}55501{rng.randint(0, 99):02d}"
        if self.p["format"] == "e164":
            return f"+{rule.dial_code}{nsn}"
        if self.p["format"] == "national":
            return apply_format(rule.national_format, nsn)
        return nsn

    def max_length(self):
        code = self.static_country()
        if not code or self.env.country_rules is None or code not in self.env.country_rules:
            return None
        rule = self.env.rule(code)
        if not rule.mobile_pattern:
            return None
        hi = self.regex(rule.mobile_pattern).length_range()[1]
        if self.p["format"] == "e164":
            return 1 + len(rule.dial_code) + hi
        if self.p["format"] == "national" and rule.national_format.count("#") == hi:
            return len(rule.national_format)
        return hi


@register
class NationalIdPolicy(_CountryPolicy):
    id, label = "national_id", "National ID (SSN etc.)"
    params = (
        Param("country", "str", "Country (code, or from_address)", None),
        Param("fallback_country", "str", "Fallback when the row has no address", None),
        Param("formatted", "bool", "Apply the country's display format", True),
        Param("safe_range", "bool", "US SSN: only area 900-999 (never issued as an SSN)", False),
    )

    def generate(self, row, rng):
        rule = self.env.rule(self.country_for(row))
        if rule.id_pattern.upper() == "SSN":
            value = self._ssn(rng)
        else:
            if not rule.id_pattern:
                raise ConfigError(f"country_rules.csv has no id_pattern for {rule.code}")
            value = self._with_check(rule, rng)
        return apply_format(rule.id_format, value) if self.p["formatted"] else value

    def _ssn(self, rng) -> str:
        if self.p["safe_range"]:
            area = rng.randint(900, 999)
        else:
            area = rng.randint(1, 898)
            if area >= 666:
                area += 1  # skip 666
        return f"{area:03d}{rng.randint(1, 99):02d}{rng.randint(1, 9999):04d}"

    def _with_check(self, rule, rng) -> str:
        gen = self.regex(rule.id_pattern)
        for _ in range(self.env.max_attempts):
            core = gen.generate(rng)
            if any(core.startswith(p) for p in rule.id_exclude_prefixes):
                continue
            check = rule.id_check
            if check == "luhn":
                return core + checksums.luhn_check_digit(core)
            if check == "verhoeff":
                return core + checksums.verhoeff_check_digit(core)
            if check == "mod97":
                return core + checksums.mod97_check_digits(core)
            if check == "mod11":
                value = checksums.mod11_check_value(core)
                if value == 10:
                    continue
                return core + str(value)
            return core
        raise ConfigError(f"Could not generate a {rule.id_name or 'national ID'} for {rule.code}")


@register
class IbanPolicy(_CountryPolicy):
    id, label = "iban", "Bank account / IBAN"
    params = (Param("country", "str", "Country (code, or from_address)", None),
              Param("fallback_country", "str", "Fallback when the row has no address", None),
              Param("formatted", "bool", "Groups of four separated by spaces", False))

    def validate(self):
        issues = super().validate()
        code = self.static_country()
        if not issues and code:
            rule = self.env.rule(code)
            if not rule.bban_pattern or not rule.iban_length:
                issues.append(self.issue("error", f"{code} has no IBAN rules (iban_length, bban_pattern)"))
        return issues

    def generate(self, row, rng):
        rule = self.env.rule(self.country_for(row))
        if not rule.bban_pattern:
            raise ConfigError(f"{rule.code} has no IBAN rules")
        bban = self.regex(rule.bban_pattern).generate(rng)
        iban = rule.code + checksums.iban_check_digits(rule.code, bban) + bban
        if rule.iban_length and len(iban) != rule.iban_length:
            raise ConfigError(f"{rule.code}: bban_pattern gives IBAN length {len(iban)}, expected {rule.iban_length}")
        if self.p["formatted"]:
            return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))
        return iban
