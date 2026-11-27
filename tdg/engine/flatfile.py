"""Reading and writing delimited flat files: format options, row reader, column type detection."""
from __future__ import annotations

import csv
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

from .errors import ConfigError
from .model import Column

csv.field_size_limit(10_000_000)

DELIMITER_NAMES = {"comma": ",", "tab": "\t", "\\t": "\t", "pipe": "|", "semicolon": ";", "space": " "}
QUOTE_STYLES = ("minimal", "all", "none")
LINE_ENDINGS = {"crlf": "\r\n", "lf": "\n"}
ENCODINGS = ("utf-8", "utf-16", "cp1252", "latin-1", "ascii")
FILE_EXTENSIONS = (".csv", ".txt", ".dat", ".tsv", ".psv", ".del", ".asc")

_INTEGER = re.compile(r"[+-]?(0|[1-9]\d*)")
_DECIMAL = re.compile(r"[+-]?(0|[1-9]\d*)\.(\d+)")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?")
_NICE_LENGTHS = (10, 20, 30, 50, 100, 255, 500, 1000, 2000, 4000)


@dataclass
class FlatFileFormat:
    delimiter: str = ","  # one character, or a name: comma, tab, pipe, semicolon, space
    qualifier: str = '"'  # text qualifier; empty = none
    header: bool = True  # the first row holds the column names
    encoding: str = "utf-8"
    null_text: str = ""  # this text means NULL (reading) and is written for NULL
    skip_rows: int = 0  # lines to ignore before the header / first row
    trim: bool = False  # remove spaces around values when reading
    line_ending: str = "crlf"  # writing: crlf or lf
    quote_style: str = "minimal"  # writing: minimal, all or none
    extension: str = "csv"  # writing: file name extension

    @classmethod
    def from_options(cls, options: dict | None) -> "FlatFileFormat":
        options = options or {}
        values = {k: options[k] for k in cls.__dataclass_fields__ if k in options}
        fmt = cls(**values)
        fmt.validate()
        return fmt

    def to_options(self) -> dict:
        return asdict(self)

    def validate(self) -> None:
        if len(self.real_delimiter) != 1:
            raise ConfigError(f"The delimiter must be one character or a name (comma, tab, pipe, semicolon, space), "
                              f"not {self.delimiter!r}")
        if len(self.qualifier) > 1:
            raise ConfigError(f"The text qualifier must be one character or empty, not {self.qualifier!r}")
        if self.qualifier and self.qualifier == self.real_delimiter:
            raise ConfigError("The delimiter and the text qualifier must be different")
        if self.quote_style not in QUOTE_STYLES:
            raise ConfigError(f"Quote style must be one of {QUOTE_STYLES}")
        if self.line_ending not in LINE_ENDINGS:
            raise ConfigError(f"Line ending must be one of {tuple(LINE_ENDINGS)}")
        try:
            if int(self.skip_rows) < 0:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ConfigError("Lines to skip must be a whole number, 0 or more") from exc
        try:
            "x".encode(self.encoding)
        except LookupError as exc:
            raise ConfigError(f"Unknown encoding {self.encoding!r}") from exc

    @property
    def real_delimiter(self) -> str:
        return DELIMITER_NAMES.get(self.delimiter.lower(), self.delimiter) if self.delimiter else ","

    def _dialect(self) -> dict:
        args = {"delimiter": self.real_delimiter}
        if self.qualifier:
            args.update(quotechar=self.qualifier, doublequote=True)
        else:
            args.update(quoting=csv.QUOTE_NONE, quotechar=None)
        return args

    def reader_args(self) -> dict:
        return self._dialect()

    def writer_args(self) -> dict:
        args = self._dialect()
        args["lineterminator"] = LINE_ENDINGS[self.line_ending]
        if not self.qualifier or self.quote_style == "none":
            args.update(quoting=csv.QUOTE_NONE, escapechar="\\")
        elif self.quote_style == "all":
            args["quoting"] = csv.QUOTE_ALL
        else:
            args["quoting"] = csv.QUOTE_MINIMAL
        return args

    def read_encoding(self) -> str:
        return "utf-8-sig" if self.encoding.lower().replace("_", "-") in ("utf-8", "utf8") else self.encoding


