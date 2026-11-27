"""Row builder: generates rows table by table, keeping entities, uniqueness and FKs consistent."""
from __future__ import annotations

import dataclasses
from collections import Counter
from decimal import Decimal
from typing import Any, Callable, Iterator

from .coerce import coerce
from .entities import ENTITY_BUILDERS
from .environment import Environment
from .errors import ConfigError, Issue, ValueSpaceExhausted
from .job import Job, TableJob
from .model import TableSpec
from .planner import ColumnPlan, TablePlan, estimated_rows, plan_table, resolve_table, table_order
from .policies.lists import ForeignKeyPolicy
from .policies.names import ascii_fold
from .seeding import rng_for


class _RedrawRow(Exception):
    """Internal: start the row again (entity collision, NULL in NOT NULL, composite key clash)."""


def _norm(value: Any) -> Any:
    return value.casefold() if isinstance(value, str) else value


class RowContext:
    """What a policy sees while one row is being built."""

    def __init__(self, gen: "TableGenerator", index: int, driving: dict | None) -> None:
        self.gen = gen
        self.index = index
        self.values: dict[str, Any] = {}
        self.driving: dict[str, Any] = driving or {}
        self.entities: dict[tuple[str, str], Any] = {}
        self.pending: dict[str, Any] = {}
        self.pending_composite: dict[tuple, tuple] = {}

    def has_entity(self, kind: str, group: str = "default") -> bool:
        return (kind, group) in self.gen.plan.entity_policies or group in self.gen.plan.entity_links

    def entity(self, kind: str, group: str = "default"):
        key = (kind, group)
        if key not in self.entities:
            self.entities[key] = self.gen.make_entity(self, kind, group)
        return self.entities[key]


