"""Step 5: job-wide settings (country, dictionaries, seed and reference date, batching, load mode)."""
from __future__ import annotations

import os
import secrets
import tkinter as tk
from datetime import date
from tkinter import filedialog, ttk

from ...engine.country_rules import CountryRules
from ...engine.dictionaries import DictionaryRegistry
from ...engine.errors import ConfigError, TdgError
from ...engine.flatfile import FlatFileFormat
from ...engine.job import MAX_PARALLEL_CONNECTIONS, parse_size
from ...engine.parallel import suggested_processes
from ...engine.sql_script import DIALECTS
from ..flatfile_ui import DELIMITERS, FormatDialog
from ..target_ui import TargetWindow
from ..target_ui import describe as describe_target
from ..widgets import LabeledEntries, show_error
from .base import Screen

INT_FIELDS = ("seed", "batch_size", "commit_interval", "max_errors", "parent_key_limit", "key_gap")
DATE_FIELDS = ("reference_date", "date_min", "date_max")
MODES = (("insert", "Insert (append)"), ("clear_and_insert", "Clear marked tables, then insert"),
         ("file", "File only (flat files, with optional SQL scripts)"))


LOAD_METHOD_LABELS = {
    "insert": "Standard insert (one connection)",
    "background": "Background writer (generate and insert apart)",
    "parallel_tables": "Parallel tables (one connection per table at a time)",
    "parallel": "Parallel connections (several into one table)",
    "bulk": "Bulk files and loader script (SQL*Loader, bcp, LOAD)"}
LOAD_METHOD_NOTES = {
    "insert": "The safest choice, and the only one that keeps the rows in generated order. Fine for most volumes.",
    "background": "Rows are generated while the previous batch is being inserted, on a second connection. A small "
                  "gain with no change in behaviour.",
    "parallel_tables": "Tables not linked by a foreign key can load at the same time; each table takes one connection "
                       "at a time. Helps when a job has several tables. Every batch is committed.",
    "parallel": "Several connections insert into the same table. Best for one large table, up to what the database "
                "accepts. Every batch is committed, and the row order in the table can vary; the rows are the same.",
    "bulk": "Fastest for very large volumes. Writes the data, control files and a script to run on a machine with the "
            "database's loader. Nothing is loaded and no table is cleared until you run the script."}


ON_ERROR_LABELS = {
    "stop": "Stop at the first rejected row",
    "limit": "Continue, up to a limit of rejected rows per table",
    "continue": "Continue, no limit"}
ON_ERROR_NOTES = {
    "stop": "The run stops after the batch with the first rejected row. Rows already committed and the good rows of "
            "that batch stay; the tables after it are not loaded. Purge the run on the Report step to remove them.",
    "limit": "Good rows are loaded and failed rows go to a reject file with the database's reason. The run stops when "
             "a table has more rejected rows than the limit.",
    "continue": "Good rows are loaded and failed rows go to a reject file with the database's reason, however many "
                "there are. If most rows fail, the run is slow and the reject file can grow large."}


SPLIT_LABELS = {"single": "One file per table", "size": "Several files, by size", "rows": "Several files, by rows"}
SPLIT_NOTES = {"single": "", "size": "the most in each file, such as 200 MB", "rows": "rows in each file, such as 1000000"}


def default_profile(profiles: list[str], country: str | None) -> str | None:
    """default_<COUNTRY> if it exists, else any profile ending in _<COUNTRY>, else the first one."""
    country = (country or "").upper()
    for wanted in (f"default_{country}",):
        if wanted in profiles:
            return wanted
    matches = [p for p in profiles if country and p.upper().endswith("_" + country)]
    return matches[0] if matches else (profiles[0] if profiles else None)


