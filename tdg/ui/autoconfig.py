"""First-guess column configuration for a newly selected table (the user then adjusts it on the Columns screen)."""
from __future__ import annotations

from ..engine.hints import ColumnHints
from ..engine.model import Column, ForeignKey, TableSpec

DEFAULT_ROWS = 1000


def _fallback(col: Column) -> dict:
    """Something valid for a NOT NULL column the hints did not recognise."""
    t = col.type
    if t == "STRING":
        n = max(1, min(col.length or 8, 8))
        return {"policy": "regex", "pattern": "[A-Z]{" + str(n) + "}"}
    if t == "INTEGER":
        return {"policy": "integer"}
    if t in ("DECIMAL", "FLOAT"):
        return {"policy": "decimal"}
    if t == "DATE":
        return {"policy": "date"}
    if t in ("TIMESTAMP", "TIMESTAMP_TZ", "TIME"):
        return {"policy": "timestamp"}
    if t == "BOOLEAN":
        return {"policy": "boolean"}
    return {"policy": "uuid"}  # UUID, BINARY


def suggest_column(col: Column, hints: ColumnHints, fk: ForeignKey | None, single_pk: bool) -> dict | None:
    if fk is not None:
        return {"policy": "foreign_key", "ref": f"{fk.ref_table}.{fk.ref_columns[0]}"}
    if single_pk:
        if col.type in ("INTEGER", "DECIMAL"):
            return {"policy": "sequence", "start": "auto"}
        if col.type == "STRING":
            return {"policy": "regex", "pattern": "{{SEQ:" + str(max(1, min(col.length or 10, 12))) + "}}"}
        if col.type in ("UUID", "BINARY"):
            return {"policy": "uuid"}
    pid = hints.suggest(col)
    return {"policy": pid} if pid else None


def suggest_table(spec: TableSpec, hints: ColumnHints, rows: int = DEFAULT_ROWS) -> dict:
    fks = {fk.columns[0].upper(): fk for fk in spec.foreign_keys if len(fk.columns) == 1}
    pk = [c.upper() for c in spec.primary_key]
    columns: dict[str, dict] = {}
    for col in spec.columns:
        if not col.insertable or not col.supported:
            continue
        cfg = suggest_column(col, hints, fks.get(col.key), len(pk) == 1 and col.key in pk)
        if cfg is None:
            if not col.needs_value:
                continue
            cfg = _fallback(col)
        columns[col.name] = cfg
    return {"name": spec.name, "rows": rows, "clear": {"enabled": False, "scope": "all", "method": "auto"},
            "columns": columns}