def _unique_names(names: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for i, raw in enumerate(names, start=1):
        base = (raw or "").strip() or f"COL{i}"
        name, n = base, 2
        while name.upper() in seen:
            name, n = f"{base}_{n}", n + 1
        seen.add(name.upper())
        out.append(name)
    return out


def _raw_rows(path: Path, fmt: FlatFileFormat) -> Iterator[list[str]]:
    try:
        with open(path, newline="", encoding=fmt.read_encoding(), errors="replace") as f:
            for _ in range(int(fmt.skip_rows)):
                if f.readline() == "":
                    return
            for row in csv.reader(f, **fmt.reader_args()):
                if row:  # blank lines are not rows
                    yield row
    except OSError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    except csv.Error as exc:
        raise ConfigError(f"Cannot read {path}: {exc}. Check the delimiter and text qualifier.") from exc


def file_columns(path: Path, fmt: FlatFileFormat) -> list[str]:
    """Column names from the header, or COL1, COL2, ... when the file has none. [] for an empty file."""
    first = next(_raw_rows(path, fmt), None)
    if first is None:
        return []
    return _unique_names(first) if fmt.header else [f"COL{i}" for i in range(1, len(first) + 1)]


def read_rows(path: Path, fmt: FlatFileFormat, columns: int | None = None) -> Iterator[list[str | None]]:
    """Data rows as lists of text, NULL as None. Short rows are padded and long rows cut to the column count."""
    rows = _raw_rows(path, fmt)
    width = columns
    if fmt.header:
        first = next(rows, None)
        if first is None:
            return
        width = width or len(first)
    for row in rows:
        width = width or len(row)
        values: list[str | None] = []
        for cell in row[:width]:
            if fmt.trim:
                cell = cell.strip()
            values.append(None if cell == fmt.null_text else cell)
        values.extend([None] * (width - len(values)))
        yield values


def preview_lines(path: Path, fmt: FlatFileFormat, rows: int = 5) -> str:
    """What the format makes of the first rows, for the format dialog."""
    columns = file_columns(path, fmt)
    lines = [" | ".join(columns)]
    for i, row in enumerate(read_rows(path, fmt, len(columns)), start=1):
        lines.append(" | ".join("<NULL>" if v is None else v for v in row))
        if i >= rows:
            break
    return "\n".join(lines)


def _is_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False


def _is_timestamp(text: str) -> bool:
    try:
        datetime.fromisoformat(text.replace("T", " "))
        return True
    except ValueError:
        return False


def nice_length(length: int) -> int:
    for size in _NICE_LENGTHS:
        if length <= size:
            return size
    return length


def infer_columns(path: Path, fmt: FlatFileFormat, sample: int | None = 2000) -> list[Column]:
    """Column types from the values. Numbers with leading zeros (postal codes, phone numbers) stay text."""
    names = file_columns(path, fmt)
    if not names:
        raise ConfigError(f"{path} is empty, so its columns are not known")
    kinds = [None] * len(names)  # None until a value is seen; INTEGER < DECIMAL; DATE < TIMESTAMP; else STRING
    longest = [0] * len(names)
    int_digits = [0] * len(names)
    scales = [0] * len(names)
    has_null = [False] * len(names)
    for i, row in enumerate(read_rows(path, fmt, len(names)), start=1):
        for c, value in enumerate(row):
            if value is None:
                has_null[c] = True
                continue
            longest[c] = max(longest[c], len(value))
            kind = kinds[c]
            if kind == "STRING":
                continue
            text = value.strip()
            if _INTEGER.fullmatch(text) and len(text) <= 18:
                found = "INTEGER"
                int_digits[c] = max(int_digits[c], len(text.lstrip("+-")))
            elif _DECIMAL.fullmatch(text):
                found = "DECIMAL"
                whole, _, fraction = text.lstrip("+-").partition(".")
                int_digits[c] = max(int_digits[c], len(whole))
                scales[c] = max(scales[c], len(fraction))
            elif _DATE.fullmatch(text) and _is_date(text):
                found = "DATE"
            elif _TIMESTAMP.fullmatch(text) and _is_timestamp(text):
                found = "TIMESTAMP"
            else:
                found = "STRING"
            if kind is None or kind == found:
                kinds[c] = found
            elif {kind, found} == {"INTEGER", "DECIMAL"}:
                kinds[c] = "DECIMAL"
            elif {kind, found} == {"DATE", "TIMESTAMP"}:
                kinds[c] = "TIMESTAMP"
            else:
                kinds[c] = "STRING"
        if sample and i >= sample:
            break
    columns = []
    for c, name in enumerate(names):
        kind = kinds[c] or "STRING"
        column = Column(name=name, type=kind, nullable=has_null[c] or kinds[c] is None)
        if kind == "STRING":
            column.length = nice_length(max(longest[c], 1))
        elif kind == "INTEGER":
            column.precision = int_digits[c]
        elif kind == "DECIMAL":
            column.precision, column.scale = int_digits[c] + scales[c], scales[c]
        columns.append(column)
    return columns
