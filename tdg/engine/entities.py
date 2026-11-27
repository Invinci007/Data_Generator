"""Row entities: one Person / Address per entity group per row, so related columns agree."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .dictionaries import DictionaryProfile

TITLES = {"M": "Mr", "F": "Ms"}
ADDRESS_FIELDS = ("house_no_min", "house_no_max", "street", "locality", "city", "state",
                  "postal_code", "country_code", "weight")


@dataclass
class Person:
    gender: str
    first_name: str
    middle_name: str
    last_name: str
    title: str
    dob: date | None = None


@dataclass
class Address:
    house_no: str
    street: str
    locality: str
    city: str
    state: str
    postal_code: str
    country_code: str
    extra: dict = field(default_factory=dict)


@dataclass
class Card:
    network: str  # key of policies.cards.NETWORKS, e.g. "visa"
    number: str
    expiry: date | None = None
    cvv: str | None = None


def build_person(rng, profile: DictionaryProfile, country: str | None, gender: str | None = None) -> Person:
    first = profile.first_names(country, gender).choice(rng)
    g = (first.get("gender") or "").upper()[:1] or rng.choice("MF")
    middle = profile.first_names(country, g).choice(rng)["first_name"]
    last = profile.last_names(country).choice(rng)["last_name"]
    return Person(gender=g, first_name=first["first_name"], middle_name=middle, last_name=last,
                  title=TITLES.get(g, "Mx"))


def _int(text: str, default: int) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


def build_address(rng, profile: DictionaryProfile, country: str | None) -> Address:
    row = profile.addresses(country).choice(rng)
    lo = _int(row.get("house_no_min"), 1)
    hi = _int(row.get("house_no_max"), max(lo, 100))
    if hi < lo:
        lo, hi = hi, lo
    return Address(
        house_no=str(rng.randint(lo, hi)),
        street=row["street"],
        locality=row.get("locality", ""),
        city=row["city"],
        state=row.get("state", ""),
        postal_code=row.get("postal_code", ""),
        country_code=(row.get("country_code") or country or "").upper(),
        extra={k: v for k, v in row.items() if k not in ADDRESS_FIELDS},
    )


ENTITY_BUILDERS = {"person": build_person, "address": build_address}