class SettingsScreen(Screen):
    def build(self) -> None:
        self.vars = {k: tk.StringVar() for k in ("country", "dictionary_profile", "schema_map", "output_dir")
                     + INT_FIELDS + DATE_FIELDS}
        self.mode = tk.StringVar(value="insert")
        self.file_format: dict = {}
        self.method_label = tk.StringVar(value=LOAD_METHOD_LABELS["insert"])
        self.connections = tk.StringVar(value="4")
        self.sql_ddl, self.sql_dml = tk.BooleanVar(), tk.BooleanVar()
        self.sql_vars = {"dialect": tk.StringVar(value=DIALECTS[0]), "schema": tk.StringVar(),
                         "commit_every": tk.StringVar(value="1000")}
        form = LabeledEntries(self)
        form.pack(anchor="w")
        self.country_box = form.add("Country", self.vars["country"], choices=[])
        self.profile_box = form.add("Dictionary profile", self.vars["dictionary_profile"], choices=[])
        form.add("Random seed", self.vars["seed"], width=16)
        ttk.Button(form, text="New random seed", command=self._new_seed).grid(row=form.row - 1, column=2, sticky="w",
                                                                               padx=6)
        form.add("Reference date (YYYY-MM-DD)", self.vars["reference_date"], width=16)
        form.add("Date range from (optional)", self.vars["date_min"], width=16)
        form.add("Date range to (optional)", self.vars["date_max"], width=16)
        form.add("Batch size", self.vars["batch_size"], width=10)
        form.add("Commit every N batches", self.vars["commit_interval"], width=10)
        form.add("Existing parent keys read per FK", self.vars["parent_key_limit"], width=10)
        form.add("Sequence 'auto' key gap", self.vars["key_gap"], width=12)
        form.add("Schema map (FROM=TO, ...)", self.vars["schema_map"])
        ttk.Label(self, foreground="#57606a", wraplength=900, justify="left", text=(
            "Same seed + same template + same reference date = the same data; change the seed for different data "
            "(a table can override it on its Columns tab). Identical rows are guaranteed for CSV output and for "
            "tables that are empty or cleared first. When inserting into a table that already has rows, values "
            "already present (keys, unique columns, sequence start = auto) are skipped, so the rows can differ; use "
            "a fixed sequence start or clear the table for exact repeats.")).pack(anchor="w", pady=(4, 0))

        modes = ttk.LabelFrame(self, text="Load mode", padding=8)
        modes.pack(anchor="w", fill="x", pady=(0, 8), before=form)  # the choices people look for come first
        for value, label in MODES:
            ttk.Radiobutton(modes, text=label, value=value, variable=self.mode).pack(anchor="w")
        method = ttk.Frame(modes)
        method.pack(anchor="w", pady=(6, 0))
        ttk.Label(method, text="Load method").pack(side="left")
        box = ttk.Combobox(method, textvariable=self.method_label, values=list(LOAD_METHOD_LABELS.values()),
                           state="readonly", width=46)
        box.pack(side="left", padx=4)
        box.bind("<<ComboboxSelected>>", lambda e: self._method_changed())
        ttk.Label(method, text="Connections").pack(side="left", padx=(8, 0))
        self.connections_entry = ttk.Entry(method, textvariable=self.connections, width=5)
        self.connections_entry.pack(side="left", padx=4)
        self.method_note = ttk.Label(modes, text="", foreground="#57606a", wraplength=860, justify="left")
        self.method_note.pack(anchor="w")
        errors = ttk.Frame(modes)
        errors.pack(anchor="w", pady=(6, 0))
        ttk.Label(errors, text="On error").pack(side="left")
        self.on_error_label = tk.StringVar(value=ON_ERROR_LABELS["limit"])
        on_error_box = ttk.Combobox(errors, textvariable=self.on_error_label, values=list(ON_ERROR_LABELS.values()),
                                    state="readonly", width=46)
        on_error_box.pack(side="left", padx=4)
        on_error_box.bind("<<ComboboxSelected>>", lambda e: self._on_error_changed())
        ttk.Label(errors, text="Limit").pack(side="left", padx=(8, 0))
        self.limit_entry = ttk.Entry(errors, textvariable=self.vars["max_errors"], width=10)
        self.limit_entry.pack(side="left", padx=4)
        self.on_error_note = ttk.Label(modes, text="", foreground="#57606a", wraplength=860, justify="left")
        self.on_error_note.pack(anchor="w")
        target = ttk.Frame(modes)
        target.pack(anchor="w", pady=(6, 0))
        ttk.Label(target, text="Target").pack(side="left")
        ttk.Button(target, text="Target...", command=self._edit_target).pack(side="left", padx=4)
        self.target_note = ttk.Label(target, text="", foreground="#57606a")
        self.target_note.pack(side="left")
        out = ttk.Frame(modes)
        out.pack(anchor="w", pady=(6, 0))
        ttk.Label(out, text="Output folder").pack(side="left")
        ttk.Entry(out, textvariable=self.vars["output_dir"], width=50).pack(side="left", padx=4)
        ttk.Button(out, text="Browse...", command=self._browse).pack(side="left")
        ttk.Button(out, text="File format...", command=self._edit_format).pack(side="left", padx=6)
        self.format_note = ttk.Label(out, text="", foreground="#57606a")
        self.format_note.pack(side="left")
        script = ttk.Frame(modes)
        script.pack(anchor="w", pady=(6, 0))
        ttk.Label(script, text="With the files, also write:").pack(side="left")
        ttk.Checkbutton(script, text="DDL (CREATE TABLE)", variable=self.sql_ddl).pack(side="left", padx=4)
        ttk.Checkbutton(script, text="DML (INSERT)", variable=self.sql_dml).pack(side="left", padx=4)
        ttk.Label(script, text="for").pack(side="left")
        ttk.Combobox(script, textvariable=self.sql_vars["dialect"], values=list(DIALECTS), state="readonly",
                     width=10).pack(side="left", padx=4)
        ttk.Label(script, text="schema").pack(side="left")
        ttk.Entry(script, textvariable=self.sql_vars["schema"], width=14).pack(side="left", padx=4)
        ttk.Label(script, text="commit every").pack(side="left")
        ttk.Entry(script, textvariable=self.sql_vars["commit_every"], width=8).pack(side="left", padx=4)
        split = ttk.Frame(modes)
        split.pack(anchor="w", pady=(6, 0))
        ttk.Label(split, text="Output files").pack(side="left")
        self.split_label = tk.StringVar(value=SPLIT_LABELS["single"])
        split_box = ttk.Combobox(split, textvariable=self.split_label, values=list(SPLIT_LABELS.values()),
                                 state="readonly", width=26)
        split_box.pack(side="left", padx=4)
        split_box.bind("<<ComboboxSelected>>", lambda e: self._split_changed())
        self.split_value = tk.StringVar()
        self.split_entry = ttk.Entry(split, textvariable=self.split_value, width=14)
        self.split_entry.pack(side="left", padx=4)
        self.split_note = ttk.Label(split, text="", foreground="#57606a")
        self.split_note.pack(side="left")
        cores = os.cpu_count() or 1
        processes = ttk.Frame(modes)
        processes.pack(anchor="w", pady=(6, 0))
        ttk.Label(processes, text="Processes").pack(side="left")
        self.processes = tk.StringVar(value="1")
        ttk.Combobox(processes, textvariable=self.processes, width=5,
                     values=[str(n) for n in range(1, max(cores, 1) + 1)]).pack(side="left", padx=4)
        ttk.Button(processes, text=f"Use suggested ({suggested_processes(cores)})",
                   command=lambda: self.processes.set(str(suggested_processes(cores)))).pack(side="left")
        ttk.Label(processes, foreground="#57606a",
                  text=f"This computer has {cores} cores. More processes are faster and use more memory.").pack(
            side="left", padx=6)
        self.load_after = tk.BooleanVar()
        ttk.Checkbutton(modes, variable=self.load_after,
                        text="After writing the files, load them into the database (needs a connection)").pack(
            anchor="w", pady=(6, 0))
        ttk.Button(modes, text="Mark all tables 'clear before load'", command=self._clear_all).pack(anchor="w",
                                                                                                    pady=(6, 0))

    def on_show(self) -> None:
        base = self.app_state.base_dir
        try:
            self.country_box.configure(values=CountryRules(base / "config" / "country_rules.csv").codes())
        except Exception as exc:
            self.app.set_status(f"Country rules: {exc}")
        profiles = DictionaryRegistry(base / "dictionaries").ids()
        self.profile_box.configure(values=profiles)
        t = self.app_state.template
        if not t.get("dictionary_profile"):
            t["dictionary_profile"] = default_profile(profiles, t.get("country"))
        defaults = {"seed": 1, "batch_size": 2000, "commit_interval": 10, "max_errors": 1000,
                    "parent_key_limit": 100_000, "key_gap": 1_000_000}
        for k in INT_FIELDS:
            self.vars[k].set(str(t.get(k, defaults[k])))
        for k in DATE_FIELDS:
            self.vars[k].set(t.get(k) or "")
        self.vars["country"].set(t.get("country") or "")
        self.vars["dictionary_profile"].set(t.get("dictionary_profile") or "")
        self.vars["schema_map"].set(", ".join(f"{a}={b}" for a, b in (t.get("schema_map") or {}).items()))
        self.vars["output_dir"].set(str(self.app_state.output_dir or base / "output"))
        self.mode.set(t.get("load_mode") or "insert")
        self.method_label.set(LOAD_METHOD_LABELS.get(t.get("load_method") or "insert", LOAD_METHOD_LABELS["insert"]))
        self.connections.set(str(t.get("parallel_connections") or 4))
        self._method_changed()
        self.on_error_label.set(ON_ERROR_LABELS.get(t.get("on_error") or "limit", ON_ERROR_LABELS["limit"]))
        self._on_error_changed()
        self.target_note.configure(text=describe_target(t))
        self.file_format = dict(t.get("file_format") or {})
        self._show_format()
        script = t.get("sql_script") or {}
        self.sql_ddl.set(bool(script) and bool(script.get("ddl", True)))
        self.sql_dml.set(bool(script) and bool(script.get("dml", True)))
        self.sql_vars["dialect"].set(script.get("dialect") or DIALECTS[0])
        self.sql_vars["schema"].set(script.get("schema") or "")
        self.sql_vars["commit_every"].set(str(script.get("commit_every") or 1000))
        split = t.get("file_split") or {}
        by = split.get("by") or "single"
        self.split_label.set(SPLIT_LABELS.get(by, SPLIT_LABELS["single"]))
        self.split_value.set(str(split.get("size") or split.get("rows") or ""))
        self._split_changed()
        self.processes.set(str(t.get("generate_processes") or 1))
        self.load_after.set(bool(t.get("load_after")))

    def _selected_split(self) -> str:
        label = self.split_label.get()
        return next((k for k, text in SPLIT_LABELS.items() if text == label), "single")

    def _split_changed(self) -> None:
        by = self._selected_split()
        self.split_entry.state(["disabled" if by == "single" else "!disabled"])
        self.split_note.configure(text=SPLIT_NOTES[by])

    def _file_split(self) -> dict:
        by = self._selected_split()
        value = self.split_value.get().strip()
        if by == "single":
            return {}
        if by == "size":
            parse_size(value)
            return {"by": "size", "size": value}
        if not value.isdigit() or int(value) < 1:
            raise ConfigError("Rows per file must be a whole number, 1 or more")
        return {"by": "rows", "rows": int(value)}

    def _edit_target(self) -> None:
        if not self._apply(strict=True):
            return
        if self.app_state.adapter is None:
            show_error(self, "Target", "Connect to the source database first (Connect step).")
            return

        def closed() -> None:
            self.target_note.configure(text=describe_target(self.app_state.template))
            self.app._refresh_context()

        TargetWindow(self, self.app, closed)

    def _selected_method(self) -> str:
        label = self.method_label.get()
        return next((m for m, text in LOAD_METHOD_LABELS.items() if text == label), "insert")

    def _method_changed(self) -> None:
        method = self._selected_method()
        self.connections_entry.state(["!disabled" if method in ("parallel", "parallel_tables") else "disabled"])
        self.method_note.configure(text=LOAD_METHOD_NOTES[method])

    def _selected_on_error(self) -> str:
        label = self.on_error_label.get()
        return next((k for k, text in ON_ERROR_LABELS.items() if text == label), "limit")

    def _on_error_changed(self) -> None:
        choice = self._selected_on_error()
        self.limit_entry.state(["!disabled" if choice == "limit" else "disabled"])
        self.on_error_note.configure(text=ON_ERROR_NOTES[choice])

    def _show_format(self) -> None:
        try:
            fmt = FlatFileFormat.from_options(self.file_format)
        except TdgError as exc:
            self.format_note.configure(text=str(exc))
            return
        qualifier = fmt.qualifier or "none"
        self.format_note.configure(text=f"delimiter {DELIMITERS.get(fmt.real_delimiter, fmt.real_delimiter)}, "
                                        f"qualifier {qualifier}, .{fmt.extension}, {fmt.encoding}")

    def _edit_format(self) -> None:
        try:
            fmt = FlatFileFormat.from_options(self.file_format)
        except TdgError:
            fmt = FlatFileFormat()

        def chosen(new: FlatFileFormat) -> None:
            self.file_format = new.to_options()
            self._show_format()

        FormatDialog(self, fmt, chosen)

    def _new_seed(self) -> None:
        self.vars["seed"].set(str(secrets.randbelow(10 ** 9)))
        self.app.set_status("New seed: the next preview and run will produce different data")

    def _browse(self) -> None:
        path = filedialog.askdirectory(parent=self, initialdir=self.vars["output_dir"].get())
        if path:
            self.vars["output_dir"].set(path)

    def _clear_all(self) -> None:
        for t in self.app_state.template.get("tables", []):
            t.setdefault("clear", {"enabled": False, "scope": "all", "method": "auto"})["enabled"] = True
        self.mode.set("clear_and_insert")
        self.app.set_status("All tables will be cleared before load (scope/method on the Columns tabs)")

    def _apply(self, strict: bool) -> bool:
        t = self.app_state.template
        try:
            for k in INT_FIELDS:
                value = self.vars[k].get().strip()
                if not value.lstrip("-").isdigit():
                    name = "The limit of rejected rows" if k == "max_errors" else k.replace("_", " ")
                    raise ConfigError(f"{name} must be a whole number")
                t[k] = int(value)
            for k in DATE_FIELDS:
                value = self.vars[k].get().strip()
                if value:
                    date.fromisoformat(value)
                    t[k] = value
                elif k == "reference_date":
                    raise ConfigError("The reference date is required (it makes runs reproducible)")
                else:
                    t.pop(k, None)
            if not self.vars["country"].get():
                raise ConfigError("Choose a country")
            mapping = {}
            for part in self.vars["schema_map"].get().split(","):
                if part.strip():
                    src, sep, dst = part.partition("=")
                    if not sep:
                        raise ConfigError("Schema map: use FROM=TO")
                    mapping[src.strip()] = dst.strip()
            connections = self.connections.get().strip()
            if not connections.isdigit() or not 1 <= int(connections) <= MAX_PARALLEL_CONNECTIONS:
                raise ConfigError(f"Connections must be a whole number from 1 to {MAX_PARALLEL_CONNECTIONS}")
            commit_every = self.sql_vars["commit_every"].get().strip()
            if not commit_every.isdigit() or int(commit_every) < 1:
                raise ConfigError("SQL scripts: commit every must be a whole number, 1 or more")
            file_split = self._file_split()
            processes = self.processes.get().strip()
            if not processes.isdigit() or not 1 <= int(processes) <= MAX_PARALLEL_CONNECTIONS:
                raise ConfigError(f"Processes must be a whole number from 1 to {MAX_PARALLEL_CONNECTIONS}")
            if self.mode.get() == "file" and self.load_after.get() and self._selected_method() == "bulk":
                raise ConfigError("Loading the files after generating needs a standard or parallel load method; bulk "
                                  "files write loader scripts instead of loading")
        except (ValueError, ConfigError) as exc:
            if strict:
                show_error(self, "Settings", exc)
            return False
        t["country"] = self.vars["country"].get()
        t["dictionary_profile"] = self.vars["dictionary_profile"].get() or None
        t["schema_map"] = mapping
        t["load_mode"] = self.mode.get()
        t["load_method"] = self._selected_method()
        t["on_error"] = self._selected_on_error()
        t["parallel_connections"] = int(self.connections.get().strip())
        t["generate_processes"] = int(processes)
        t["load_after"] = self.load_after.get()
        if file_split:
            t["file_split"] = file_split
        else:
            t.pop("file_split", None)
        if self.file_format:
            t["file_format"] = dict(self.file_format)
        else:
            t.pop("file_format", None)
        if self.sql_ddl.get() or self.sql_dml.get():
            t["sql_script"] = {"dialect": self.sql_vars["dialect"].get(), "ddl": self.sql_ddl.get(),
                               "dml": self.sql_dml.get(), "schema": self.sql_vars["schema"].get().strip(),
                               "commit_every": int(self.sql_vars["commit_every"].get().strip())}
        else:
            t.pop("sql_script", None)
        self.app_state.output_dir = self.vars["output_dir"].get().strip() or None
        self.app.invalidate_from(5)
        return True

    def save(self) -> None:
        self._apply(strict=False)

    def can_leave(self) -> bool:
        if self.app_state.offline and self.mode.get() != "file":
            self.mode.set("file")
        if self.app_state.offline:
            self.load_after.set(False)
        wants_database = self.mode.get() != "file" or self.load_after.get()
        if wants_database and self.app_state.adapter is None:
            show_error(self, "Settings", "Loading a database needs a connection; choose File only with no load, or "
                                         "connect first.")
            return False
        return self._apply(strict=True)
