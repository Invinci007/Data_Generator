"""Tools > Row limit: the most rows one run may hold (max_rows_per_run in config/policy.json), or no limit."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable

from ..connections import AdminPolicy
from ..engine.errors import ConfigError
from .widgets import fit_window, show_error


def policy_path(base_dir: Path) -> Path:
    return Path(base_dir) / "config" / "policy.json"


def describe_limit(base_dir: Path) -> str:
    try:
        limit = AdminPolicy.load(policy_path(base_dir)).max_rows_per_run
    except ConfigError as exc:
        return str(exc)
    return "No limit" if limit is None else f"At most {limit:,} rows per run"


class RowLimitWindow(tk.Toplevel):
    def __init__(self, parent, base_dir: Path, on_saved: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        self.title("Row limit")
        fit_window(self, 620, 330)
        self.transient(parent.winfo_toplevel())
        self.path = policy_path(base_dir)
        self.on_saved = on_saved
        try:
            limit = AdminPolicy.load(self.path).max_rows_per_run
        except ConfigError as exc:
            show_error(self, "Row limit", exc)
            limit = AdminPolicy().max_rows_per_run
        self.no_limit = tk.BooleanVar(value=limit is None)
        self.rows = tk.StringVar(value="" if limit is None else str(limit))

        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, wraplength=580, justify="left", text=(
            "The most rows one run may generate or load, for every table together. It stops a run that is far larger "
            "than intended. A load of an existing file stops when it passes the limit, keeping the rows committed so "
            "far.")).pack(anchor="w")
        choice = ttk.Frame(body)
        choice.pack(anchor="w", pady=12)
        ttk.Radiobutton(choice, text="At most", value=False, variable=self.no_limit,
                        command=self._changed).grid(row=0, column=0, sticky="w")
        self.entry = ttk.Entry(choice, textvariable=self.rows, width=14)
        self.entry.grid(row=0, column=1, padx=4)
        ttk.Label(choice, text="rows per run").grid(row=0, column=2, sticky="w")
        ttk.Radiobutton(choice, text="No limit (when you are not sure how many rows there are)", value=True,
                        variable=self.no_limit, command=self._changed).grid(row=1, column=0, columnspan=3, sticky="w",
                                                                            pady=(6, 0))
        ttk.Label(body, foreground="#57606a", wraplength=580, justify="left", text=(
            f"Saved in {self.path}, which every user of this folder shares. An administrator who wants to keep a limit "
            f"can make that file read-only.")).pack(anchor="w")
        bar = ttk.Frame(body)
        bar.pack(fill="x", side="bottom")
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="Save", command=self.save, style="Accent.TButton").pack(side="right", padx=6)
        self._changed()

    def _changed(self) -> None:
        self.entry.state(["disabled" if self.no_limit.get() else "!disabled"])

    def save(self) -> None:
        try:
            if self.no_limit.get():
                limit = None
            else:
                text = self.rows.get().strip().replace(",", "")
                if not text.isdigit() or int(text) < 1:
                    raise ConfigError("The row limit must be a whole number, 1 or more, or choose No limit")
                limit = int(text)
            AdminPolicy.save_row_limit(self.path, limit)
        except ConfigError as exc:
            show_error(self, "Row limit", exc)
            return
        if self.on_saved is not None:
            self.on_saved()
        self.destroy()
