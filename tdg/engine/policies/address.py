"""Address-based policies. One dictionary record per row and group, so city/state/postal code agree."""
from __future__ import annotations

from ..errors import ConfigError
from .base import Param, Policy, register


class _AddressPolicy(Policy):
    entity_kind = "address"

    def address(self, row):
        return row.entity("address", self.group)

    def compose(self, addr) -> str | None:
        raise NotImplementedError

    def entity_fits(self, addr) -> bool:
        return self.fits(self.compose(addr))

    def generate(self, row, rng):
        return self.compose(self.address(row)) or None


@register
class AddressLine1(_AddressPolicy):
    id, label = "address_line1", "Address line 1"
    params = (Param("format", "str", "Format", "{house_no} {street}"),)

    def setup(self):
        try:
            self.p["format"].format(house_no="1", street="s", locality="l", city="c", state="s", postal_code="p")
        except (KeyError, IndexError, ValueError) as exc:
            raise ConfigError(f"address_line1 format {self.p['format']!r} is invalid") from exc

    def compose(self, addr):
        return self.p["format"].format(house_no=addr.house_no, street=addr.street, locality=addr.locality,
                                       city=addr.city, state=addr.state, postal_code=addr.postal_code).strip()


@register
class AddressLine2(_AddressPolicy):
    id, label = "address_line2", "Address line 2"
    params = (Param("unit_pct", "float", "Unit/apartment %", 30.0),
              Param("format", "str", "Unit format", "Apt {unit}"),
              Param("use_locality", "bool", "Use locality when no unit", True))

    def entity_fits(self, addr):
        return self.fits(addr.locality) if self.p["use_locality"] else True

    def generate(self, row, rng):
        addr = self.address(row)
        if rng.random() * 100 < self.p["unit_pct"]:
            return self.p["format"].format(unit=rng.randint(1, 999))
        if self.p["use_locality"] and addr.locality:
            return addr.locality
        return None if self.column.nullable else self.p["format"].format(unit=rng.randint(1, 999))


def _attr_policy(pid: str, label: str, attr: str):
    def compose(self, addr):
        return getattr(addr, attr)
    cls = type(pid.title().replace("_", ""), (_AddressPolicy,), {"id": pid, "label": label, "compose": compose})
    return register(cls)


_attr_policy("locality", "Locality", "locality")
_attr_policy("city", "City", "city")
_attr_policy("state", "State / province", "state")
_attr_policy("postal_code", "Postal code", "postal_code")


@register
class CountryPolicy(_AddressPolicy):
    id, label = "country", "Country"
    params = (Param("style", "choice", "Style", "code", ("code", "name")),)

    def compose(self, addr):
        code = addr.country_code
        if self.p["style"] == "name" and self.env.country_rules is not None and code in self.env.country_rules:
            return self.env.country_rules.get(code).name
        return code


@register
class AddressField(_AddressPolicy):
    id, label = "address_field", "Other address field"
    params = (Param("field", "str", "Field (column in addresses.csv)", None),)

    def setup(self):
        if not self.p["field"]:
            raise ConfigError("address_field needs 'field'")
        self.field = self.p["field"].strip().lower()

    def validate(self):
        profile = self.env.profile
        if profile is not None:
            report_cols = profile.table("addresses").rows[:1]
            if report_cols and self.field not in report_cols[0]:
                return [self.issue("error", f"addresses.csv has no column {self.field!r}")]
        return []

    def compose(self, addr):
        return addr.extra.get(self.field, "")
