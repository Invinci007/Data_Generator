"""Person-based policies. All columns of one entity group in a row read the same Person."""
from __future__ import annotations

import re
import unicodedata

from ..errors import ConfigError
from .base import Param, Policy, register

_FORMAT_KEYS = dict(first="A", last="B", middle="C", middle_initial="D", title="E", first_initial="F",
                    last_initial="G", nn="00", n="0", domain="x.y")


def ascii_fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).encode("ascii", "ignore").decode()


def email_part(text: str) -> str:
    """'Al Mansouri' -> 'almansouri', "O'Brien" -> 'obrien', 'José' -> 'jose'."""
    return re.sub(r"[^a-z0-9]", "", ascii_fold(text).lower())


def _check_format(fmt: str, allowed: tuple[str, ...]) -> None:
    try:
        fmt.format(**{k: _FORMAT_KEYS[k] for k in allowed})
    except (KeyError, IndexError, ValueError) as exc:
        raise ConfigError(f"Format {fmt!r} is invalid; placeholders allowed: {', '.join(allowed)}") from exc


class _PersonPolicy(Policy):
    entity_kind = "person"

    def person(self, row):
        return row.entity("person", self.group)

    def compose(self, person) -> str:
        raise NotImplementedError

    def entity_fits(self, person) -> bool:
        return self.fits(self.compose(person))

    def generate(self, row, rng):
        return self.compose(self.person(row))


@register
class FirstName(_PersonPolicy):
    id, label = "first_name", "First name"

    def compose(self, person):
        return person.first_name


@register
class LastName(_PersonPolicy):
    id, label = "last_name", "Last name"

    def compose(self, person):
        return person.last_name


@register
class MiddleName(_PersonPolicy):
    id, label = "middle_name", "Middle name / initial"
    params = (Param("initial", "bool", "Initial only", False), Param("dot", "bool", "Dot after initial", True))

    def compose(self, person):
        if self.p["initial"]:
            return person.middle_name[:1] + ("." if self.p["dot"] else "")
        return person.middle_name


_NAME_KEYS = ("first", "last", "middle", "middle_initial", "title")


@register
class FullName(_PersonPolicy):
    id, label = "full_name", "Full name"
    params = (Param("format", "str", "Format", "{first} {last}"),)

    def setup(self):
        _check_format(self.p["format"], _NAME_KEYS)

    def compose(self, person):
        return self.p["format"].format(first=person.first_name, last=person.last_name,
                                       middle=person.middle_name, middle_initial=person.middle_name[:1],
                                       title=person.title).strip()


@register
class Gender(_PersonPolicy):
    id, label = "gender", "Gender"
    params = (Param("style", "choice", "Style", "M/F", ("M/F", "Male/Female")),)

    def compose(self, person):
        if self.p["style"] == "Male/Female":
            return {"M": "Male", "F": "Female"}.get(person.gender, "Other")
        return person.gender


@register
class Title(_PersonPolicy):
    id, label = "title", "Title / salutation"

    def compose(self, person):
        return person.title


_EMAIL_KEYS = ("first", "last", "first_initial", "last_initial", "nn", "n", "domain")
DEFAULT_DOMAINS = ("example.com", "example.org", "example.net")  # RFC 2606 reserved: never real mailboxes


_LOCAL_PART_CHARS = re.compile(r"[A-Za-z0-9._+-]*")


@register
class Email(_PersonPolicy):
    """first.last27@domain by default. Separator, how many characters of each name, order and the number of
    digits are parameters; a Format (e.g. {last}_{first_initial}{nn}@{domain}) overrides them."""
    id, label = "email", "Email"
    params = (
        Param("separator", "str", "Separator between the names: . _ - + or none", "."),
        Param("first_chars", "int", "Characters from the first name (empty = whole name)", None),
        Param("last_chars", "int", "Characters from the last name (empty = whole name, 0 = leave out)", None),
        Param("order", "choice", "Order", "first_last", ("first_last", "last_first")),
        Param("digits", "int", "Digits after the name (0-6; changed when a duplicate needs a new value)", 2),
        Param("domains", "list", "Domains, comma separated (default: profile email_domains.csv)", None),
        Param("format", "str", "Advanced: format that overrides the settings above", None),
    )

    def setup(self):
        sep = self.p["separator"]
        self.sep = "" if sep is None or str(sep).strip().lower() in ("none", "") else str(sep).strip()
        if not _LOCAL_PART_CHARS.fullmatch(self.sep):
            raise ConfigError("email separator may only use letters, digits and . _ - +")
        for key in ("first_chars", "last_chars"):
            if self.p[key] is not None and self.p[key] < 0:
                raise ConfigError(f"email {key} cannot be negative")
        if self.p["first_chars"] == 0 and self.p["last_chars"] == 0:
            raise ConfigError("email needs characters from the first or the last name")
        if not 0 <= self.p["digits"] <= 6:
            raise ConfigError("email digits must be between 0 and 6")
        if self.p["format"]:
            _check_format(self.p["format"], _EMAIL_KEYS)
        domains = self.p["domains"]
        if isinstance(domains, str):
            domains = [d.strip() for d in domains.split(",") if d.strip()]
        if not domains and self.env.profile is not None:
            domains = self.env.profile.email_domains()
        self.domains = sorted(set(d.lstrip("@").lower() for d in (domains or DEFAULT_DOMAINS)))

    @staticmethod
    def _cut(text: str, n: int | None) -> str:
        return text if n is None else text[:n]

    def _render(self, person, nn: str, n: str, domain: str) -> str:
        first, last = email_part(person.first_name), email_part(person.last_name)
        if self.p["format"]:
            return self.p["format"].format(first=first, last=last, first_initial=first[:1], last_initial=last[:1],
                                           nn=nn, n=n, domain=domain).lower()
        parts = [self._cut(first, self.p["first_chars"]), self._cut(last, self.p["last_chars"])]
        if self.p["order"] == "last_first":
            parts.reverse()
        local = self.sep.join(p for p in parts if p) or first or last
        return f"{local}{nn}@{domain}".lower()

    def _digits(self, rng) -> str:
        width = self.p["digits"]
        return f"{rng.randint(0, 10 ** width - 1):0{width}d}" if width else ""

    def entity_fits(self, person):
        longest = max(self.domains, key=len)
        width = self.p["digits"]
        return self.fits(self._render(person, "9" * width, "999", longest))

    def generate(self, row, rng):
        return self._render(self.person(row), self._digits(rng), str(rng.randint(1, 999)),
                            rng.choice(self.domains))


@register
class Username(_PersonPolicy):
    id, label = "username", "Username / login"
    params = (Param("format", "str", "Format", "{first_initial}{last}"),
              Param("max_length", "int", "Max length", None))

    def setup(self):
        _check_format(self.p["format"], ("first", "last", "first_initial", "last_initial", "nn", "n"))

    def generate(self, row, rng):
        person = self.person(row)
        first, last = email_part(person.first_name), email_part(person.last_name)
        text = self.p["format"].format(first=first, last=last, first_initial=first[:1], last_initial=last[:1],
                                       nn=f"{rng.randint(0, 99):02d}", n=str(rng.randint(1, 999))).lower()
        limit = self.p["max_length"] or self.column.length
        return text[:limit] if limit else text
