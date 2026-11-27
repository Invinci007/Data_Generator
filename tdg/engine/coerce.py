"""Convert policy output to the Python type that matches the column's canonical type."""
from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .model import Column

_TRUE = {"1", "y", "yes", "t", "true"}


def coerce(value: Any, column: Column) -> Any:
    """Raises ValueError when the value cannot represent the column type."""
    if value is None:
        return None
    kind = column.type
    if kind == "STRING":
        if isinstance(value, str):
            return value
        if isinstance(value, datetime):
            return value.isoformat(sep=" ")
        if isinstance(value, (date, time)):
            return value.isoformat()
        if isinstance(value, bool):
            return "Y" if value else "N"
        return str(value)
    if kind == "INTEGER":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, (float, Decimal)):
            return int(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))
        return int(str(value).strip())
    if kind == "DECIMAL":
        try:
            dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise ValueError(f"{value!r} is not a number") from exc
        if column.scale is not None:
            dec = dec.quantize(Decimal(1).scaleb(-column.scale), rounding=ROUND_HALF_UP)
        return dec
    if kind == "FLOAT":
        return float(value)
    if kind == "DATE":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        return date.fromisoformat(str(value)[:10])
    if kind in ("TIMESTAMP", "TIMESTAMP_TZ"):
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime.combine(value, time())
        return datetime.fromisoformat(str(value))
    if kind == "TIME":
        if isinstance(value, datetime):
            return value.time()
        if isinstance(value, time):
            return value
        return time.fromisoformat(str(value))
    if kind == "BOOLEAN":
        if isinstance(value, str):
            return value.strip().lower() in _TRUE
        return bool(value)
    if kind == "UUID":
        return str(value)
    if kind == "BINARY":
        return value if isinstance(value, (bytes, bytearray)) else str(value).encode("utf-8")
    return value


def fits(value: Any, column: Column) -> str | None:
    """None if the value fits the column, otherwise a short reason."""
    if value is None:
        return None if column.nullable else "NULL in a NOT NULL column"
    if column.type == "STRING" and column.length is not None:
        size = len(value) if column.char_semantics else len(value.encode("utf-8"))
        if size > column.length:
            return f"length {size} > {column.length}"
    if column.type in ("INTEGER", "DECIMAL") and column.precision:
        scale = column.scale or 0
        limit = Decimal(10) ** (column.precision - scale)
        if abs(Decimal(value)) >= limit:
            return f"{value} does not fit precision {column.precision},{scale}"
    return None
