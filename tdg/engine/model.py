"""Canonical table metadata. Adapters build these from the catalog; offline templates can declare them."""
from __future__ import annotations

from dataclasses import dataclass, field

from .errors import ConfigError

CANONICAL_TYPES = (
    "STRING", "INTEGER", "DECIMAL", "FLOAT", "DATE", "TIME",
    "TIMESTAMP", "TIMESTAMP_TZ", "BOOLEAN", "UUID", "BINARY",
)
IDENTITY_TYPES = ("none", "always", "by_default")
GENERATED_TYPES = (None, "virtual", "computed", "rowversion", "row_change_timestamp")


@dataclass
class Column:
    name: str
    type: str = "STRING"
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    nullable: bool = True
    default: str | None = None
    identity: str = "none"
    generated: str | None = None
    char_semantics: bool = True
    native_type: str = ""
    supported: bool = True  # False for LOB/XML/spatial types the engine cannot generate
    ascii_only: bool = False  # e.g. SQL Server VARCHAR with a non-UTF8 collation

    def __post_init__(self) -> None:
        self.type = self.type.upper()
        if self.type not in CANONICAL_TYPES:
            raise ConfigError(f"Column {self.name}: unknown canonical type {self.type!r}")
        if self.identity not in IDENTITY_TYPES:
            raise ConfigError(f"Column {self.name}: identity must be one of {IDENTITY_TYPES}")
        if self.generated not in GENERATED_TYPES:
            raise ConfigError(f"Column {self.name}: generated must be one of {GENERATED_TYPES}")

    @property
    def key(self) -> str:
        return self.name.upper()

    @property
    def insertable(self) -> bool:
        """False for columns the database always fills itself."""
        return self.identity != "always" and self.generated is None

    @property
    def needs_value(self) -> bool:
        """True when an insert must supply a value: NOT NULL, no default, not filled by the database."""
        return (not self.nullable and self.default is None
                and self.identity == "none" and self.generated is None)

    @classmethod
    def from_dict(cls, d: dict) -> "Column":
        return cls(
            name=d["name"],
            type=d.get("type", "STRING"),
            length=d.get("length"),
            precision=d.get("precision"),
            scale=d.get("scale"),
            nullable=d.get("nullable", True),
            default=d.get("default"),
            identity=d.get("identity", "none"),
            generated=d.get("generated"),
            char_semantics=d.get("char_semantics", True),
            native_type=d.get("native_type", ""),
            supported=d.get("supported", True),
            ascii_only=d.get("ascii_only", False),
        )

    def to_dict(self) -> dict:
        out = {"name": self.name, "type": self.type}
        for key in ("length", "precision", "scale", "default", "generated", "native_type"):
            value = getattr(self, key)
            if value not in (None, ""):
                out[key] = value
        if not self.nullable:
            out["nullable"] = False
        if self.identity != "none":
            out["identity"] = self.identity
        if not self.char_semantics:
            out["char_semantics"] = False
        if not self.supported:
            out["supported"] = False
        if self.ascii_only:
            out["ascii_only"] = True
        return out


@dataclass
class ForeignKey:
    columns: list[str]
    ref_table: str
    ref_columns: list[str]


@dataclass
class TableSpec:
    name: str
    columns: list[Column]
    primary_key: list[str] = field(default_factory=list)
    unique_keys: list[list[str]] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.name.upper()

    def find(self, name: str) -> Column | None:
        name = name.upper()
        for col in self.columns:
            if col.key == name:
                return col
        return None

    def column(self, name: str) -> Column:
        col = self.find(name)
        if col is None:
            raise ConfigError(f"Table {self.name} has no column {name}")
        return col

    def to_dict(self) -> dict:
        """Same shape as a template's offline 'schema' block."""
        out: dict = {"columns": [c.to_dict() for c in self.columns]}
        if self.primary_key:
            out["primary_key"] = self.primary_key
        if self.unique_keys:
            out["unique_keys"] = self.unique_keys
        if self.foreign_keys:
            out["foreign_keys"] = [{"columns": fk.columns, "ref_table": fk.ref_table, "ref_columns": fk.ref_columns}
                                   for fk in self.foreign_keys]
        return out

    @classmethod
    def from_dict(cls, name: str, d: dict | list) -> "TableSpec":
        """Accepts either a list of column dicts or {"columns": [...], "primary_key": [...], ...}."""
        if isinstance(d, list):
            d = {"columns": d}
        return cls(
            name=name,
            columns=[Column.from_dict(c) for c in d.get("columns", [])],
            primary_key=list(d.get("primary_key", [])),
            unique_keys=[list(k) for k in d.get("unique_keys", [])],
            foreign_keys=[ForeignKey(list(fk["columns"]), fk["ref_table"], list(fk["ref_columns"]))
                          for fk in d.get("foreign_keys", [])],
        )
