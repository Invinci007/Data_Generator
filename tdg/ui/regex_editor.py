"""Regex editor dialog (spec 8.3): pattern entry, token buttons, 10 samples, length, unique count, errors."""
from __future__ import annotations

import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import ttk
from typing import Callable

from ..engine.environment import Environment
from ..engine.patterns import TOKEN_SNIPPETS, PatternEntry, PatternLibrary, try_pattern
from .widgets import ERROR_FG, OK_FG, WARN_FG, show_error
from .widgets import fit_window, scrolling_body


class RegexEditor(tk.Toplevel):
    def __init__(self, parent, base_dir: Path, pattern: str = "", column_length: int | None = None,
                 rows: int | None = None, on_use: Callable[[str], None] | None = None,
                 entry: PatternEntry | None = None, on_saved: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        self.title("Regex editor")
        self.transient(parent)
        fit_window(self, 760, 560)
        self.base_dir = Path(base_dir)
        self.on_use = on_use
        self.on_saved = on_saved
        env = Environment(config_dir=self.base_dir / "config", reference_date=date.today())
        self.list_loader = env.list_values
        self.date_range = env.date_range
        self.reference_date = env.reference_date

        self.pattern = tk.StringVar(value=entry.pattern if entry else pattern)
        self.length = tk.StringVar(value=str(column_length or ""))
        self.rows = tk.StringVar(value=str(rows or ""))
        self.pid = tk.StringVar(value=entry.pattern_id if entry else "")
        self.org = tk.StringVar(value=entry.organisation if entry else "")
        self.desc = tk.StringVar(value=entry.description if entry else "")

        body = scrolling_body(self, padding=10)
        pick = ttk.Frame(body)
        pick.pack(fill="x", pady=(0, 6))
        ttk.Label(pick, text="Start from library pattern").pack(side="left")
        self.library = PatternLibrary(self.base_dir / "config" / "patterns.csv")
        self.pick = tk.StringVar()
        box = ttk.Combobox(pick, textvariable=self.pick, state="readonly", width=40,
                           values=[f"{e.pattern_id} - {e.description}" for e in self.library.entries])
        box.pack(side="left", padx=4)
        box.bind("<<ComboboxSelected>>", lambda e: self._load_from_library())
        ttk.Label(body, text="Pattern (regex with {{tokens}})").pack(anchor="w")
        self.entry = ttk.Entry(body, textvariable=self.pattern, font=("Consolas", 11))
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", lambda e: self.run_test())
        tokens = ttk.Frame(body)
        tokens.pack(fill="x", pady=4)
        for label, snippet in TOKEN_SNIPPETS:
            ttk.Button(tokens, text=label, command=lambda s=snippet: self._insert(s)).pack(side="left", padx=1)

        opts = ttk.Frame(body)
        opts.pack(fill="x", pady=4)
        ttk.Label(opts, text="Column length").pack(side="left")
        ttk.Entry(opts, textvariable=self.length, width=6).pack(side="left", padx=(4, 12))
        ttk.Label(opts, text="Unique rows needed").pack(side="left")
        ttk.Entry(opts, textvariable=self.rows, width=10).pack(side="left", padx=4)
        ttk.Button(opts, text="Test", command=self.run_test).pack(side="right")

        self.info = ttk.Label(body, text="", justify="left", wraplength=720)
        self.info.pack(anchor="w", pady=4)
        self.samples = tk.Listbox(body, height=10, font=("Consolas", 10))
        self.samples.pack(fill="both", expand=True)

        lib = ttk.LabelFrame(body, text="Pattern library (config/patterns.csv)", padding=6)
        lib.pack(fill="x", pady=(8, 0))
        for label, var, width in (("Id", self.pid, 16), ("Organisation", self.org, 16), ("Description", self.desc, 30)):
            ttk.Label(lib, text=label).pack(side="left")
            ttk.Entry(lib, textvariable=var, width=width).pack(side="left", padx=(4, 10))
        ttk.Button(lib, text="Save to library", command=self.save_to_library).pack(side="right")

        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side="right")
        if on_use:
            ttk.Button(buttons, text="Use this pattern", command=self.use).pack(side="right", padx=6)
        self.entry.focus_set()
        if self.pattern.get():
            self.run_test()

    def _load_from_library(self) -> None:
        entry = self.library.get(self.pick.get().split(" - ", 1)[0])
        if entry:
            self.pattern.set(entry.pattern)
            self.pid.set(entry.pattern_id)
            self.org.set(entry.organisation)
            self.desc.set(entry.description)
            self.run_test()

    def _insert(self, snippet: str) -> None:
        self.entry.insert("insert", snippet)
        self.entry.focus_set()

    @staticmethod
    def _int(text: str) -> int | None:
        text = text.strip()
        return int(text) if text.isdigit() else None

    def run_test(self):
        result = try_pattern(self.pattern.get(), list_loader=self.list_loader, date_range=self.date_range,
                             reference_date=self.reference_date, column_length=self._int(self.length.get()),
                             rows=self._int(self.rows.get()))
        self.samples.delete(0, "end")
        if not result.ok:
            self.info.configure(text=result.error, foreground=ERROR_FG)
            return result
        for s in result.samples:
            self.samples.insert("end", s)
        length = f"{result.min_len}" if result.min_len == result.max_len else \
            f"{result.min_len} - {result.max_len if result.max_len is not None else '?'}"
        space = "unique by sequence" if result.value_space is None else (
            f"{result.value_space:,}" if result.value_space < 10 ** 15 else "more than 10^15")
        lines = [f"Length: {length}    Distinct values: {space}"] + [f"Warning: {w}" for w in result.warnings]
        self.info.configure(text="\n".join(lines), foreground=WARN_FG if result.warnings else OK_FG)
        return result

    def use(self) -> None:
        result = self.run_test()
        if not result.ok:
            return
        if self.on_use:
            self.on_use(self.pattern.get())
        self.destroy()

    def save_to_library(self) -> None:
        result = self.run_test()
        if not result.ok:
            return
        library = PatternLibrary(self.base_dir / "config" / "patterns.csv")
        try:
            library.put(PatternEntry(self.pid.get().strip(), self.org.get().strip(), self.desc.get().strip(),
                                     self.pattern.get(), result.samples[0] if result.samples else ""))
            library.save()
        except Exception as exc:
            show_error(self, "Pattern library", exc)
            return
        if self.on_saved:
            self.on_saved()
        self.info.configure(text=f"Saved {self.pid.get()} to the library.", foreground=OK_FG)


