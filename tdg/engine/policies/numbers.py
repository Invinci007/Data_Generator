"""Integer, decimal, sequence, UUID and boolean policies."""
from __future__ import annotations

import uuid
from decimal import Decimal

from ..errors import ConfigError
from .base import Param, Policy, register


def _integer_limit(column) -> int | None:
    """Largest absolute value that fits the column's precision/scale, if declared."""
    if column.precision:
        return 10 ** (column.precision - (column.scale or 0)) - 1
    return None


@register
class IntegerPolicy(Policy):
    id, label = "integer", "Integer"
    params = (
        Param("min", "int", "Minimum", 0),
        Param("max", "int", "Maximum (default: column precision or 1,000,000)", None),
        Param("step", "int", "Step", 1),
        Param("distribution", "choice", "Distribution", "uniform", ("uniform", "normal")),
        Param("mean", "float", "Mean (normal)", None),
        Param("stddev", "float", "Std deviation (normal)", None),
    )

    def setup(self):
        limit = _integer_limit(self.column)
        self.lo = self.p["min"]
        self.hi = self.p["max"] if self.p["max"] is not None else (limit if limit is not None else 1_000_000)
        self.step = self.p["step"]
        if self.step < 1 or self.lo > self.hi:
            raise ConfigError("integer: need step >= 1 and min <= max")
        if limit is not None and (self.hi > limit or self.lo < -limit):
            raise ConfigError(f"integer range {self.lo}..{self.hi} does not fit precision {self.column.precision}")
        self.steps = (self.hi - self.lo) // self.step

    def generate(self, row, rng):
        if self.p["distribution"] == "normal":
            mean = self.p["mean"] if self.p["mean"] is not None else (self.lo + self.hi) / 2
            sd = self.p["stddev"] if self.p["stddev"] is not None else max((self.hi - self.lo) / 6, 1)
            k = round((rng.gauss(mean, sd) - self.lo) / self.step)
            k = min(max(k, 0), self.steps)
        else:
            k = rng.randint(0, self.steps)
        return self.lo + k * self.step

    def value_space(self):
        return self.steps + 1

    def max_length(self):
        return max(len(str(self.lo)), len(str(self.hi))) if self.column.type == "STRING" else None


@register
class DecimalPolicy(Policy):
    id, label = "decimal", "Decimal"
    params = (
        Param("min", "float", "Minimum", 0.0),
        Param("max", "float", "Maximum (default: column precision or 1,000,000)", None),
        Param("scale", "int", "Decimal places (default: column scale or 2)", None),
        Param("distribution", "choice", "Distribution", "uniform", ("uniform", "normal")),
    )

    def setup(self):
        col = self.column
        self.scale = self.p["scale"] if self.p["scale"] is not None else (col.scale if col.scale is not None else 2)
        self.quantum = Decimal(1).scaleb(-self.scale)
        limit = None
        if col.precision:
            limit = Decimal(10) ** (col.precision - self.scale) - self.quantum
        hi = self.p["max"]
        self.lo = Decimal(str(self.p["min"])).quantize(self.quantum)
        self.hi = (Decimal(str(hi)) if hi is not None else min(limit, Decimal(1_000_000)) if limit is not None
                   else Decimal(1_000_000)).quantize(self.quantum)
        if self.lo > self.hi:
            raise ConfigError("decimal: min is greater than max")
        if limit is not None and (self.hi > limit or self.lo < -limit):
            raise ConfigError(f"decimal range {self.lo}..{self.hi} does not fit "
                              f"NUMBER({col.precision},{self.scale})")
        self.units = int((self.hi - self.lo) / self.quantum)

    def generate(self, row, rng):
        if self.p["distribution"] == "normal":
            k = round(rng.gauss(self.units / 2, max(self.units / 6, 1)))
            k = min(max(k, 0), self.units)
        else:
            k = rng.randint(0, self.units)
        value = self.lo + self.quantum * k
        return float(value) if self.column.type == "FLOAT" else value

    def value_space(self):
        return self.units + 1


@register
class SequencePolicy(Policy):
    id, label = "sequence", "Sequence"
    params = (
        Param("start", "str", "Start (number or auto)", "auto"),
        Param("increment", "int", "Increment", 1),
        Param("padding", "int", "Zero-pad width (string columns)", 0),
    )

    def setup(self):
        start = str(self.p["start"]).strip().lower()
        if start != "auto" and not start.lstrip("-").isdigit():
            raise ConfigError("sequence start must be a number or 'auto'")
        if self.p["increment"] == 0:
            raise ConfigError("sequence increment cannot be 0")
        self._next: int | None = None

    def _first(self) -> int:
        start = str(self.p["start"]).strip().lower()
        return self.env.key_start(self.table.name, self.column.name) if start == "auto" else int(start)

    def start_at(self, row_index):
        self._next = self._first() + row_index * self.p["increment"]

    def parallel_problem(self):
        if str(self.p["start"]).strip().lower() == "auto" and self.env.key_allocator is not None:
            return f"the sequence of {self.column.name} continues from the values in the database"
        return ""

    def unique_across_chunks(self):
        return True

    def generate(self, row, rng):
        if self._next is None:
            self._next = self._first()
        value = self._next
        self._next += self.p["increment"]
        if self.column.type == "STRING":
            return str(value).zfill(self.p["padding"])
        return value

    def row_limit(self):
        c = self.column
        digits = c.length if c.type == "STRING" else (c.precision - (c.scale or 0) if c.precision else None)
        start = str(self.p["start"]).strip().lower()
        if not digits or start == "auto" or self.p["increment"] < 0:
            return None
        return max((10 ** digits - int(start)) // self.p["increment"], 0)


@register
class UuidPolicy(Policy):
    id, label = "uuid", "UUID / GUID"

    def unique_across_chunks(self):
        return True  # 122 random bits, from a different random stream in each chunk

    def generate(self, row, rng):
        value = uuid.UUID(int=rng.getrandbits(128), version=4)
        return value.bytes if self.column.type == "BINARY" else str(value)

    def max_length(self):
        return 36 if self.column.type == "STRING" else None


@register
class BooleanPolicy(Policy):
    id, label = "boolean", "Boolean / flag"
    params = (Param("style", "choice", "Style for text columns", "Y/N", ("Y/N", "1/0", "T/F", "true/false")),
              Param("true_pct", "float", "True %", 50.0))

    def generate(self, row, rng):
        flag = rng.random() * 100 < self.p["true_pct"]
        kind = self.column.type
        if kind == "BOOLEAN":
            return flag
        if kind in ("INTEGER", "DECIMAL", "FLOAT"):
            return 1 if flag else 0
        yes, no = self.p["style"].split("/")
        return yes if flag else no

    def value_space(self):
        return 2
