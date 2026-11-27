"""Flat file format dialog (delimiter, text qualifier, header, ...) and File > Convert file to DDL / DML."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Callable

from ..engine.errors import TdgError
from ..engine.flatfile import ENCODINGS, LINE_ENDINGS, QUOTE_STYLES, FlatFileFormat, preview_lines
from ..engine.sql_script import DIALECTS, convert_file
from ..explain import describe, log_error
from .widgets import ERROR_FG, OK_FG, LabeledEntries, show_error
from .widgets import fit_window, scrolling_body

DELIMITERS = {",": "comma", "\t": "tab", "|": "pipe", ";": "semicolon", " ": "space"}
NO_QUALIFIER = "(none)"
FILE_TYPES = [("Flat files", "*.csv *.txt *.dat *.tsv *.psv *.del *.asc"), ("All files", "*.*")]


class FormatDialog(tk.Toplevel):
    """Edits a FlatFileFormat. on_ok receives the new format; a sample file shows what the settings do."""

    def __init__(self, parent, fmt: FlatFileFormat | None, on_ok: Callable[[FlatFileFormat], None],
                 sample: str = "") -> None:
        super().__init__(parent)
        self.title("Flat file format")
        fit_window(self, 760, 620)
        self.transient(parent.winfo_toplevel())
        self.on_ok = on_ok
        fmt = fmt or FlatFileFormat()
        delimiter = fmt.real_delimiter
        self.v = {
            "delimiter": tk.StringVar(value=DELIMITERS.get(delimiter, delimiter)),
            "qualifier": tk.StringVar(value=fmt.qualifier or NO_QUALIFIER),
            "encoding": tk.StringVar(value=fmt.encoding),
            "null_text": tk.StringVar(value=fmt.null_text),
            "skip_rows": tk.StringVar(value=str(fmt.skip_rows)),
            "line_ending": tk.StringVar(value=fmt.line_ending),
            "quote_style": tk.StringVar(value=fmt.quote_style),
            "extension": tk.StringVar(value=fmt.extension),
            "sample": tk.StringVar(value=sample),
        }
        self.header = tk.BooleanVar(value=fmt.header)
        self.trim = tk.BooleanVar(value=fmt.trim)

        body = scrolling_body(self, padding=10)
        form = LabeledEntries(body)
        form.pack(anchor="w")
        form.add("Delimiter (or type one character)", self.v["delimiter"], choices=list(DELIMITERS.values()),
                 readonly=False, width=16)
        form.add("Text qualifier", self.v["qualifier"], choices=['"', "'", NO_QUALIFIER], readonly=False, width=16)
        form.add_check("First row holds the column names", self.header)
        form.add("Encoding", self.v["encoding"], choices=list(ENCODINGS), readonly=False, width=16)
        form.add("Text that means NULL (empty = empty value)", self.v["null_text"], width=16)
        form.add("Lines to skip at the top", self.v["skip_rows"], width=8)
        form.add_check("Remove spaces around values when reading", self.trim)
        ttk.Label(form, text="When writing:", font=("Segoe UI", 9, "bold")).grid(row=form.row, column=0, sticky="w",
                                                                                pady=(8, 0))
        form.row += 1
        form.add("Line ending", self.v["line_ending"], choices=list(LINE_ENDINGS), width=16)
        form.add("Quote values", self.v["quote_style"], choices=list(QUOTE_STYLES), width=16)
        form.add("File extension", self.v["extension"], width=8)

        sample_bar = ttk.Frame(body)
        sample_bar.pack(fill="x", pady=(10, 2))
        ttk.Label(sample_bar, text="Try on a file").pack(side="left")
        ttk.Entry(sample_bar, textvariable=self.v["sample"], width=56).pack(side="left", padx=4)
        ttk.Button(sample_bar, text="Browse...", command=self._browse).pack(side="left")
        ttk.Button(sample_bar, text="Preview", command=self.preview).pack(side="left", padx=4)
        self.text = tk.Text(body, font=("Consolas", 9), wrap="none", height=8)
        self.text.pack(fill="both", expand=True)
        self.message = ttk.Label(body, text="", foreground=ERROR_FG, wraplength=720, justify="left")
        self.message.pack(anchor="w")
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="OK", command=self.ok, style="Accent.TButton").pack(side="right", padx=6)
        if sample:
            self.preview()

    def _format(self) -> FlatFileFormat:
        qualifier = self.v["qualifier"].get()
        delimiter = self.v["delimiter"].get()
        skip = self.v["skip_rows"].get().strip() or "0"
        if not skip.isdigit():
            raise TdgError("Lines to skip must be a whole number")
        return FlatFileFormat.from_options({
            "delimiter": delimiter if delimiter else ",", "qualifier": "" if qualifier == NO_QUALIFIER else qualifier,
            "header": self.header.get(), "encoding": self.v["encoding"].get().strip() or "utf-8",
            "null_text": self.v["null_text"].get(), "skip_rows": int(skip), "trim": self.trim.get(),
            "line_ending": self.v["line_ending"].get(), "quote_style": self.v["quote_style"].get(),
            "extension": self.v["extension"].get().strip().lstrip(".") or "csv"})

    def _browse(self) -> None:
        path = filedialog.askopenfilename(parent=self, filetypes=FILE_TYPES)
        if path:
            self.v["sample"].set(path)
            self.preview()

    def preview(self) -> None:
        self.text.delete("1.0", "end")
        self.message.configure(text="")
        sample = self.v["sample"].get().strip()
        if not sample:
            return
        try:
            self.text.insert("1.0", preview_lines(Path(sample), self._format()))
        except TdgError as exc:
            self.message.configure(text=describe(exc))
            log_error("File format preview", exc)

    def ok(self) -> None:
        try:
            fmt = self._format()
        except TdgError as exc:
            self.message.configure(text=describe(exc))
            log_error("File format", exc)
            return
        self.on_ok(fmt)
        self.destroy()


class ConvertWindow(tk.Toplevel):
    """File > Convert file to DDL / DML: CREATE TABLE from the file's columns, one INSERT per row."""

    def __init__(self, parent, app) -> None:
        super().__init__(parent)
        self.title("Convert a flat file to DDL and DML")
        fit_window(self, 820, 420)
        self.app = app
        self.fmt = FlatFileFormat()
        self.v = {"path": tk.StringVar(), "table": tk.StringVar(), "schema": tk.StringVar(),
                  "dialect": tk.StringVar(value=DIALECTS[0]), "key": tk.StringVar(), "commit": tk.StringVar(value="1000"),
                  "out": tk.StringVar(value=str(app.state.output_dir or app.state.base_dir / "output"))}
        self.ddl, self.dml = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        body = scrolling_body(self, padding=10)
        form = LabeledEntries(body)
        form.pack(anchor="w")
        form.add("File", self.v["path"], width=70)
        buttons = ttk.Frame(form)
        buttons.grid(row=form.row, column=1, sticky="w")
        form.row += 1
        ttk.Button(buttons, text="Browse...", command=self._browse).pack(side="left")
        ttk.Button(buttons, text="File format...", command=self._edit_format).pack(side="left", padx=6)
        form.add("Table name (empty = file name)", self.v["table"])
        form.add("Schema (optional)", self.v["schema"])
        form.add("SQL for", self.v["dialect"], choices=list(DIALECTS), width=16)
        form.add("Primary key columns, comma separated (optional)", self.v["key"])
        form.add_check("CREATE TABLE (DDL)", self.ddl)
        form.add_check("INSERT statements (DML)", self.dml)
        form.add("Commit every N rows", self.v["commit"], width=10)
        form.add("Output folder", self.v["out"], width=70)
        ttk.Button(body, text="Convert", command=self.convert, style="Accent.TButton").pack(anchor="w", pady=10)
        self.result = ttk.Label(body, text="Column types and sizes are worked out by reading the whole file.",
                                wraplength=780, justify="left")
        self.result.pack(anchor="w")

    def _browse(self) -> None:
        path = filedialog.askopenfilename(parent=self, filetypes=FILE_TYPES)
        if path:
            self.v["path"].set(path)

    def _edit_format(self) -> None:
        FormatDialog(self, self.fmt, lambda fmt: setattr(self, "fmt", fmt), sample=self.v["path"].get().strip())

    def convert(self) -> None:
        path, commit = self.v["path"].get().strip(), self.v["commit"].get().strip()
        if not path:
            self.result.configure(text="Choose a file.", foreground=ERROR_FG)
            return
        if not commit.isdigit() or int(commit) < 1:
            self.result.configure(text="Commit every N rows must be a whole number, 1 or more.", foreground=ERROR_FG)
            return
        fmt, dialect, schema, out = self.fmt, self.v["dialect"].get(), self.v["schema"].get().strip(), self.v["out"].get()
        table = self.v["table"].get().strip()
        key = [k.strip() for k in self.v["key"].get().split(",") if k.strip()]
        ddl, dml = self.ddl.get(), self.dml.get()

        def work():
            return convert_file(Path(path), fmt, Path(out), dialect, table, schema, key, ddl, dml, int(commit))

        def done(result):
            if self.winfo_exists():
                self.result.configure(text=f"{result.rows:,} rows, {len(result.columns)} columns.\n"
                                           + "\n".join(str(p) for p in result.paths), foreground=OK_FG)

        def failed(exc, tb):
            if self.winfo_exists():
                show_error(self, "Convert", exc, tb)

        if not self.app.worker.run("Converting file", work, done, failed):
            self.result.configure(text="Another task is running; try again in a moment.", foreground=ERROR_FG)