class PatternLibraryWindow(tk.Toplevel):
    def __init__(self, parent, base_dir: Path) -> None:
        super().__init__(parent)
        self.title("Pattern library")
        fit_window(self, 900, 420)
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "config" / "patterns.csv"
        cols = ("organisation", "description", "pattern", "sample")
        self.tree = ttk.Treeview(self, columns=cols, show="tree headings")
        for c, title, width in (("#0", "Id", 130), ("organisation", "Organisation", 110),
                                ("description", "Description", 200), ("pattern", "Pattern", 280),
                                ("sample", "Sample", 150)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width)
        self.tree.pack(fill="both", expand=True, padx=8, pady=8)
        self.tree.bind("<Double-1>", lambda e: self.edit())
        bar = ttk.Frame(self, padding=(8, 0, 8, 8))
        bar.pack(fill="x")
        ttk.Button(bar, text="New...", command=self.new).pack(side="left")
        ttk.Button(bar, text="Edit / test...", command=self.edit).pack(side="left", padx=6)
        ttk.Button(bar, text="Delete", command=self.delete).pack(side="left")
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="right")
        self.refresh()

    def refresh(self) -> None:
        self.library = PatternLibrary(self.path)
        self.tree.delete(*self.tree.get_children())
        for e in self.library.entries:
            self.tree.insert("", "end", iid=e.pattern_id, text=e.pattern_id,
                             values=(e.organisation, e.description, e.pattern, e.sample))

    def new(self) -> None:
        RegexEditor(self, self.base_dir, on_saved=self.refresh)

    def edit(self) -> None:
        sel = self.tree.selection()
        if sel:
            RegexEditor(self, self.base_dir, entry=self.library.get(sel[0]), on_saved=self.refresh)

    def delete(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.library.remove(sel[0])
        try:
            self.library.save()
        except OSError as exc:
            show_error(self, "Pattern library", exc)
        self.refresh()
