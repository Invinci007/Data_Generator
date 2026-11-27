"""Value list, constant, database default, foreign key / lookup, regex and expression policies."""
from __future__ import annotations

import itertools

from ..errors import ConfigError, PatternError
from ..expr import SafeExpression
from ..tokens import TokenContext, TokenPattern
from .base import Param, Policy, register


def parse_weighted(values) -> list[tuple[str, float]]:
    """{"A": 70, "B": 30} | ["A", "B"] | "A:70,B:30" -> [(value, weight), ...]"""
    if isinstance(values, dict):
        items = [(k, float(v)) for k, v in values.items()]
    elif isinstance(values, (list, tuple)):
        items = [(v, 1.0) for v in values]
    elif isinstance(values, str):
        items = []
        for part in values.split(","):
            part = part.strip()
            if not part:
                continue
            value, sep, weight = part.rpartition(":")
            if sep and weight.strip().replace(".", "", 1).isdigit():
                items.append((value.strip(), float(weight)))
            else:
                items.append((part, 1.0))
    else:
        raise ConfigError("values must be a dict, a list or 'A:70,B:30'")
    if not items or sum(w for _, w in items) <= 0:
        raise ConfigError("value list is empty")
    return items


@register
class ValueListPolicy(Policy):
    id, label = "value_list", "Value list"
    params = (Param("values", "dict", "Values (A:70,B:30 or list)", None),
              Param("file", "str", "CSV file under config/ (value[,weight])", None))

    def setup(self):
        if self.p["file"]:
            rows = self.env.config_rows(self.p["file"])
            if not rows:
                raise ConfigError(f"value_list file {self.p['file']} is missing or empty")
            first = next(iter(rows[0]))
            items = [(r[first], float(r.get("weight") or 1.0)) for r in rows if r.get(first)]
        elif self.p["values"] is not None:
            items = parse_weighted(self.p["values"])
        else:
            raise ConfigError("value_list needs 'values' or 'file'")
        self.values = [v for v, _ in items]
        self.cum = list(itertools.accumulate(w for _, w in items))

    def generate(self, row, rng):
        return rng.choices(self.values, cum_weights=self.cum, k=1)[0]

    def value_space(self):
        return len(set(map(str, self.values)))

    def max_length(self):
        return max(len(str(v)) for v in self.values) if self.column.type == "STRING" else None


@register
class ConstantPolicy(Policy):
    id, label = "constant", "Constant / NULL"
    params = (Param("value", "str", "Value (empty = NULL)", None),)

    def generate(self, row, rng):
        return self.p["value"]

    def value_space(self):
        return 1


@register
class DefaultPolicy(Policy):
    """Leave the column out of the insert so the database default applies."""
    id, label = "default", "Database default"
    omit = True

    def generate(self, row, rng):
        return None


@register
class ForeignKeyPolicy(Policy):
    id, label = "foreign_key", "Foreign key"
    params = (Param("ref", "str", "Parent TABLE.COLUMN (schema optional)", None),
              Param("source", "choice", "Parent keys from", "generated", ("generated", "existing", "both")))

    def setup(self):
        ref = (self.p["ref"] or "").strip()
        table, sep, column = ref.rpartition(".")
        if not sep or not table or not column:
            raise ConfigError(f"{self.id} needs ref = 'TABLE.COLUMN' (got {ref!r})")
        self.ref_table, self.ref_column = table.upper(), column.upper()
        self.self_ref = False  # set by the planner once table names are resolved
        self._keys: list | None = None

    def generate(self, row, rng):
        if self.column.key in row.driving:
            return row.driving[self.column.key]
        if self.self_ref:
            # Self-referencing FK (e.g. MANAGER_ID): only rows generated earlier in this run.
            keys = self.env.generated_keys.setdefault((self.ref_table, self.ref_column), [])
            if not keys:
                if self.column.nullable:
                    return None
                raise ConfigError(f"{self.column.name}: the first row of a NOT NULL self-referencing key "
                                  f"has no earlier row to point at; use source = existing or make it nullable")
            return rng.choice(keys)
        if self._keys is None:
            self._keys = self.env.parent_keys(self.ref_table, self.ref_column, self.p["source"])
            if not self._keys:
                raise ConfigError(f"No parent keys found in {self.ref_table}.{self.ref_column} "
                                  f"(source = {self.p['source']})")
        return rng.choice(self._keys)

    def parallel_problem(self):
        return f"{self.column.name} takes its values from {self.ref_table}"


@register
class LookupPolicy(ForeignKeyPolicy):
    """Random value from a code table, usually existing rows in the database."""
    id, label = "lookup", "Lookup from table"
    params = (Param("ref", "str", "TABLE.COLUMN", None),
              Param("source", "choice", "Values from", "existing", ("generated", "existing", "both")))


@register
class RegexPolicy(Policy):
    id, label = "regex", "Regex / custom format"
    params = (Param("pattern", "str", "Pattern (regex with {{tokens}})", None),
              Param("seq_start", "int", "First {{SEQ}} value", 1))

    def setup(self):
        if not self.p["pattern"]:
            raise ConfigError("regex policy needs 'pattern'")
        try:
            self.pattern = TokenPattern(self.p["pattern"], self.env.max_repeat, self.env.max_attempts,
                                        list_loader=self.env.list_values, date_range=self.env.date_range)
        except PatternError:
            raise
        self._seq = self.p["seq_start"]

    def _next_seq(self) -> int:
        value = self._seq
        self._seq += 1
        return value

    def dependencies(self):
        return self.pattern.dependencies()

    def generate(self, row, rng):
        ctx = TokenContext(rng=rng, row=row.values, next_sequence=self._next_seq, date_min=self.env.date_min,
                           date_max=self.env.date_max, reference_date=self.env.reference_date,
                           list_loader=self.env.list_values)
        return self.pattern.generate(ctx)

    def max_length(self):
        return self.pattern.length_range()[1]

    def value_space(self):
        if self.pattern.has_sequence:
            return None  # a sequence keeps values unique by itself
        return self.pattern.value_space()

    def row_limit(self):
        limit = self.pattern.sequence_limit()
        return None if limit is None else max(limit - self.p["seq_start"], 0)

    def sequence_cut(self, length):
        return self.pattern.sequence_cut(length)

    def start_at(self, row_index):
        self._seq = self.p["seq_start"] + row_index * self.pattern.sequence_tokens()

    def unique_across_chunks(self):
        return self.pattern.has_sequence and not self.pattern.may_redraw()


@register
class ExpressionPolicy(Policy):
    id, label = "expression", "Expression"
    params = (Param("expr", "str", "Expression, e.g. QTY * UNIT_PRICE", None),)

    def setup(self):
        if not self.p["expr"]:
            raise ConfigError("expression policy needs 'expr'")
        self.expression = SafeExpression(self.p["expr"])

    def dependencies(self):
        return set(self.expression.names)

    def generate(self, row, rng):
        return self.expression.evaluate(row.values)
