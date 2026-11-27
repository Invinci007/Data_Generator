"""CSV dictionary profiles (names, addresses, email domains), one folder per organisation/location."""
from __future__ import annotations

import csv
import itertools
from dataclasses import dataclass, field
from pathlib import Path

from .errors import DictionaryError

# kind -> (file name, mandatory columns, required for the profile)
FILES = {
    "first_names": ("first_names.csv", ("first_name",), True),
    "last_names": ("last_names.csv", ("last_name",), True),
    "addresses": ("addresses.csv", ("street", "city"), True),
    "email_domains": ("email_domains.csv", ("domain",), False),
}


_LOADED: dict[tuple, tuple] = {}  # file, modified time, size, encoding, delimiter -> (rows, report)


@dataclass
class LoadReport:
    file: str
    columns: list[str] = field(default_factory=list)
    loaded: int = 0
    duplicates: int = 0
    rejected: list[str] = field(default_factory=list)


def _encoding(name: str | None) -> str:
    name = (name or "utf-8").strip().lower()
    return "utf-8-sig" if name in ("utf-8", "utf8", "utf-8-sig") else name


def _delimiter(name: str | None) -> str:
    name = name or ","
    return "\t" if name.lower() in ("tab", "\\t") else name


def read_csv_rows(path: Path, mandatory: tuple[str, ...] = (), encoding: str = "utf-8",
                  delimiter: str = ",", limit: int | None = None) -> tuple[list[dict], LoadReport]:
    """Trim, drop blank rows, de-duplicate, reject rows missing mandatory fields (logged with line numbers).
    limit stops after that many rows, for a quick look at a large file."""
    report = LoadReport(file=str(path))
    try:
        handle = open(path, newline="", encoding=_encoding(encoding))
    except OSError as exc:
        raise DictionaryError(f"Cannot open {path}: {exc}") from exc
    with handle:
        reader = csv.reader(handle, delimiter=_delimiter(delimiter))
        header = next(reader, None)
        if not header:
            raise DictionaryError(f"{path} is empty")
        header = [h.strip().lower() for h in header]
        report.columns = header
        missing = [m for m in mandatory if m not in header]
        if missing:
            raise DictionaryError(f"{path}: missing mandatory column(s) {', '.join(missing)}")
        rows: list[dict] = []
        seen: set[tuple] = set()
        for raw in reader:
            values = [v.strip() for v in raw]
            if not any(values):
                continue
            values += [""] * (len(header) - len(values))
            row = dict(zip(header, values))
            empty = [m for m in mandatory if not row.get(m)]
            if empty:
                report.rejected.append(f"line {reader.line_num}: missing {', '.join(empty)}")
                continue
            if "weight" in row:
                try:
                    row["weight"] = float(row["weight"]) if row["weight"] else 1.0
                except ValueError:
                    report.rejected.append(f"line {reader.line_num}: weight {row['weight']!r} is not a number")
                    continue
                if row["weight"] < 0:
                    report.rejected.append(f"line {reader.line_num}: negative weight")
                    continue
            key = tuple(values[:len(header)])
            if key in seen:
                report.duplicates += 1
                continue
            seen.add(key)
            rows.append(row)
            if limit is not None and len(rows) >= limit:
                break
    report.loaded = len(rows)
    return rows, report


class WeightedTable:
    """Rows with optional 'weight'; missing weight = 1. Higher weight = picked more often."""

    def __init__(self, rows: list[dict], name: str = "") -> None:
        self.rows = rows
        self.name = name
        self._cum = list(itertools.accumulate(float(r.get("weight", 1.0) or 0.0) for r in rows))
        self._filtered: dict[tuple, WeightedTable] = {}

    def __len__(self) -> int:
        return len(self.rows)

    def choice(self, rng) -> dict:
        if not self.rows or self._cum[-1] <= 0:
            raise DictionaryError(f"Dictionary {self.name or ''} has no rows to choose from".replace("  ", " "))
        return rng.choices(self.rows, cum_weights=self._cum, k=1)[0]

    def where(self, column: str, value: str | None) -> "WeightedTable":
        """Rows whose column equals value (case-insensitive) or is blank. Falls back to all rows if none match."""
        if not value or not self.rows or column not in self.rows[0]:
            return self
        key = (column, value.upper())
        if key not in self._filtered:
            exact = [r for r in self.rows if r.get(column, "").upper() == key[1]]
            if exact:
                blank = [r for r in self.rows if not r.get(column)]
                table = WeightedTable(exact + blank, self.name)
            else:
                table = self
            self._filtered[key] = table
        return self._filtered[key]

    def max_length(self, column: str) -> int:
        return max((len(r.get(column, "")) for r in self.rows), default=0)


