"""Tools > Configuration: edit the starting values of new jobs (config/defaults.json)."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from ..engine.errors import ConfigError
from ..engine.flatfile import ENCODINGS
from .defaults import DEFAULTS, load_defaults, read_problem, reset_defaults, save_defaults
from .flatfile_ui import DELIMITERS, NO_QUALIFIER
from .row_limit_ui import RowLimitWindow, describe_limit
from .screens.settings import LOAD_METHOD_LABELS, ON_ERROR_LABELS, SPLIT_LABELS
from .widgets import ERROR_FG, LabeledEntries, fit_window, scrolling_body, show_error

TEXT_FIELDS = ("rows_per_table", "batch_size", "commit_interval", "max_errors", "parallel_connections",
               "generate_processes", "split_value", "output_dir", "country", "dictionary_profile", "seed", "years_back",
               "encoding", "preview_rows", "max_jobs")
SEED_LABELS = {"fixed": "The same seed for every new job", "random": "A new random seed for each new job"}


def _label(labels: dict, key: str) -> str:
    return labels.get(key, key)


def _key(labels: dict, text: str, default: str) -> str:
    return next((k for k, v in labels.items() if v == text), default)


class ConfigurationWindow(tk.Toplevel):
    def __init__(self, parent, app) -> None:
        super().__init__(parent)
        self.app = app
        self.base_dir = app.state.base_dir
        self.title("Configuration")
        fit_window(self, 820, 820)
        self.transient(parent.winfo_toplevel())
        self.v = {k: tk.StringVar() for k in TEXT_FIELDS}
        self.choices = {k: tk.StringVar() for k in ("on_error", "load_method", "split_by", "seed_mode", "delimiter",
                                                       "qualifier")}
        self.header = tk.BooleanVar()

        body = scrolling_body(self, padding=12)
        ttk.Label(body, wraplength=760, justify="left", text=(
            "The starting values of new jobs, new tables and the Load existing file window. Saved jobs keep their own "
            "values, so they give the same data as before.")).pack(anchor="w")
        self.problem = ttk.Label(body, foreground=ERROR_FG, wraplength=760, justify="left",
                                 text=read_problem(self.base_dir))
        self.problem.pack(anchor="w")

        jobs = self._group(body, "New jobs")
        jobs.add("Rows per table (new tables)", self.v["rows_per_table"], width=14)
        jobs.add("Batch size (rows per insert)", self.v["batch_size"], width=14)
        jobs.add("Commit every N batches", self.v["commit_interval"], width=14)
        jobs.add("On error", self.choices["on_error"], choices=list(ON_ERROR_LABELS.values()), width=46)
        jobs.add("Limit of rejected rows per table", self.v["max_errors"], width=14)
        jobs.add("Load method", self.choices["load_method"], choices=list(LOAD_METHOD_LABELS.values()), width=46)
        jobs.add("Connections (parallel load methods)", self.v["parallel_connections"], width=14)
        jobs.add("Processes (File only mode)", self.v["generate_processes"], width=14)
        jobs.add("Output files", self.choices["split_by"], choices=list(SPLIT_LABELS.values()), width=30)
        jobs.add("Size or rows in each file", self.v["split_value"], width=14)
        jobs.add("Output folder (empty = output)", self.v["output_dir"], width=46)
        ttk.Button(jobs, text="Browse...", command=self._browse).grid(row=jobs.row - 1, column=2, padx=4)

        data = self._group(body, "Data")
        data.add("Country", self.v["country"], width=14)
        data.add("Dictionary profile (empty = the country's own)", self.v["dictionary_profile"], width=30)
        data.add("Seed", self.choices["seed_mode"], choices=list(SEED_LABELS.values()), width=46)
        data.add("Seed number (same seed for every job)", self.v["seed"], width=14)
        data.add("Years of dates before the reference date", self.v["years_back"], width=14)

        files = self._group(body, "File format of new jobs")
        files.add("Delimiter", self.choices["delimiter"], choices=list(DELIMITERS.values()), readonly=False, width=16)
        files.add("Text qualifier", self.choices["qualifier"], choices=['"', "'", NO_QUALIFIER], readonly=False,
                  width=16)
        files.add("Encoding", self.v["encoding"], choices=list(ENCODINGS), readonly=False, width=16)
        files.add_check("First row holds the column names", self.header)

        other = self._group(body, "Screens and running jobs")
        other.add("Preview rows per table", self.v["preview_rows"], width=14)
        other.add("Most jobs at once (more wait their turn)", self.v["max_jobs"], width=14)
        ttk.Label(other, text="Row limit per run").grid(row=other.row, column=0, sticky="w", pady=2)
        self.limit_note = ttk.Label(other, text=describe_limit(self.base_dir))
        self.limit_note.grid(row=other.row, column=1, sticky="w")
        ttk.Button(other, text="Change...", command=self._row_limit).grid(row=other.row, column=2, padx=4)
        other.row += 1

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(12, 0))
        ttk.Button(bar, text="Reset to built-in values", command=self.reset).pack(side="left")
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="Save", command=self.save, style="Accent.TButton").pack(side="right", padx=6)
        self._show(load_defaults(self.base_dir))

    def _group(self, body, title: str) -> LabeledEntries:
        frame = ttk.LabelFrame(body, text=title, padding=8)
        frame.pack(fill="x", pady=(10, 0))
        form = LabeledEntries(frame)
        form.pack(fill="x")
        return form

    def _show(self, values: dict) -> None:
        for key in TEXT_FIELDS:
            self.v[key].set(str(values[key]))
        self.choices["on_error"].set(_label(ON_ERROR_LABELS, values["on_error"]))
        self.choices["load_method"].set(_label(LOAD_METHOD_LABELS, values["load_method"]))
        self.choices["split_by"].set(_label(SPLIT_LABELS, values["split_by"]))
        self.choices["seed_mode"].set(_label(SEED_LABELS, values["seed_mode"]))
        self.choices["delimiter"].set(DELIMITERS.get(values["delimiter"], values["delimiter"]))
        self.choices["qualifier"].set(values["qualifier"] or NO_QUALIFIER)
        self.header.set(bool(values["header"]))

    def _values(self) -> dict:
        values = {key: self.v[key].get() for key in TEXT_FIELDS}
        values["on_error"] = _key(ON_ERROR_LABELS, self.choices["on_error"].get(), "limit")
        values["load_method"] = _key(LOAD_METHOD_LABELS, self.choices["load_method"].get(), "insert")
        values["split_by"] = _key(SPLIT_LABELS, self.choices["split_by"].get(), "single")
        values["seed_mode"] = _key(SEED_LABELS, self.choices["seed_mode"].get(), "fixed")
        values["delimiter"] = _key(DELIMITERS, self.choices["delimiter"].get(), self.choices["delimiter"].get())
        qualifier = self.choices["qualifier"].get()
        values["qualifier"] = "" if qualifier == NO_QUALIFIER else qualifier
        values["header"] = self.header.get()
        return values

    def _browse(self) -> None:
        path = filedialog.askdirectory(parent=self, initialdir=self.v["output_dir"].get() or str(self.base_dir))
        if path:
            self.v["output_dir"].set(path)

    def _row_limit(self) -> None:
        RowLimitWindow(self, self.base_dir, lambda: self.limit_note.configure(text=describe_limit(self.base_dir)))

    def save(self) -> None:
        try:
            save_defaults(self.base_dir, self._values())
        except ConfigError as exc:
            show_error(self, "Configuration", exc)
            return
        self.app.set_status("Configuration saved: new jobs start with these values")
        self.destroy()

    def reset(self) -> None:
        if not messagebox.askyesno("Configuration", "Go back to the built-in values? Saved jobs are not changed.",
                                   parent=self):
            return
        try:
            reset_defaults(self.base_dir)
        except ConfigError as exc:
            show_error(self, "Configuration", exc)
            return
        self.problem.configure(text="")
        self._show(dict(DEFAULTS))
        self.app.set_status("Configuration reset to the built-in values")
