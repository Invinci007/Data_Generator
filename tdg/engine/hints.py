"""Auto-suggest a policy from the column name (config/column_hints.csv) and type."""
from __future__ import annotations

from pathlib import Path

from .dictionaries import read_csv_rows
from .model import Column

TYPE_DEFAULTS = {
    "INTEGER": "integer", "DECIMAL": "decimal", "FLOAT": "decimal", "DATE": "date", "TIMESTAMP": "timestamp",
    "TIMESTAMP_TZ": "timestamp", "BOOLEAN": "boolean", "UUID": "uuid",
}


class ColumnHints:
    def __init__(self, path: Path) -> None:
        self.map: dict[str, str] = {}
        if Path(path).exists():
            rows, _ = read_csv_rows(Path(path), ("names", "policy"))
            for row in rows:
                for name in row["names"].split("|"):
                    if name.strip():
                        self.map.setdefault(name.strip().upper(), row["policy"])

    def suggest(self, column: Column) -> str | None:
        """Exact name match first, then the column type; None means the user must choose."""
        if column.key in self.map:
            return self.map[column.key]
        return TYPE_DEFAULTS.get(column.type)