class DictionaryProfile:
    def __init__(self, profile_id: str, folder: Path, country_code: str = "", encoding: str = "utf-8",
                 delimiter: str = ",", description: str = "") -> None:
        self.profile_id = profile_id
        self.folder = Path(folder)
        self.country_code = country_code.upper()
        self.encoding = encoding
        self.delimiter = delimiter
        self.description = description
        self._tables: dict[str, WeightedTable] = {}
        self.reports: dict[str, LoadReport] = {}

    def table(self, kind: str) -> WeightedTable:
        if kind not in self._tables:
            file_name, mandatory, required = FILES[kind]
            path = self.folder / file_name
            if not path.exists():
                if required:
                    raise DictionaryError(f"Profile {self.profile_id}: {path} not found")
                self._tables[kind] = WeightedTable([], kind)
            else:
                rows, report = self._read_cached(path, mandatory)
                self.reports[kind] = report
                self._tables[kind] = WeightedTable(rows, f"{self.profile_id}/{file_name}")
        return self._tables[kind]

    def _read_cached(self, path: Path, mandatory: tuple[str, ...]) -> tuple[list[dict], LoadReport]:
        """Large dictionaries take a second or more to read, and every preview and run needs them. Rows are never
        changed after loading, so they are shared until the file changes."""
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size, self.encoding, self.delimiter)
        if key not in _LOADED:
            for old in [k for k in _LOADED if k[0] == key[0]]:
                del _LOADED[old]
            _LOADED[key] = read_csv_rows(path, mandatory, self.encoding, self.delimiter)
        return _LOADED[key]

    def quick_check(self, sample: int = 1000) -> list[str]:
        """The first rows of every file, without loading it all: for the check at startup."""
        problems = []
        for kind, (file_name, mandatory, required) in FILES.items():
            path = self.folder / file_name
            if not path.exists():
                if required:
                    problems.append(f"Profile {self.profile_id}: {path} not found")
                continue
            try:
                rows, report = read_csv_rows(path, mandatory, self.encoding, self.delimiter, limit=sample)
            except DictionaryError as exc:
                problems.append(str(exc))
                continue
            if required and not rows:
                problems.append(f"{self.profile_id}: {kind} has no usable rows")
            problems.extend(f"{report.file}: {r}" for r in report.rejected)
        return problems

    def reload(self) -> None:
        self._tables.clear()
        self.reports.clear()

    def validate(self) -> list[str]:
        """Load every file; return human-readable problems (empty list = OK)."""
        problems = []
        for kind, (_, _, required) in FILES.items():
            try:
                table = self.table(kind)
            except DictionaryError as exc:
                problems.append(str(exc))
                continue
            if required and not len(table):
                problems.append(f"{self.profile_id}: {kind} has no usable rows")
            report = self.reports.get(kind)
            if report:
                problems.extend(f"{report.file}: {r}" for r in report.rejected)
        return problems

    def first_names(self, country: str | None = None, gender: str | None = None) -> WeightedTable:
        return self.table("first_names").where("country_code", country).where("gender", gender)

    def last_names(self, country: str | None = None) -> WeightedTable:
        return self.table("last_names").where("country_code", country)

    def addresses(self, country: str | None = None) -> WeightedTable:
        return self.table("addresses").where("country_code", country)

    def email_domains(self) -> list[str]:
        return [r["domain"] for r in self.table("email_domains").rows]


class DictionaryRegistry:
    """Reads dictionaries/profiles.csv: profile_id, description, country_code, folder, encoding, delimiter."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._profiles: dict[str, DictionaryProfile] = {}
        self._meta: dict[str, dict] = {}
        index = self.root / "profiles.csv"
        if index.exists():
            rows, _ = read_csv_rows(index, ("profile_id",))
            self._meta = {r["profile_id"]: r for r in rows}

    def ids(self) -> list[str]:
        found = set(self._meta)
        if self.root.exists():
            found.update(p.name for p in self.root.iterdir() if p.is_dir())
        return sorted(f for f in found if not f.startswith("_"))  # _template is not a profile

    def get(self, profile_id: str) -> DictionaryProfile:
        if profile_id not in self._profiles:
            meta = self._meta.get(profile_id, {})
            folder = self.root / (meta.get("folder") or profile_id)
            if not folder.is_dir():
                raise DictionaryError(f"Dictionary profile {profile_id!r} not found ({folder})")
            self._profiles[profile_id] = DictionaryProfile(
                profile_id, folder, meta.get("country_code", ""), meta.get("encoding") or "utf-8",
                meta.get("delimiter") or ",", meta.get("description", ""))
        return self._profiles[profile_id]
