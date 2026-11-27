"""Native column types -> canonical Column (type, length semantics, identity, generated)."""
from __future__ import annotations

import re

from ..engine.model import Column

UNSUPPORTED = "STRING"  # canonical placeholder for types the engine cannot generate (supported=False)


def _clean_default(text) -> str | None:
    if text is None:
        return None
    text = str(text).strip()
    return text or None


def _yes(value) -> bool:
    return str(value or "").strip().upper() in ("Y", "YES", "1", "TRUE")


# --- Oracle ------------------------------------------------------------------------------------

def oracle_column(name: str, data_type: str, data_length, char_length, char_used, precision, scale,
                  nullable: str, default, identity: str | None = None, virtual: str | None = None) -> Column:
    """Row from ALL_TAB_COLS (+ ALL_TAB_IDENTITY_COLS.GENERATION_TYPE as `identity`)."""
    t = (data_type or "").upper()
    kw = dict(name=name, nullable=str(nullable).upper() == "Y", default=_clean_default(default), native_type=t)
    if identity:
        kw["identity"] = "always" if identity.upper() == "ALWAYS" else "by_default"
    if _yes(virtual):
        kw["generated"] = "virtual"
    if t in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "VARCHAR"):
        nchar = t.startswith("N")
        chars = nchar or str(char_used or "").upper() == "C"
        length = char_length if chars and char_length else data_length
        return Column(type="STRING", length=int(length) if length else None, char_semantics=chars, **kw)
    if t == "NUMBER":
        if precision is None and scale is None:
            return Column(type="DECIMAL", **kw)  # unconstrained NUMBER: user sets the range
        if scale in (0, None) and precision is not None:
            return Column(type="INTEGER", precision=int(precision), scale=0, **kw)
        return Column(type="DECIMAL", precision=int(precision) if precision else None,
                      scale=int(scale) if scale is not None else None, **kw)
    if t in ("FLOAT", "BINARY_FLOAT", "BINARY_DOUBLE"):
        return Column(type="FLOAT", **kw)
    if t == "DATE":
        return Column(type="TIMESTAMP", **kw)  # Oracle DATE carries a time part
    if t.startswith("TIMESTAMP"):
        return Column(type="TIMESTAMP_TZ" if t.endswith("WITH TIME ZONE") and "LOCAL" not in t else "TIMESTAMP", **kw)
    if t == "RAW":
        return Column(type="BINARY", length=int(data_length) if data_length else None, **kw)
    if t == "BOOLEAN":
        return Column(type="BOOLEAN", **kw)
    if t in ("CLOB", "NCLOB", "LONG"):
        return Column(type="STRING", **kw)
    if t in ("BLOB", "LONG RAW"):
        return Column(type="BINARY", **kw)
    return Column(type=UNSUPPORTED, supported=False, **kw)


# --- Db2 LUW -------------------------------------------------------------------------------------

_DB2_INT_PRECISION = {"SMALLINT": 5, "INTEGER": 10, "INT": 10, "BIGINT": 19}


def db2_column(name: str, typename: str, length, scale, nulls: str, default, identity: str, generated: str,
               rowchange: str, codepage) -> Column:
    """Row from SYSCAT.COLUMNS."""
    t = (typename or "").strip().upper()
    kw = dict(name=name, nullable=str(nulls).strip().upper() == "Y", default=_clean_default(default), native_type=t)
    gen = str(generated or "").strip().upper()
    if _yes(identity):
        kw["identity"] = "always" if gen == "A" else "by_default"
    elif gen == "A":
        kw["generated"] = "computed"
    if _yes(rowchange):
        kw["generated"] = "row_change_timestamp"
        kw.pop("identity", None)
    bit_data = codepage is not None and int(codepage) == 0
    if t in ("CHARACTER", "CHAR", "VARCHAR", "LONG VARCHAR"):
        if bit_data:
            return Column(type="BINARY", length=int(length) if length else None, **kw)
        return Column(type="STRING", length=int(length) if length else None, char_semantics=False, **kw)
    if t in ("GRAPHIC", "VARGRAPHIC", "LONG VARGRAPHIC"):
        return Column(type="STRING", length=int(length) if length else None, char_semantics=True, **kw)
    if t in ("CLOB", "DBCLOB"):
        return Column(type="STRING", **kw)
    if t in _DB2_INT_PRECISION:
        return Column(type="INTEGER", precision=_DB2_INT_PRECISION[t], scale=0, **kw)
    if t in ("DECIMAL", "NUMERIC"):
        p, s = int(length or 0) or None, int(scale or 0)
        if s == 0 and p:
            return Column(type="INTEGER", precision=p, scale=0, **kw)
        return Column(type="DECIMAL", precision=p, scale=s, **kw)
    if t == "DECFLOAT":
        return Column(type="DECIMAL", **kw)
    if t in ("REAL", "DOUBLE", "FLOAT"):
        return Column(type="FLOAT", **kw)
    if t == "DATE":
        return Column(type="DATE", **kw)
    if t == "TIME":
        return Column(type="TIME", **kw)
    if t == "TIMESTAMP":
        return Column(type="TIMESTAMP", **kw)
    if t == "BOOLEAN":
        return Column(type="BOOLEAN", **kw)
    if t in ("BLOB", "BINARY", "VARBINARY"):
        return Column(type="BINARY", length=int(length) if length and t != "BLOB" else None, **kw)
    return Column(type=UNSUPPORTED, supported=False, **kw)


