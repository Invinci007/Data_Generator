"""Database adapters: the only code that talks to a database."""
from __future__ import annotations

from .base import AdapterError, ConnectionProfile, DatabaseAdapter, LoadResult


def adapter_class(db_type: str) -> type[DatabaseAdapter]:
    db_type = (db_type or "").lower()
    if db_type == "oracle":
        from .oracle import OracleAdapter
        return OracleAdapter
    if db_type == "db2":
        from .db2 import Db2Adapter
        return Db2Adapter
    if db_type in ("sqlserver", "mssql"):
        from .sqlserver import SqlServerAdapter
        return SqlServerAdapter
    if db_type == "odbc":
        from .odbc import OdbcAdapter
        return OdbcAdapter
    if db_type == "flatfile":
        from .flatfile import FlatFileAdapter
        return FlatFileAdapter
    raise AdapterError(f"Unknown database type {db_type!r} (use oracle, db2, sqlserver, odbc or flatfile)")


def create_adapter(profile: ConnectionProfile) -> DatabaseAdapter:
    return adapter_class(profile.db_type)(profile)


__all__ = ["AdapterError", "ConnectionProfile", "DatabaseAdapter", "LoadResult", "adapter_class", "create_adapter"]
