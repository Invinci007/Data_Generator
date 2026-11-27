"""Card policies. Columns of one entity group share one Card per row, so the number, card type (network),
expiry and CVV always describe the same card:

    CARD_NO     card_number   network = mixed, mix = visa:50,mastercard:30,amex:20
    CARD_TYPE   card_type     style = upper            -> "VISA" when CARD_NO starts with 4
    CARD_EXP    card_expiry                            -> after the reference date (and an issue date column)
    CARD_CVV    cvv                                    -> 4 digits for Amex, else 3

The card is built by the group's card_number policy when there is one (its network settings win), otherwise
by the first card policy in the group.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import date, datetime

from .. import checksums
from ..entities import Card
from ..errors import ConfigError
from .base import Param, Policy, add_months, register
from .lists import parse_weighted


@dataclass(frozen=True)
class Network:
    label: str
    prefixes: tuple[str, ...]
    length: int
    cvv_length: int
    groups: tuple[int, ...]


NETWORKS = {
    "visa": Network("Visa", ("4",), 16, 3, (4, 4, 4, 4)),
    "mastercard": Network("Mastercard", tuple(str(p) for p in range(51, 56)) + tuple(str(p) for p in range(2221, 2721)),
                          16, 3, (4, 4, 4, 4)),
    "amex": Network("American Express", ("34", "37"), 15, 4, (4, 6, 5)),
    "rupay": Network("RuPay", ("60", "65", "81", "82"), 16, 3, (4, 4, 4, 4)),
    "discover": Network("Discover", ("6011", "644", "645", "646", "647", "648", "649", "65"), 16, 3, (4, 4, 4, 4)),
    "diners": Network("Diners Club", ("300", "301", "302", "303", "304", "305", "36", "38", "39"), 14, 3, (4, 6, 4)),
    "jcb": Network("JCB", tuple(str(p) for p in range(3528, 3590)), 16, 3, (4, 4, 4, 4)),
    "maestro": Network("Maestro", ("5018", "5020", "5038", "5893", "6304", "6759", "6761", "6762", "6763"), 16, 3,
                       (4, 4, 4, 4)),
}
# Prefixes of the card numbers that payment providers publish for testing. RuPay and Maestro have no widely
# published test range: add your own to config/test_bins.csv (issuer,bin) or switch off test_bins_only.
DEFAULT_TEST_BINS = {
    "visa": ("411111", "401288", "424242"),
    "mastercard": ("555555", "510510", "222300"),
    "amex": ("378282", "371449"),
    "discover": ("601111", "601100"),
    "diners": ("305693", "385200"),
    "jcb": ("353011", "356600"),
}
NETWORK_CHOICES = tuple(NETWORKS) + ("mixed",)
NETWORK_PARAMS = (
    Param("network", "choice", "Card type (network)", "visa", NETWORK_CHOICES),
    Param("mix", "dict", "Mixed: weights, e.g. visa:50,mastercard:30,amex:20 (empty = all types evenly)", None),
    Param("test_bins_only", "bool", "Only published test card prefixes", True),
)


def format_number(number: str, network: str) -> str:
    groups = NETWORKS[network].groups if network in NETWORKS else (4,) * (len(number) // 4 + 1)
    parts, i = [], 0
    for g in groups:
        if i < len(number):
            parts.append(number[i:i + g])
        i += g
    if i < len(number):
        parts.append(number[i:])
    return " ".join(parts)


class _CardPolicy(Policy):
    entity_kind = "card"
    renamed = {"issuer": "network"}  # older templates

    @classmethod
    def normalise_config(cls, config: dict) -> dict:
        if config.get("network") == "any":
            config = {**config, "network": "mixed"}
        return config

    def setup(self):
        self._setup_networks()

    def _setup_networks(self) -> None:
        network = self.p.get("network") or "visa"
        test_only = self.p.get("test_bins_only", True)
        if network == "mixed":
            mix = self.p.get("mix")
            weighted = parse_weighted(mix) if mix else [(n, 1.0) for n in NETWORKS]
        else:
            weighted = [(network, 1.0)]
        bins_file = self.env.config_rows("test_bins.csv", ("issuer", "bin"))
        self.choices: list[tuple[str, tuple[str, ...]]] = []
        weights: list[float] = []
        skipped = []
        for name, weight in weighted:
            name = str(name).strip().lower()
            if name not in NETWORKS:
                raise ConfigError(f"Unknown card type {name!r}; use one of {', '.join(NETWORKS)}")
            prefixes = NETWORKS[name].prefixes
            if test_only:
                configured = tuple(r["bin"] for r in bins_file if r["issuer"].strip().lower() == name)
                prefixes = configured or DEFAULT_TEST_BINS.get(name, ())
                if not prefixes:
                    skipped.append(name)
                    continue
            self.choices.append((name, prefixes))
            weights.append(float(weight))
        if not self.choices:
            raise ConfigError(f"No test card prefixes for {', '.join(skipped)}; add them to config/test_bins.csv "
                              f"or turn off 'Only published test card prefixes'")
        if skipped and network != "mixed":
            raise ConfigError(f"No test card prefixes for {skipped[0]}")
        self.skipped = skipped
        self.cum = list(itertools.accumulate(weights))

    def build_entity(self, rng) -> Card:
        name, prefixes = rng.choices(self.choices, cum_weights=self.cum, k=1)[0]
        body = rng.choice(prefixes)
        body += "".join(str(rng.randint(0, 9)) for _ in range(NETWORKS[name].length - 1 - len(body)))
        return Card(network=name, number=body + checksums.luhn_check_digit(body))

    def card(self, row) -> Card:
        return row.entity("card", self.group)

    def validate(self):
        if getattr(self, "skipped", None):
            return [self.issue("warning", "no test card prefixes for " + ", ".join(self.skipped)
                               + "; those card types are left out of the mix")]
        return []


@register
class CardNumberPolicy(_CardPolicy):
    id, label = "card_number", "Credit card number"
    params = NETWORK_PARAMS + (Param("formatted", "bool", "Group digits with spaces", False),)

    def _text(self, card: Card) -> str:
        return format_number(card.number, card.network) if self.p["formatted"] else card.number

    def entity_fits(self, card) -> bool:
        return self.fits(self._text(card))

    def generate(self, row, rng):
        return self._text(self.card(row))

    def max_length(self):
        longest = max(NETWORKS[n].length for n, _ in self.choices)
        return longest + (3 if self.p["formatted"] else 0)


@register
class CardTypePolicy(_CardPolicy):
    """The network of the row's card, e.g. VISA when the card number in the same group starts with 4."""
    id, label = "card_type", "Card type (network)"
    params = NETWORK_PARAMS + (Param("style", "choice", "Written as", "upper", ("upper", "name", "code")),)

    def _text(self, card: Card) -> str:
        style = self.p["style"]
        if style == "code":
            return card.network
        label = NETWORKS[card.network].label
        return label.upper() if style == "upper" else label

    def entity_fits(self, card) -> bool:
        return self.fits(self._text(card))

    def generate(self, row, rng):
        return self._text(self.card(row))

    def max_length(self):
        return max(len(self._text(Card(n, ""))) for n, _ in self.choices)

    def value_space(self):
        return len(self.choices)


