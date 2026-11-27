"""Date, date of birth, timestamp and dependent-date policies. All ranges are relative to the reference date."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from ..environment import add_years
from ..errors import ConfigError
from .base import Param, Policy, parse_date_param, register


def _out(policy: Policy, value: date | datetime):
    """Shape a date/datetime for the column type; string columns use the 'format' parameter."""
    kind = policy.column.type
    if kind == "STRING":
        return value.strftime(policy.p.get("format") or ("%Y-%m-%d %H:%M:%S" if isinstance(value, datetime)
                                                         else "%Y-%m-%d"))
    if kind in ("TIMESTAMP", "TIMESTAMP_TZ"):
        return value if isinstance(value, datetime) else datetime.combine(value, time())
    if kind == "TIME":
        return value.time() if isinstance(value, datetime) else time()
    if kind == "DATE":
        return value.date() if isinstance(value, datetime) else value
    return value


def _fmt_length(policy: Policy, sample: date) -> int | None:
    if policy.column.type != "STRING":
        return None
    return len(_out(policy, sample))


@register
class DatePolicy(Policy):
    id, label = "date", "Date"
    params = (
        Param("min", "date", "Earliest (ISO, reference_date, -5y)", "-5y"),
        Param("max", "date", "Latest", "reference_date"),
        Param("distribution", "choice", "Distribution", "uniform", ("uniform", "recent")),
        Param("weekdays_only", "bool", "Weekdays only", False),
        Param("format", "str", "Format for string columns", "%Y-%m-%d"),
    )

    def setup(self):
        self.lo = parse_date_param(self.p["min"], self.env)
        self.hi = parse_date_param(self.p["max"], self.env)
        if self.lo is None or self.hi is None or self.lo > self.hi:
            raise ConfigError(f"date range {self.p['min']} .. {self.p['max']} is empty")

    def draw(self, rng) -> date:
        span = (self.hi - self.lo).days
        for _ in range(20):
            if self.p["distribution"] == "recent":
                offset = int(rng.triangular(0, span, span)) if span else 0
            else:
                offset = rng.randint(0, span)
            d = self.lo + timedelta(days=offset)
            if not self.p["weekdays_only"] or d.weekday() < 5:
                return d
        return d - timedelta(days=d.weekday() - 4) if d.weekday() > 4 else d

    def generate(self, row, rng):
        return _out(self, self.draw(rng))

    def value_space(self):
        return (self.hi - self.lo).days + 1

    def max_length(self):
        return _fmt_length(self, self.hi)


@register
class DobPolicy(Policy):
    """Date of birth. With an entity group it is stored on the Person, so every DOB/AGE column agrees."""
    id, label = "dob", "Date of birth"
    entity_kind = "person"
    params = (Param("min_age", "int", "Minimum age", 18), Param("max_age", "int", "Maximum age", 75),
              Param("format", "str", "Format for string columns", "%Y-%m-%d"))

    def setup(self):
        if not 0 <= self.p["min_age"] <= self.p["max_age"]:
            raise ConfigError("dob: need 0 <= min_age <= max_age")
        ref = self.env.reference_date
        self.hi = add_years(ref, -self.p["min_age"])
        self.lo = add_years(ref, -(self.p["max_age"] + 1)) + timedelta(days=1)

    def generate(self, row, rng):
        dob = self.lo + timedelta(days=rng.randint(0, (self.hi - self.lo).days))
        if self.env.profile is None:  # no dictionaries: DOB still works, just not shared via a Person
            return _out(self, dob)
        person = row.entity("person", self.group)
        if person.dob is None:
            person.dob = dob
        return _out(self, person.dob)

    def value_space(self):
        return (self.hi - self.lo).days + 1

    def max_length(self):
        return _fmt_length(self, self.hi)


@register
class TimestampPolicy(Policy):
    id, label = "timestamp", "Timestamp"
    params = (
        Param("min", "date", "Earliest", "-1y"),
        Param("max", "date", "Latest", "reference_date"),
        Param("business_hours", "bool", "Business hours only (Mon-Fri 09:00-17:00)", False),
        Param("format", "str", "Format for string columns", "%Y-%m-%d %H:%M:%S"),
    )

    def setup(self):
        self.lo = parse_date_param(self.p["min"], self.env)
        self.hi = parse_date_param(self.p["max"], self.env)
        if self.lo is None or self.hi is None or self.lo > self.hi:
            raise ConfigError(f"timestamp range {self.p['min']} .. {self.p['max']} is empty")

    def generate(self, row, rng):
        span = (self.hi - self.lo).days
        for _ in range(20):
            day = self.lo + timedelta(days=rng.randint(0, span))
            if not self.p["business_hours"] or day.weekday() < 5:
                break
        if self.p["business_hours"]:
            seconds = rng.randint(9 * 3600, 17 * 3600 - 1)
        else:
            seconds = rng.randint(0, 86399)
        return _out(self, datetime.combine(day, time()) + timedelta(seconds=seconds))

    def max_length(self):
        return _fmt_length(self, datetime.combine(self.hi, time(23, 59, 59)))


def _as_date(value):
    if isinstance(value, (date, datetime)):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value) if len(value) > 10 else date.fromisoformat(value)
        except ValueError:
            return None
    return None


@register
class DependentDate(Policy):
    """base + random offset, e.g. END_DATE after START_DATE, HIRE_DATE >= DOB + 18 years."""
    id, label = "dependent_date", "Dependent date"
    params = (
        Param("base", "column", "Base column", None),
        Param("offset_min", "int", "Minimum offset", 0),
        Param("offset_max", "int", "Maximum offset", 30),
        Param("unit", "choice", "Offset unit", "days", ("days", "years")),
        Param("format", "str", "Format for string columns", "%Y-%m-%d"),
    )

    def setup(self):
        if not self.p["base"]:
            raise ConfigError("dependent_date needs 'base' (the column it follows)")
        if self.p["offset_min"] > self.p["offset_max"]:
            raise ConfigError("dependent_date: offset_min is greater than offset_max")
        self.base = self.p["base"].upper()

    def dependencies(self):
        return {self.base}

    def generate(self, row, rng):
        base = _as_date(row.values.get(self.base))
        if base is None:
            return None
        n = rng.randint(self.p["offset_min"], self.p["offset_max"])
        value = add_years(base, n) if self.p["unit"] == "years" else base + timedelta(days=n)
        return _out(self, value)

    def max_length(self):
        return _fmt_length(self, date(2000, 12, 31))
