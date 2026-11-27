"""Preset chooser (apply a saved column configuration) and the Tools > Presets window (rename / delete)."""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import Callable

from ..engine.errors import TdgError
from ..engine.policies import REGISTRY
from ..engine.presets import Preset, PresetLibrary
from .widgets import show_error
from .widgets import fit_window, scrolling_body


def presets_path(base_dir: Path) -> Path:
    return Path(base_dir) / "config" / "presets.json"


class _PresetList(ttk.Frame):
    def __init__(self, parent, library: PresetLibrary, policy_filter: str | None = None) -> None:
        super().__init__(parent)
        self.library = library
        self.policy_filter = policy_filter
        self.tree = ttk.Treeview(self, columns=("policy", "description"), show="tree headings", height=12,
                                 selectmode="browse")
        for c, title, width in (("#0", "Preset", 220), ("policy", "Policy", 160), ("description", "Description", 300)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width)
        self.tree.pack(fill="both", expand=True)
        self.details = tk.Text(self, height=6, font=("Consolas", 9), wrap="word")
        self.details.pack(fill="x", pady=(6, 0))
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show_details())
        self.fill()

    def fill(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for p in self.library.presets:
            if self.policy_filter and p.policy != self.policy_filter:
                continue
            label = REGISTRY[p.policy].label if p.policy in REGISTRY else p.policy
            self.tree.insert("", "end", iid=p.name, text=p.name, values=(label, p.description))

    def selected(self) -> Preset | None:
        sel = self.tree.selection()
        return self.library.get(sel[0]) if sel else None

    def show_details(self) -> None:
        preset = self.selected()
        self.details.delete("1.0", "end")
        if preset:
            self.details.insert("1.0", json.dumps(preset.config, indent=1))


class PresetChooser(tk.Toplevel):
    """Pick a preset for one column; on_pick receives the Preset."""

    def __init__(self, parent, base_dir: Path, column: str, on_pick: Callable[[Preset], None]) -> None:
        super().__init__(parent)
        self.title(f"Apply preset to {column}")
        self.transient(parent.winfo_toplevel())
        fit_window(self, 720, 420)
        self.on_pick = on_pick
        try:
            library = PresetLibrary(presets_path(base_dir))
        except TdgError as exc:
            self.destroy()
            show_error(parent, "Presets", exc)
            return
        body = scrolling_body(self, padding=10)
        if not library.presets:
            ttk.Label(body, text="No presets yet. Configure a column and use 'Save as preset...'.").pack(anchor="w")
        self.list = _PresetList(body, library)
        self.list.pack(fill="both", expand=True)
        self.list.tree.bind("<Double-1>", lambda e: self.pick())
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="Apply", command=self.pick).pack(side="right", padx=6)

    def pick(self) -> None:
        preset = self.list.selected()
        if preset is None:
            return
        self.destroy()
        self.on_pick(preset)


class PresetWindow(tk.Toplevel):
    """Tools > Presets: rename and delete saved presets."""

    def __init__(self, parent, base_dir: Path) -> None:
        super().__init__(parent)
        self.title("Column presets (config/presets.json)")
        fit_window(self, 760, 440)
        self.path = presets_path(base_dir)
        try:
            self.library = PresetLibrary(self.path)
        except TdgError as exc:
            self.destroy()
            show_error(parent, "Presets", exc)
            return
        body = scrolling_body(self, padding=10)
        self.list = _PresetList(body, self.library)
        self.list.pack(fill="both", expand=True)
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Rename...", command=self.rename).pack(side="left")
        ttk.Button(bar, text="Delete", command=self.delete).pack(side="left", padx=6)
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="right")
        ttk.Label(body, foreground="#57606a", text=(
            "Create presets on the Columns screen with 'Save as preset...'; apply them to any column with "
            "'Apply preset...'.")).pack(anchor="w", pady=(6, 0))

    def _save(self) -> None:
        try:
            self.library.save()
        except OSError as exc:
            show_error(self, "Presets", exc)
        self.list.fill()

    def rename(self) -> None:
        preset = self.list.selected()
        if preset is None:
            return
        new = simpledialog.askstring("Rename preset", "New name:", initialvalue=preset.name, parent=self)
        if not new or new == preset.name:
            return
        try:
            self.library.rename(preset.name, new)
        except TdgError as exc:
            show_error(self, "Rename preset", exc)
            return
        self._save()

    def delete(self) -> None:
        preset = self.list.selected()
        if preset and messagebox.askyesno("Delete preset", f"Delete preset {preset.name!r}?", parent=self):
            self.library.remove(preset.name)
            self._save()