@register
class CardExpiryPolicy(_CardPolicy):
    id, label = "card_expiry", "Card expiry"
    params = (Param("years_ahead", "int", "Up to N years ahead", 5),
              Param("issue_column", "column", "Issue date column (expiry comes after it)", None),
              Param("format", "str", "Format for string columns", "%m/%y"))

    def dependencies(self):
        return {self.p["issue_column"].upper()} if self.p["issue_column"] else set()

    def generate(self, row, rng):
        card = self.card(row)
        if card.expiry is None:
            start = self.env.reference_date
            issued = row.values.get(self.p["issue_column"].upper()) if self.p["issue_column"] else None
            if isinstance(issued, datetime):
                issued = issued.date()
            if isinstance(issued, date) and issued > start:
                start = issued
            first = start.replace(day=1)
            month_start = add_months(first, rng.randint(1, max(self.p["years_ahead"], 1) * 12))
            card.expiry = date.fromordinal(add_months(month_start, 1).toordinal() - 1)  # last day of month
        if self.column.type == "STRING":
            return card.expiry.strftime(self.p["format"])
        return card.expiry


@register
class CvvPolicy(_CardPolicy):
    id, label = "cvv", "Card CVV"
    params = (Param("card_column", "column", "Card number column (only if it is in another entity group)", None),)

    def dependencies(self):
        return {self.p["card_column"].upper()} if self.p["card_column"] else set()

    def generate(self, row, rng):
        if self.p["card_column"]:  # older templates: look at the other column's value
            number = str(row.values.get(self.p["card_column"].upper()) or "").replace(" ", "")
            digits = 4 if number[:2] in ("34", "37") else 3
            return "".join(str(rng.randint(0, 9)) for _ in range(digits))
        card = self.card(row)
        if card.cvv is None:
            card.cvv = "".join(str(rng.randint(0, 9)) for _ in range(NETWORKS[card.network].cvv_length))
        return card.cvv
