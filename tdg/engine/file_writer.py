"""'File only' load mode: one delimited file per table for DBAs or native loaders."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from .flatfile import FlatFileFormat


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return str(value)


def row_cells(row: dict, columns: list[str], null_text: str) -> list[str]:
    return [null_text if row[c] is None else _cell(row[c]) for c in columns]


class CsvWriter:
    """split_rows or split_bytes start a new file, with its own header, when the current one is full."""

    def __init__(self, out_dir: Path, fmt: FlatFileFormat | None = None, split_rows: int = 0,
                 split_bytes: int = 0) -> None:
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.fmt = fmt or FlatFileFormat()
        self.split_rows, self.split_bytes = split_rows, split_bytes
        self._files: dict[str, tuple] = {}
        self.counts: dict[str, int] = {}
        self.paths: dict[str, list[Path]] = {}  # table -> every file written, in order
        self._in_file: dict[str, list[int]] = {}  # table -> [rows, bytes] in the current file
        self._measure: tuple | None = None
        self._bom = 0

    def path_for(self, table: str, part: int = 0) -> Path:
        """part 0 is the only file of a table; parts 1, 2, ... are its pieces when the output is split."""
        suffix = f"_part{part:04d}" if part else ""
        return self.out_dir / f"{table.replace('.', '_').lower()}{suffix}.{self.fmt.extension.lstrip('.') or 'csv'}"

    @property
    def splitting(self) -> bool:
        return bool(self.split_rows or self.split_bytes)

    def text_bytes(self, values: list[str]) -> int:
        """Bytes this line takes in the file: same quoting, line ending and encoding as write()."""
        if self._measure is None:
            buffer = io.StringIO(newline="")
            self._measure = (buffer, csv.writer(buffer, **self.fmt.writer_args()))
            self._bom = len("".encode(self.fmt.encoding))  # utf-16 adds one per encode, but a file has only one
        buffer, writer = self._measure
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(values)
        return len(buffer.getvalue().encode(self.fmt.encoding)) - self._bom

    def header_bytes(self, columns: list[str]) -> int:
        """What a file holds before its first row: the byte order mark, if any, and the header."""
        return len("".encode(self.fmt.encoding)) + (self.text_bytes(columns) if self.fmt.header else 0)

    def row_bytes(self, columns: list[str], row: dict) -> int:
        return self.text_bytes(row_cells(row, columns, self.fmt.null_text))

    def _next_file(self, table: str, columns: list[str]) -> None:
        if table in self._files:
            self._files[table][0].close()
        paths = self.paths.setdefault(table, [])
        path = self.path_for(table, len(paths) + 1 if self.splitting else 0)
        handle = open(path, "w", newline="", encoding=self.fmt.encoding)
        writer = csv.writer(handle, **self.fmt.writer_args())
        if self.fmt.header:
            writer.writerow(columns)
        paths.append(path)
        self._files[table] = (handle, writer)
        self._in_file[table] = [0, self.header_bytes(columns) if self.split_bytes else 0]
        self.counts.setdefault(table, 0)

    def write(self, table: str, columns: list[str], rows: list[dict]) -> None:
        null = self.fmt.null_text
        if table not in self._files:
            self._next_file(table, columns)
        if self.splitting:
            self._write_split(table, columns, rows)
        else:
            writer = self._files[table][1]
            for row in rows:
                writer.writerow(row_cells(row, columns, null))
        self.counts[table] += len(rows)

    def _write_split(self, table: str, columns: list[str], rows: list[dict]) -> None:
        null = self.fmt.null_text
        for row in rows:
            cells = row_cells(row, columns, null)
            size = self.text_bytes(cells) if self.split_bytes else 0
            count, used = self._in_file[table]
            if (self.split_rows and count >= self.split_rows) or (
                    self.split_bytes and count and used + size > self.split_bytes):
                self._next_file(table, columns)
            self._files[table][1].writerow(cells)
            self._in_file[table][0] += 1
            self._in_file[table][1] += size

    def close(self) -> None:
        for handle, _ in self._files.values():
            handle.close()
        self._files.clear()

    def __enter__(self) -> "CsvWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
