"""Planning: build policies per column, order columns by dependencies, order tables by FKs, validate."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .environment import Environment
from .errors import ConfigError, ExpressionError, Issue
from .expr import SafeExpression
from .job import Job, TableJob
from .model import Column, TableSpec
from .policies import Policy, create_policy
from .policies.lists import ForeignKeyPolicy


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "y", "yes", "true", "t")
    return bool(value)


def resolve_table(name: str, job_tables: list[str]) -> str:
    """Match 'CUSTOMER' to 'CORE.CUSTOMER' (or vice versa) when unambiguous; returns upper case."""
    name = name.upper()
    if name in job_tables:
        return name
    short = name.split(".")[-1]
    matches = [t for t in job_tables if t.split(".")[-1] == short]
    return matches[0] if len(matches) == 1 else name


@dataclass
class ColumnPlan:
    column: Column
    policy: Policy
    null_pct: float = 0.0
    unique: bool = False
    fixed: Any = None
    prefix: str = ""
    suffix: str = ""
    case: str = "none"
    trim: bool = True
    rules: list[tuple[SafeExpression, Policy]] = field(default_factory=list)
    deps: set[str] = field(default_factory=set)

    @property
    def name(self) -> str:
        return self.column.key

    @property
    def entity_based(self) -> bool:
        return self.policy.entity_kind is not None or any(p.entity_kind for _, p in self.rules)


@dataclass
class TablePlan:
    name: str  # job table name, upper case
    spec: TableSpec
    job: TableJob
    order: list[ColumnPlan]
    output: list[Column]
    issues: list[Issue]
    entity_policies: dict[tuple[str, str], list[Policy]]
    entity_links: dict[str, tuple[str, str]]  # group -> (FK column, parent table)
    composite_keys: list[tuple[str, ...]]
    driving_column: str | None = None

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.is_error]


def plan_table(spec: TableSpec, tjob: TableJob, env: Environment, rows: int | None = None,
               job_tables: list[str] | None = None) -> TablePlan:
    table = tjob.name.upper()
    job_tables = job_tables or [table]
    issues: list[Issue] = []

    def err(msg: str, col: str | None = None) -> None:
        issues.append(Issue("error", msg, tjob.name, col))

    def warn(msg: str, col: str | None = None) -> None:
        issues.append(Issue("warning", msg, tjob.name, col))

    # 1. columns and policies
    plans: dict[str, ColumnPlan] = {}
    for name, cfg in tjob.columns.items():
        col = spec.find(name)
        if col is None:
            err(f"column {name} does not exist in the table", name)
            continue
        if not col.insertable:
            err(f"is filled by the database ({col.generated or 'identity always'}); remove it from the job", col.name)
            continue
        if not col.supported and cfg.get("policy") not in ("constant", "default"):
            err(f"type {col.native_type or col.type} cannot be generated; use the constant or default policy",
                col.name)
            continue
        try:
            policy = create_policy(col, cfg, env, spec)
        except (ConfigError, ExpressionError) as exc:
            err(str(exc), col.name)
            continue
        cp = ColumnPlan(column=col, policy=policy, unique=_flag(cfg.get("unique", False)),
                        fixed=cfg.get("fixed"), prefix=str(cfg.get("prefix") or ""),
                        suffix=str(cfg.get("suffix") or ""), case=str(cfg.get("case") or "none"),
                        trim=_flag(cfg.get("trim", True)))
        try:
            cp.null_pct = float(cfg.get("null_pct") or 0)
        except (TypeError, ValueError):
            err("null_pct must be a number", col.name)
        if not 0 <= cp.null_pct <= 100:
            err("null_pct must be between 0 and 100", col.name)
        if cp.null_pct and not col.nullable:
            warn("is NOT NULL: null % forced to 0", col.name)
            cp.null_pct = 0.0
        if cp.case not in ("none", "upper", "lower", "title"):
            err("case must be none, upper, lower or title", col.name)
        plans[col.key] = cp

    for col in spec.columns:
        if col.needs_value and col.key not in plans and not any(i.column == col.name for i in issues):
            err("is NOT NULL with no default, so it must be selected and given a policy", col.name)

    for fk in (cp.policy for cp in plans.values()):
        if isinstance(fk, ForeignKeyPolicy):
            fk.ref_table = resolve_table(fk.ref_table, job_tables)
            fk.self_ref = fk.ref_table == table

    # 2. keys from metadata
    single_unique = [k[0] for k in spec.unique_keys if len(k) == 1]
    if len(spec.primary_key) == 1:
        single_unique.append(spec.primary_key[0])
    for name in single_unique:
        if name.upper() in plans:
            plans[name.upper()].unique = True
    composite = []
    for key in ([spec.primary_key] if len(spec.primary_key) > 1 else []) + [k for k in spec.unique_keys if len(k) > 1]:
        cols = tuple(c.upper() for c in key)
        if all(c in plans for c in cols):
            composite.append(cols)

    # 3. conditional rules
    for rule in tjob.rules:
        try:
            cond = SafeExpression(rule["when"])
        except ExpressionError as exc:
            err(f"rule {rule['when']!r}: {exc}")
            continue
        for target, alt_cfg in rule["then"].items():
            cp = plans.get(target.upper())
            if cp is None:
                err(f"rule {rule['when']!r} targets {target}, which is not generated")
                continue
            try:
                cp.rules.append((cond, create_policy(cp.column, alt_cfg, env, spec)))
            except (ConfigError, ExpressionError) as exc:
                err(f"rule {rule['when']!r}: {exc}", cp.column.name)

    # 4. entity links (cross-table consistency) and entity groups
    entity_links: dict[str, tuple[str, str]] = {}
    for group, fk_col in tjob.entity_source.items():
        cp = plans.get(fk_col.upper())
        if cp is None or not isinstance(cp.policy, ForeignKeyPolicy):
            err(f"entity_source {group!r} must name a foreign_key column (got {fk_col})")
            continue
        entity_links[group] = (cp.name, cp.policy.ref_table)
    entity_policies: dict[tuple[str, str], list[Policy]] = {}
    for cp in plans.values():
        for pol in [cp.policy] + [alt for _, alt in cp.rules]:
            if pol.entity_kind:
                entity_policies.setdefault((pol.entity_kind, pol.group), []).append(pol)

    # 5. dependencies and column order
    for cp in plans.values():
        deps = set(cp.policy.dependencies())
        for cond, alt in cp.rules:
            deps |= cond.names | alt.dependencies()
        for pol in [cp.policy] + [alt for _, alt in cp.rules]:
            if pol.entity_kind and pol.group in entity_links:
                deps.add(entity_links[pol.group][0])
        for dep in sorted(deps - set(plans)):
            if spec.find(dep):
                err(f"depends on {dep}, which is not generated", cp.column.name)
            else:
                err(f"refers to unknown column {dep}", cp.column.name)
        if cp.name in deps:
            err("depends on itself", cp.column.name)
        cp.deps = (deps & set(plans)) - {cp.name}

    order: list[ColumnPlan] = []
    remaining = dict(plans)
    done: set[str] = set()
    while remaining:
        ready = [k for k, cp in remaining.items() if cp.deps <= done]
        if not ready:
            err("dependency cycle between columns: " + ", ".join(cp.column.name for cp in remaining.values()))
            order.extend(remaining.values())
            break
        for k in ready:
            order.append(remaining.pop(k))
            done.add(k)

    # 6. driving parent
    driving_column = None
    if tjob.driving_parent:
        parent = resolve_table(tjob.driving_parent, job_tables)
        for cp in plans.values():
            if isinstance(cp.policy, ForeignKeyPolicy) and cp.policy.ref_table == parent:
                driving_column = cp.name
                break
        if driving_column is None:
            err(f"driving_parent {tjob.driving_parent} has no foreign_key column referencing it")

    # 7. per-column checks
    for cp in plans.values():
        col = cp.column
        for pol in [cp.policy] + [alt for _, alt in cp.rules]:
            issues.extend(pol.validate())
        if col.type == "STRING" and col.length:
            longest = cp.policy.max_length()
            if longest is not None:
                longest += len(cp.prefix) + len(cp.suffix)
                if longest > col.length:
                    if cp.trim and cp.unique and cp.policy.sequence_cut(col.length - len(cp.prefix)):
                        # {{SEQ:8}} in 5 characters keeps 00000 on every row, so values would repeat
                        err(f"values up to {longest} characters do not fit length {col.length}: cutting them removes "
                            f"the end of the sequence, the part that changes, so values repeat, and this column must "
                            f"be unique. Use a pattern of at most {col.length} characters, such as "
                            f"{{{{SEQ:{col.length}}}}} or [A-Z0-9]{{{col.length}}}, or make the column longer",
                            col.name)
                    elif cp.trim and cp.policy.entity_kind is None:
                        warn(f"values up to {longest} characters will be trimmed to {col.length}", col.name)
                    elif not cp.trim:
                        err(f"values up to {longest} characters do not fit length {col.length}", col.name)
        if cp.unique and rows:
            if cp.fixed is not None and rows > 1:
                err("is unique but has a fixed value", col.name)
            space = cp.policy.value_space()
            if space is not None and space < rows and not cp.rules:
                err(f"unique value space ({space:,}) is smaller than the requested rows ({rows:,})", col.name)

    output = [c for c in spec.columns if c.key in plans and not plans[c.key].policy.omit]
    return TablePlan(name=table, spec=spec, job=tjob, order=order, output=output, issues=issues,
                     entity_policies=entity_policies, entity_links=entity_links, composite_keys=composite,
                     driving_column=driving_column)


def _ref_tables(tjob: TableJob, job_tables: list[str]) -> set[str]:
    refs = set()
    for cfg in tjob.columns.values():
        if cfg.get("policy") in ("foreign_key", "lookup") and cfg.get("ref"):
            refs.add(resolve_table(str(cfg["ref"]).rpartition(".")[0], job_tables))
    if tjob.driving_parent:
        refs.add(resolve_table(tjob.driving_parent, job_tables))
    return refs


def table_order(job: Job, specs: dict[str, TableSpec] | None = None) -> list[TableJob]:
    """Parents before children (topological order of the FK graph within the job)."""
    names = [t.name.upper() for t in job.tables]
    deps: dict[str, set[str]] = {}
    for t in job.tables:
        refs = _ref_tables(t, names)
        spec = (specs or {}).get(t.name.upper())
        if spec is not None:
            refs |= {resolve_table(fk.ref_table, names) for fk in spec.foreign_keys}
        deps[t.name.upper()] = {r for r in refs if r in names and r != t.name.upper()}
    ordered: list[TableJob] = []
    done: set[str] = set()
    remaining = {t.name.upper(): t for t in job.tables}
    while remaining:
        ready = [k for k in remaining if deps[k] <= done]
        if not ready:
            raise ConfigError("Circular foreign keys between tables: " + ", ".join(remaining)
                              + ". Defer one constraint or load in two passes.")
        for k in ready:
            ordered.append(remaining.pop(k))
            done.add(k)
    return ordered


def estimated_rows(job: Job) -> dict[str, int]:
    """Rows per table; for driving_parent tables, parent rows x max children."""
    names = [t.name.upper() for t in job.tables]
    by_name = {t.name.upper(): t for t in job.tables}
    result: dict[str, int] = {}

    def est(name: str, depth: int = 0) -> int:
        if name in result:
            return result[name]
        t = by_name[name]
        if t.driving_parent and depth < len(names):
            parent = resolve_table(t.driving_parent, names)
            cpp = t.children_per_parent
            hi = cpp[1] if isinstance(cpp, list) else int(cpp)
            n = est(parent, depth + 1) * hi if parent in by_name else 0
        else:
            n = t.rows or 0
        result[name] = n
        return n

    for name in names:
        est(name)
    return result
