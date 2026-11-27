"""Dictionary manager logic (spec 6.4): file summaries, preview, new profiles, CSV import with column mapping."""
from __future__ import annotations

import csv
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .dictionaries import FILES, DictionaryError, DictionaryProfile, _delimiter, _encoding

TEMPLATE_DIR = "_template"
TARGET_COLUMNS = {
    "first_names": ["first_name", "gender", "country_code", "weight"],
    "last_names": ["last_name", "country_code", "weight"],
    "addresses": ["house_no_min", "house_no_max", "street", "locality", "city", "state", "postal_code",
                  "country_code", "weight"],
    "email_domains": ["domain"],
}
SYNONYMS = {
    "first_name": ("firstname", "first name", "given_name", "given name", "forename", "name"),
    "last_name": ("lastname", "last name", "surname", "family_name", "family name"),
    "gender": ("sex",),
    "country_code": ("country", "iso_country", "country code"),
    "weight": ("frequency", "count", "freq"),
    "street": ("street_name", "address", "address1", "road"),
    "locality": ("area", "neighbourhood", "neighborhood", "suburb"),
    "city": ("town", "city_name"),
    "state": ("province", "region", "state_name"),
    "postal_code": ("zip", "zipcode", "zip_code", "pin", "pincode", "pin_code", "postcode", "post_code"),
    "domain": ("email_domain", "domain_name"),
}
_ID = re.compile(r"[A-Za-z0-9_]+")


@dataclass
class FileSummary:
    kind: str
    file: str
    exists: bool
    rows: int = 0
    rejected: int = 0
    duplicates: int = 0
    columns: list[str] = field(default_factory=list)
    error: str = ""


def file_summary(profile: DictionaryProfile) -> list[FileSummary]:
    profile.reload()
    out = []
    for kind, (name, _, _) in FILES.items():
        path = profile.folder / name
        s = FileSummary(kind, str(path), path.exists())
        if s.exists:
            try:
                table = profile.table(kind)
                report = profile.reports.get(kind)
                s.rows = len(table)
                if report:
                    s.rejected, s.duplicates, s.columns = len(report.rejected), report.duplicates, report.columns
            except DictionaryError as exc:
                s.error = str(exc)
        out.append(s)
    return out


def preview_rows(profile: DictionaryProfile, kind: str, limit: int = 100) -> tuple[list[str], list[list[str]]]:
    table = profile.table(kind)
    report = profile.reports.get(kind)
    columns = report.columns if report else (list(table.rows[0]) if table.rows else [])
    return columns, [[str(r.get(c, "")) for c in columns] for r in table.rows[:limit]]


def _write_csv(path: Path, header: list[str], rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            writer.writerow([row.get(c, "") for c in header])


def create_profile(root: Path, profile_id: str, country_code: str = "", description: str = "",
                   copy_from: str | None = None) -> Path:
    """New profile folder copied from another profile or from dictionaries/_template, registered in profiles.csv."""
    root = Path(root)
    if not _ID.fullmatch(profile_id or "") or profile_id.startswith("_"):
        raise DictionaryError("Profile id: letters, digits and _ only, not starting with _")
    folder = root / profile_id
    if folder.exists():
        raise DictionaryError(f"{folder} already exists")
    source = root / (copy_from or TEMPLATE_DIR)
    if source.is_dir():
        shutil.copytree(source, folder)
    else:
        folder.mkdir(parents=True)
        for kind, (name, _, _) in FILES.items():
            _write_csv(folder / name, TARGET_COLUMNS[kind], [])
    index = root / "profiles.csv"
    header = ["profile_id", "description", "country_code", "folder", "encoding", "delimiter"]
    rows = []
    if index.exists():
        with open(index, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
            header = [h.strip().lower() for h in (rows[0].keys() if rows else header)]
    rows.append({"profile_id": profile_id, "description": description, "country_code": country_code.upper(),
                 "folder": profile_id, "encoding": "utf-8", "delimiter": ","})
    _write_csv(index, header, rows)
    return folder


def read_header(path: Path, encoding: str = "utf-8", delimiter: str = ",") -> list[str]:
    with open(path, newline="", encoding=_encoding(encoding)) as f:
        header = next(csv.reader(f, delimiter=_delimiter(delimiter)), None)
    if not header:
        raise DictionaryError(f"{path} is empty")
    return [h.strip() for h in header]


def guess_mapping(kind: str, source_columns: list[str]) -> dict[str, str | None]:
    """target column -> source column (or None), matching names and common synonyms case-insensitively."""
    by_lower = {c.strip().lower(): c for c in source_columns}
    mapping: dict[str, str | None] = {}
    for target in TARGET_COLUMNS[kind]:
        found = by_lower.get(target)
        if found is None:
            found = next((by_lower[s] for s in SYNONYMS.get(target, ()) if s in by_lower), None)
        mapping[target] = found
    return mapping


@dataclass
class ImportResult:
    imported: int = 0
    skipped: int = 0
    messages: list[str] = field(default_factory=list)


def import_csv(profile: DictionaryProfile, kind: str, source: Path, mapping: dict[str, str | None],
               mode: str = "append", encoding: str = "utf-8", delimiter: str = ",") -> ImportResult:
    """Copy rows from a CSV with different headers into the profile's file for `kind`."""
    if mode not in ("append", "replace"):
        raise DictionaryError("mode must be append or replace")
    name, mandatory, _ = FILES[kind]
    missing = [m for m in mandatory if not mapping.get(m)]
    if missing:
        raise DictionaryError(f"Map a source column to: {', '.join(missing)}")
    result = ImportResult()
    new_rows = []
    with open(source, newline="", encoding=_encoding(encoding)) as f:
        reader = csv.DictReader(f, delimiter=_delimiter(delimiter))
        for line_no, raw in enumerate(reader, start=2):
            row = {t: (raw.get(s) or "").strip() for t, s in mapping.items() if s}
            if any(not row.get(m) for m in mandatory):
                result.skipped += 1
                result.messages.append(f"line {line_no}: missing {', '.join(m for m in mandatory if not row.get(m))}")
                continue
            new_rows.append(row)
    target = profile.folder / name
    header = list(TARGET_COLUMNS[kind]) + [t for t in mapping if t not in TARGET_COLUMNS[kind] and mapping[t]]
    existing: list[dict] = []
    if mode == "append" and target.exists():
        with open(target, newline="", encoding=_encoding(profile.encoding)) as f:
            reader = csv.DictReader(f, delimiter=_delimiter(profile.delimiter))
            old_header = [h.strip().lower() for h in (reader.fieldnames or [])]
            existing = [{k.strip().lower(): v for k, v in r.items() if k} for r in reader]
        header += [h for h in old_header if h not in header]
    _write_csv(target, header, existing + new_rows)
    profile.reload()
    result.imported = len(new_rows)
    return result