# --- SQL Server ------------------------------------------------------------------------------------

_SS_INT_PRECISION = {"tinyint": 3, "smallint": 5, "int": 10, "bigint": 19}
_SS_UNSUPPORTED = {"xml", "geography", "geometry", "hierarchyid", "sql_variant", "image", "text", "ntext"}


def sqlserver_column(name: str, type_name: str, max_length, precision, scale, is_nullable, default,
                     is_identity, is_computed, collation, identity_insert: bool = False) -> Column:
    """Row from sys.columns joined with TYPE_NAME(system_type_id) and default_constraints."""
    t = (type_name or "").lower()
    kw = dict(name=name, nullable=bool(is_nullable), default=_clean_default(default), native_type=t)
    if is_identity:
        kw["identity"] = "by_default" if identity_insert else "always"
    if is_computed:
        kw["generated"] = "computed"
    if t in ("timestamp", "rowversion"):
        kw["generated"] = "rowversion"
        return Column(type="BINARY", **kw)
    size = None if max_length in (None, -1) else int(max_length)
    if t in ("varchar", "char"):
        utf8 = bool(collation) and str(collation).upper().endswith("_UTF8")
        return Column(type="STRING", length=size, char_semantics=not utf8, ascii_only=not utf8, **kw)
    if t in ("nvarchar", "nchar"):
        return Column(type="STRING", length=size // 2 if size else None, **kw)
    if t in _SS_INT_PRECISION:
        return Column(type="INTEGER", precision=_SS_INT_PRECISION[t], scale=0, **kw)
    if t in ("decimal", "numeric"):
        p, s = int(precision or 0) or None, int(scale or 0)
        if s == 0 and p:
            return Column(type="INTEGER", precision=p, scale=0, **kw)
        return Column(type="DECIMAL", precision=p, scale=s, **kw)
    if t == "money":
        return Column(type="DECIMAL", precision=19, scale=4, **kw)
    if t == "smallmoney":
        return Column(type="DECIMAL", precision=10, scale=4, **kw)
    if t in ("float", "real"):
        return Column(type="FLOAT", **kw)
    if t == "bit":
        return Column(type="BOOLEAN", **kw)
    if t == "date":
        return Column(type="DATE", **kw)
    if t in ("datetime", "datetime2", "smalldatetime"):
        return Column(type="TIMESTAMP", **kw)
    if t == "datetimeoffset":
        return Column(type="TIMESTAMP_TZ", **kw)
    if t == "time":
        return Column(type="TIME", **kw)
    if t == "uniqueidentifier":
        return Column(type="UUID", **kw)
    if t in ("binary", "varbinary"):
        return Column(type="BINARY", length=size, **kw)
    if t in _SS_UNSUPPORTED:
        return Column(type=UNSUPPORTED, supported=False, **kw)
    return Column(type=UNSUPPORTED, supported=False, **kw)


_SYS_NOT_NULL = re.compile(r'^\s*"?[\w$#]+"?\s+IS\s+NOT\s+NULL\s*$', re.IGNORECASE)


def is_system_not_null_check(text: str) -> bool:
    """Oracle stores NOT NULL as a check constraint ("COL" IS NOT NULL); it is not a real check."""
    return bool(_SYS_NOT_NULL.match(text or ""))