class TableGenerator:
    def __init__(self, plan: TablePlan, env: Environment, key_columns: tuple[str, ...] = (),
                 entity_cache_groups: dict[str, str] | None = None, chunk: int | None = None,
                 first_row: int = 0) -> None:
        """chunk and first_row: parallel generation. Each chunk has its own random streams and sequence numbers, so
        the same seed gives the same chunk whichever process builds it."""
        self.plan = plan
        self.env = env
        self.table = plan.name
        self.key_columns = key_columns
        self.entity_cache_groups = entity_cache_groups or {}
        table_seed = getattr(plan.job, "seed", None)
        self.seed = env.seed if table_seed is None else table_seed  # per-table override of the job seed
        self.chunk_parts = () if chunk is None else ("__chunk__", chunk)
        self.col_rngs = {cp.name: rng_for(self.seed, self.table, cp.name, *self.chunk_parts) for cp in plan.order}
        self.entity_rngs: dict[tuple[str, str], Any] = {}
        self.index = first_row
        if chunk is not None:
            for cp in plan.order:
                for policy in [cp.policy] + [alt for _, alt in cp.rules]:
                    policy.start_at(first_row)
        self.stats: Counter = Counter()
        self.seen: dict[str, set] = {}
        for cp in plan.order:
            if cp.unique:
                existing = env.existing_unique(self.table, [cp.name]) if env.existing_unique else ()
                self.seen[cp.name] = {_norm(v) for v in existing}
        self.seen_composite: dict[tuple, set] = {}
        for cols in plan.composite_keys:
            existing = env.existing_unique(self.table, list(cols)) if env.existing_unique else ()
            self.seen_composite[cols] = {tuple(_norm(v) for v in t) for t in existing}

    # --- entities -------------------------------------------------------------------------

    def make_entity(self, row: RowContext, kind: str, group: str):
        link = self.plan.entity_links.get(group)
        if link:
            fk_col, parent = link
            cached = self.env.entity_cache.get((parent, group), {}).get(row.values.get(fk_col))
            if cached and kind in cached:
                return dataclasses.replace(cached[kind])
            self.stats["entities_not_linked"] += 1
        key = (kind, group)
        rng = self.entity_rngs.get(key)
        if rng is None:
            rng = self.entity_rngs[key] = rng_for(self.seed, self.table, "entity", kind, group, *self.chunk_parts)
        policies = self.plan.entity_policies.get(key, [])
        if kind in ENTITY_BUILDERS:
            profile = self.env.require_profile()
            build = lambda: ENTITY_BUILDERS[kind](rng, profile, self.env.country)  # noqa: E731
        else:  # e.g. cards: built by a policy of the group (card_number first, so its card type settings win)
            builders = sorted((p for p in policies if hasattr(p, "build_entity")),
                              key=lambda p: (p.id != "card_number", p.id != "card_type"))
            if not builders:
                raise ConfigError(f"{self.table}: no policy can build a {kind} for entity group {group!r}")
            build = lambda: builders[0].build_entity(rng)  # noqa: E731
        entity = None
        for _ in range(self.env.entity_retries):
            entity = build()
            if all(p.entity_fits(entity) for p in policies):
                return entity
        self.stats["entities_too_long"] += 1
        return entity

    # --- rows -------------------------------------------------------------------------------

    def next_row(self, driving: dict | None = None) -> dict[str, Any]:
        for _ in range(self.env.row_retries):
            row = RowContext(self, self.index, driving)
            try:
                for cp in self.plan.order:
                    row.values[cp.name] = self._value(cp, row)
                self._check_composites(row)
            except _RedrawRow:
                self.stats["row_redraws"] += 1
                continue
            self._commit(row)
            self.index += 1
            return {col.name: row.values[col.key] for col in self.plan.output}
        raise ValueSpaceExhausted(
            f"{self.table}: no valid row after {self.env.row_retries} attempts "
            f"(unique values exhausted, composite key clashes, or NULL produced for a NOT NULL column)")

    def _value(self, cp: ColumnPlan, row: RowContext) -> Any:
        rng = self.col_rngs[cp.name]
        for _ in range(self.env.unique_retries if cp.unique else 1):
            try:
                value = self._raw(cp, row, rng)
            except ValueSpaceExhausted as exc:
                raise ValueSpaceExhausted(f"{self.table}.{cp.column.name}: {exc} after {self.index:,} rows. Rows written "
                                          f"so far stay. Use a wider pattern or fewer rows.") from exc
            if value is None:
                if not cp.column.nullable:
                    raise _RedrawRow()
                return None
            if not cp.unique:
                return value
            key = _norm(value)
            if key not in self.seen[cp.name]:
                row.pending[cp.name] = key
                return value
            if cp.entity_based:
                raise _RedrawRow()  # a new Person/Address is needed, which affects other columns
        raise ValueSpaceExhausted(f"{self.table}.{cp.column.name}: no new unique value after "
                                  f"{self.env.unique_retries} attempts; the value space is exhausted")

    def _raw(self, cp: ColumnPlan, row: RowContext, rng) -> Any:
        if cp.fixed is not None:
            value = cp.fixed
        else:
            if cp.null_pct and rng.random() * 100 < cp.null_pct:
                return None
            policy = cp.policy
            for cond, alt in cp.rules:
                if cond.evaluate(row.values):
                    policy = alt
                    break
            value = policy.generate(row, rng)
        return self._post(cp, value)

    def _post(self, cp: ColumnPlan, value: Any) -> Any:
        col = cp.column
        try:
            value = coerce(value, col)
        except (ValueError, TypeError) as exc:
            raise ConfigError(f"{self.table}.{col.name}: {value!r} cannot be stored as {col.type}: {exc}") from exc
        if col.type in ("INTEGER", "DECIMAL") and col.precision and value is not None:
            scale = col.scale or 0
            if abs(Decimal(value)) >= Decimal(10) ** (col.precision - scale):
                largest = Decimal(10) ** (col.precision - scale) - Decimal(1).scaleb(-scale)
                raise ConfigError(f"{self.table}.{col.name}: {value} does not fit {col.type}({col.precision},{scale}) "
                                  f"(largest {largest}); change its policy or expression")
        if col.type != "STRING" or value is None:
            return value
        value = f"{cp.prefix}{value}{cp.suffix}"
        if cp.case == "upper":
            value = value.upper()
        elif cp.case == "lower":
            value = value.lower()
        elif cp.case == "title":
            value = value.title()
        if col.ascii_only and not value.isascii():
            value = ascii_fold(value)
            self.stats[f"ascii_folded:{col.name}"] += 1
        if value == "":
            return None  # Oracle stores '' as NULL; treat it the same everywhere
        if cp.trim and col.length:
            if col.char_semantics:
                if len(value) > col.length:
                    value = value[:col.length]
                    self.stats[f"trimmed:{col.name}"] += 1
            elif len(value.encode("utf-8")) > col.length:
                while len(value.encode("utf-8")) > col.length:
                    value = value[:-1]
                self.stats[f"trimmed:{col.name}"] += 1
        return value

    def _check_composites(self, row: RowContext) -> None:
        for cols, seen in self.seen_composite.items():
            key = tuple(_norm(row.values.get(c)) for c in cols)
            if any(k is None for k in key):
                continue
            if key in seen:
                raise _RedrawRow()
            row.pending_composite[cols] = key

    def _commit(self, row: RowContext) -> None:
        for name, key in row.pending.items():
            self.seen[name].add(key)
        for cols, key in row.pending_composite.items():
            self.seen_composite[cols].add(key)
        for col in self.key_columns:
            value = row.values.get(col)
            if value is not None:
                self.env.generated_keys.setdefault((self.table, col), []).append(value)
        for group, ref_col in self.entity_cache_groups.items():
            entities = {kind: e for (kind, g), e in row.entities.items() if g == group}
            if entities:
                self.env.entity_cache.setdefault((self.table, group), {})[row.values.get(ref_col)] = entities


