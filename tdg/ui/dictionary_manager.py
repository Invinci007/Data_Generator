"""Dictionary manager (spec 6.4): profiles, row counts per file, preview of the first 100 rows,
Add profile, Open in editor, Import CSV with column mapping, Validate, Reload."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from ..engine.dictionaries import FILES, DictionaryRegistry
from ..engine.dictionary_admin import (TARGET_COLUMNS, create_profile, file_summary, guess_mapping, import_csv,
                                       preview_rows, read_header)
from ..engine.errors import TdgError
from .screens.report import open_path
from .widgets import ERROR_FG, OK_FG, WARN_FG, show_error
from .widgets import fit_window

NONE = "(none)"


class DictionaryManager(tk.Toplevel):
    def __init__(self, parent, base_dir: Path) -> None:
        super().__init__(parent)
        self.title("Dictionary manager")
        fit_window(self, 1050, 620)
        self.root_dir = Path(base_dir) / "dictionaries"
        self.registry = DictionaryRegistry(self.root_dir)

        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=8, pady=8)
        left = ttk.Frame(paned)
        ttk.Label(left, text="Profiles").pack(anchor="w")
        self.profiles = tk.Listbox(left, width=24, exportselection=False)
        self.profiles.pack(fill="both", expand=True)
        self.profiles.bind("<<ListboxSelect>>", lambda e: self.show_profile())
        ttk.Button(left, text="Add profile...", command=self.add_profile).pack(fill="x", pady=(6, 0))
        paned.add(left, weight=1)

        right = ttk.Frame(paned)
        self.files = ttk.Treeview(right, columns=("rows", "rejected", "dups", "status"), show="tree headings",
                                  height=4)
        for c, title, width in (("#0", "File", 200), ("rows", "Rows", 80), ("rejected", "Rejected", 80),
                                ("dups", "Duplicates", 80), ("status", "Status", 360)):
            self.files.heading(c, text=title)
            self.files.column(c, width=width)
        self.files.tag_configure("ok", foreground=OK_FG)
        self.files.tag_configure("warn", foreground=WARN_FG)
        self.files.tag_configure("bad", foreground=ERROR_FG)
        self.files.pack(fill="x")
        self.files.bind("<<TreeviewSelect>>", lambda e: self.show_preview())
        bar = ttk.Frame(right)
        bar.pack(fill="x", pady=6)
        ttk.Button(bar, text="Open in editor", command=self.open_file).pack(side="left")
        ttk.Button(bar, text="Import CSV...", command=self.import_dialog).pack(side="left", padx=6)
        ttk.Button(bar, text="Validate", command=self.validate).pack(side="left")
        ttk.Button(bar, text="Reload", command=self.show_profile).pack(side="left", padx=6)
        ttk.Label(right, text="First 100 rows").pack(anchor="w")
        grid = ttk.Frame(right)
        grid.pack(fill="both", expand=True)
        self.preview = ttk.Treeview(grid, show="headings")
        ys = ttk.Scrollbar(grid, command=self.preview.yview)
        xs = ttk.Scrollbar(grid, orient="horizontal", command=self.preview.xview)
        self.preview.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.preview.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        grid.rowconfigure(0, weight=1)
        grid.columnconfigure(0, weight=1)
        paned.add(right, weight=4)
        self.refresh_profiles()

    # --- profiles and files -----------------------------------------------------------------------

    def refresh_profiles(self, select: str | None = None) -> None:
        self.registry = DictionaryRegistry(self.root_dir)
        ids = self.registry.ids()
        self.profiles.delete(0, "end")
        for pid in ids:
            self.profiles.insert("end", pid)
        if ids:
            index = ids.index(select) if select in ids else 0
            self.profiles.selection_set(index)
            self.show_profile()

    @property
    def profile(self):
        sel = self.profiles.curselection()
        return self.registry.get(self.profiles.get(sel[0])) if sel else None

    def show_profile(self) -> None:
        profile = self.profile
        self.files.delete(*self.files.get_children())
        if profile is None:
            return
        for s in file_summary(profile):
            if not s.exists:
                status, tag = ("missing (required)" if FILES[s.kind][2] else "missing (optional)"), "bad"
            elif s.error:
                status, tag = s.error, "bad"
            elif s.rejected:
                status, tag = f"{s.rejected} line(s) rejected - press Validate for details", "warn"
            elif not s.rows and FILES[s.kind][2]:
                status, tag = "no rows", "bad"
            else:
                status, tag = "OK", "ok"
            self.files.insert("", "end", iid=s.kind, text=Path(s.file).name,
                              values=(s.rows, s.rejected, s.duplicates, status), tags=(tag,))
        first = self.files.get_children()
        if first:
            self.files.selection_set(first[0])

    def show_preview(self) -> None:
        profile, sel = self.profile, self.files.selection()
        self.preview.delete(*self.preview.get_children())
        if profile is None or not sel:
            return
        try:
            columns, rows = preview_rows(profile, sel[0])
        except TdgError as exc:
            self.preview.configure(columns=("error",))
            self.preview.heading("error", text="Error")
            self.preview.insert("", "end", values=(str(exc),))
            return
        self.preview.configure(columns=columns)
        for c in columns:
            self.preview.heading(c, text=c)
            self.preview.column(c, width=120)
        for row in rows:
            self.preview.insert("", "end", values=row)

    # --- actions ---------------------------------------------------------------------------------------

    def add_profile(self) -> None:
        pid = simpledialog.askstring("Add profile", "Profile id (e.g. acme_GB):", parent=self)
        if not pid:
            return
        country = simpledialog.askstring("Add profile", "Country code (e.g. GB):", parent=self) or ""
        current = self.profile.profile_id if self.profile else None
        copy = current if current and messagebox.askyesno(
            "Add profile", f"Copy the files of {current}? (No = start from empty files)", parent=self) else None
        try:
            create_profile(self.root_dir, pid.strip(), country.strip(), f"{pid} dictionaries", copy)
        except TdgError as exc:
            show_error(self, "Add profile", exc)
            return
        self.refresh_profiles(select=pid.strip())

    def open_file(self) -> None:
        profile, sel = self.profile, self.files.selection()
        if profile and sel:
            open_path(profile.folder / FILES[sel[0]][0])

    def validate(self) -> None:
        profile = self.profile
        if profile is None:
            return
        profile.reload()
        problems = profile.validate()
        if problems:
            show_error(self, f"{profile.profile_id}: problems", "\n".join(problems[:60]))
        else:
            messagebox.showinfo("Validate", f"{profile.profile_id}: every file loads without errors.", parent=self)
        self.show_profile()

    def import_dialog(self) -> None:
        profile = self.profile
        if profile is None:
            return
        source = filedialog.askopenfilename(parent=self, title="CSV to import",
                                            filetypes=[("CSV files", "*.csv *.txt"), ("All files", "*.*")])
        if source:
            ImportDialog(self, profile, Path(source), self.files.selection()[0] if self.files.selection()
                         else "first_names", on_done=self.show_profile)


class ImportDialog(tk.Toplevel):
    """Map the source file's columns onto the dictionary file's columns, then append or replace."""

    def __init__(self, parent, profile, source: Path, kind: str, on_done) -> None:
        super().__init__(parent)
        self.title(f"Import {source.name}")
        self.transient(parent)
        self.profile, self.source, self.on_done = profile, source, on_done
        self.kind = tk.StringVar(value=kind)
        self.mode = tk.StringVar(value="append")
        self.encoding = tk.StringVar(value="utf-8")
        self.delimiter = tk.StringVar(value=",")
        self.vars: dict[str, tk.StringVar] = {}

        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="Import into").grid(row=0, column=0, sticky="w")
        box = ttk.Combobox(top, textvariable=self.kind, values=list(TARGET_COLUMNS), state="readonly", width=16)
        box.grid(row=0, column=1, sticky="w", padx=4)
        box.bind("<<ComboboxSelected>>", lambda e: self.build_mapping())
        ttk.Label(top, text="Encoding").grid(row=0, column=2, padx=(12, 0))
        ttk.Entry(top, textvariable=self.encoding, width=10).grid(row=0, column=3, padx=4)
        ttk.Label(top, text="Delimiter").grid(row=0, column=4)
        ttk.Entry(top, textvariable=self.delimiter, width=4).grid(row=0, column=5, padx=4)
        ttk.Button(top, text="Re-read header", command=self.build_mapping).grid(row=0, column=6, padx=4)
        self.map_frame = ttk.LabelFrame(self, text="Dictionary column  <-  source column", padding=10)
        self.map_frame.pack(fill="both", expand=True, padx=10)
        bottom = ttk.Frame(self, padding=10)
        bottom.pack(fill="x")
        ttk.Radiobutton(bottom, text="Append", value="append", variable=self.mode).pack(side="left")
        ttk.Radiobutton(bottom, text="Replace file", value="replace", variable=self.mode).pack(side="left", padx=8)
        ttk.Button(bottom, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bottom, text="Import", command=self.run).pack(side="right", padx=6)
        self.build_mapping()

    def build_mapping(self) -> None:
        for child in self.map_frame.winfo_children():
            child.destroy()
        try:
            header = read_header(self.source, self.encoding.get(), self.delimiter.get())
        except (OSError, UnicodeDecodeError, TdgError) as exc:
            ttk.Label(self.map_frame, text=str(exc), foreground=ERROR_FG).grid(row=0, column=0)
            return
        guess = guess_mapping(self.kind.get(), header)
        self.vars = {}
        mandatory = FILES[self.kind.get()][1]
        for row, target in enumerate(TARGET_COLUMNS[self.kind.get()]):
            label = target + (" *" if target in mandatory else "")
            ttk.Label(self.map_frame, text=label).grid(row=row, column=0, sticky="w", pady=1)
            var = tk.StringVar(value=guess[target] or NONE)
            ttk.Combobox(self.map_frame, textvariable=var, values=[NONE] + header, state="readonly",
                         width=30).grid(row=row, column=1, sticky="w", padx=6, pady=1)
            self.vars[target] = var

    def run(self) -> None:
        mapping = {t: (v.get() if v.get() != NONE else None) for t, v in self.vars.items()}
        if self.mode.get() == "replace" and not messagebox.askyesno(
                "Replace", "Replace the existing file with the imported rows?", parent=self):
            return
        try:
            result = import_csv(self.profile, self.kind.get(), self.source, mapping, self.mode.get(),
                                self.encoding.get(), self.delimiter.get())
        except (OSError, UnicodeDecodeError, TdgError) as exc:
            show_error(self, "Import", exc)
            return
        text = f"Imported {result.imported:,} rows, skipped {result.skipped:,}."
        if result.messages:
            text += "\n\n" + "\n".join(result.messages[:20])
        messagebox.showinfo("Import", text, parent=self)
        self.on_done()
        self.destroy()
