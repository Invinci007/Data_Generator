"""Window that shows the data profile of generated rows, one tab per table."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from ..engine.profiler import PROFILE_COLUMNS, TableProfile, write_profile_csv
from .theme import stripe
from .widgets import OK_FG, show_error
from .widgets import fit_window, scrolling_body

WIDTHS = {"Column": 170, "Type": 90, "Duplicates": 96, "Min": 170, "Max": 170, "Top pattern": 170, "Top values": 420}
LEFT_ALIGNED = ("Column", "Type", "Min", "Max", "Top pattern", "Top values")


def run_profile_note(report) -> str:
    """What the figures of a finished run cover."""
    if report.run_id.startswith("files-"):
        return getattr(report, "profile_note", "") or f"All rows written to files by run {report.run_id}."
    if report.status == "done" and report.message.startswith("Nothing is loaded yet"):  # bulk files
        return f"All rows written to the bulk files by run {report.run_id}; they are not in the database yet."
    return (f"The rows run {report.run_id} inserted into the database ({report.status}). Rejected rows, and rows that "
            f"were already in the table, are not counted.")


class ProfileWindow(tk.Toplevel):
    def __init__(self, parent, profiles: list[TableProfile], note: str = "") -> None:
        super().__init__(parent)
        self.title("Data profile")
        fit_window(self, 1200, 560)
        self.profiles = profiles
        body = scrolling_body(self, padding=10)
        ttk.Label(body, wraplength=1150, justify="left", foreground="#57606a", text=(
            (note + " " if note else "") + "Distinct = different values. Unique = values that occur exactly once. "
            "Duplicates = rows repeating an earlier value. A + or ? means the column has more than 200,000 different "
            "values, so the count was not finished.")).pack(anchor="w")
        tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True, pady=8)
        for profile in profiles:
            tabs.add(self._table_tab(tabs, profile), text=f"{profile.table} ({profile.rows:,})")
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        ttk.Button(bar, text="Save as CSV...", command=self.export).pack(side="left")
        self.status = ttk.Label(bar, text="")
        self.status.pack(side="left", padx=10)
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="right")

    def _table_tab(self, parent, profile: TableProfile) -> ttk.Frame:
        frame = ttk.Frame(parent, padding=4)
        duplicates = "not counted" if profile.duplicate_rows is None else f"{profile.duplicate_rows:,}"
        ttk.Label(frame, text=f"{profile.rows:,} rows, {len(profile.columns)} columns, fully duplicated rows: "
                              f"{duplicates}").pack(anchor="w")
        grid = ttk.Frame(frame)
        grid.pack(fill="both", expand=True, pady=(4, 0))
        tree = ttk.Treeview(grid, columns=PROFILE_COLUMNS, show="headings")
        for c in PROFILE_COLUMNS:
            tree.heading(c, text=c)
            tree.column(c, width=WIDTHS.get(c, 76), stretch=False, anchor="w" if c in LEFT_ALIGNED else "e")
        for column in profile.columns:
            tree.insert("", "end", values=column.cells())
        stripe(tree)
        ys =ttk.Scrollbar(grid, orient="vertical", command=tree.yview)
        xs = ttk.Scrollbar(grid, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        grid.rowconfigure(0, weight=1)
        grid.columnconfigure(0, weight=1)
        return frame

    def export(self) -> None:
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", initialfile="data_profile.csv",
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            write_profile_csv(Path(path), self.profiles)
        except OSError as exc:
            show_error(self, "Save profile", exc)
            return
        self.status.configure(text=f"Saved {path}", foreground=OK_FG)