class JobRunner:
    """Plans every table, then generates rows parents-first. Yields (plan, batch) pairs."""

    def __init__(self, job: Job, env: Environment, specs: dict[str, TableSpec]) -> None:
        self.job = job
        self.env = env
        self.specs = {k.upper(): v for k, v in specs.items()}
        self.names = [t.name.upper() for t in job.tables]
        self.issues: list[Issue] = []
        self.plans: dict[str, TablePlan] = {}
        self.stats: dict[str, Counter] = {}

    def plan(self) -> list[Issue]:
        self.issues = [Issue("warning", w) for w in self.job.warnings]
        self.plans = {}
        try:
            ordered = table_order(self.job, self.specs)
        except ConfigError as exc:
            self.issues.append(Issue("error", str(exc)))
            return self.issues
        rows = estimated_rows(self.job)
        for tjob in ordered:
            key = tjob.name.upper()
            spec = self.specs.get(key)
            if spec is None:
                self.issues.append(Issue("error", "no table metadata (connect to the database or add 'schema')",
                                         tjob.name))
                continue
            plan = plan_table(spec, tjob, self.env, rows.get(key), self.names)
            self.plans[key] = plan
            self.issues.extend(plan.issues)
        return self.issues

    def _key_columns(self) -> dict[str, set[str]]:
        """Columns whose generated values other tables (or the table itself) reference."""
        refs: dict[str, set[str]] = {}
        for plan in self.plans.values():
            for cp in plan.order:
                for pol in [cp.policy] + [alt for _, alt in cp.rules]:
                    if isinstance(pol, ForeignKeyPolicy):
                        refs.setdefault(pol.ref_table, set()).add(pol.ref_column)
        return refs

    def _entity_cache_groups(self) -> dict[str, dict[str, str]]:
        groups: dict[str, dict[str, str]] = {}
        for plan in self.plans.values():
            for group, (fk_col, parent) in plan.entity_links.items():
                fk = next(cp.policy for cp in plan.order if cp.name == fk_col)
                groups.setdefault(parent, {})[group] = fk.ref_column
        return groups

    def _drivers(self, plan: TablePlan, open_ended: bool = False) -> Iterator[dict | None]:
        tjob: TableJob = plan.job
        if not plan.driving_column:
            if open_ended and tjob.file_size:  # the file size decides when this table ends
                while True:
                    yield None
            for _ in range(tjob.rows or 0):
                yield None
            return
        fk = next(cp.policy for cp in plan.order if cp.name == plan.driving_column)
        parents = self.env.parent_keys(fk.ref_table, fk.ref_column, fk.p["source"])
        cpp = tjob.children_per_parent
        lo, hi = (cpp if isinstance(cpp, list) else (cpp, cpp))
        seed = self.env.seed if plan.job.seed is None else plan.job.seed
        rng = rng_for(seed, plan.name, "__children_per_parent__")
        for key in parents:
            for _ in range(rng.randint(lo, hi)):
                yield {plan.driving_column: key}

    def run(self, limit: int | None = None, stop_after: Callable[[TablePlan, dict], bool] | None = None,
            skip: set[str] | None = None) -> Iterator[tuple[TablePlan, list[dict]]]:
        """Generate everything. limit caps rows per table (used for preview). stop_after sees each new row and ends
        the table by returning True; tables with a file size run until then. Every row generated is yielded, so a
        child never refers to a parent row that was left out. skip: tables generated elsewhere."""
        self.env.generated_keys.clear()
        self.env.entity_cache.clear()
        self.plan()
        errors = [i for i in self.issues if i.is_error]
        if errors:
            raise ConfigError("Validation failed:\n" + "\n".join(str(e) for e in errors))
        key_columns = self._key_columns()
        cache_groups = self._entity_cache_groups()
        for tjob in table_order(self.job, self.specs):
            plan = self.plans[tjob.name.upper()]
            if skip and plan.name in skip:
                continue
            gen = TableGenerator(plan, self.env, tuple(sorted(key_columns.get(plan.name, ()))),
                                 cache_groups.get(plan.name))
            self.stats[plan.name] = gen.stats
            batch: list[dict] = []
            open_ended = limit is not None or stop_after is not None
            for count, driving in enumerate(self._drivers(plan, open_ended)):
                if limit is not None and count >= limit:
                    break
                row = gen.next_row(driving)
                batch.append(row)
                if stop_after is not None and stop_after(plan, row):
                    break
                if len(batch) >= self.job.batch_size:
                    yield plan, batch
                    batch = []
            if batch:
                yield plan, batch

    def preview(self, rows: int = 20) -> dict[str, list[dict]]:
        result: dict[str, list[dict]] = {name: [] for name in self.names}
        for plan, batch in self.run(limit=rows):
            result[plan.name].extend(batch)
        return result


def specs_from_job(job: Job) -> dict[str, TableSpec]:
    """Offline metadata declared in the template ('schema' on each table)."""
    specs = {}
    for t in job.tables:
        if t.schema is not None:
            specs[t.name.upper()] = TableSpec.from_dict(t.name, t.schema)
    return specs


__all__ = ["JobRunner", "TableGenerator", "RowContext", "specs_from_job", "resolve_table"]
