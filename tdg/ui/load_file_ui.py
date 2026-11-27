"""File > Load existing file: insert the rows of a flat file into a table on the connection of the Connect step."""
from __future__ import annotations

import logging
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from ..engine.errors import ConfigError
from ..engine.file_source import match_columns
from ..engine.flatfile import FlatFileFormat, file_columns, read_rows
from ..engine.job import MAX_PARALLEL_CONNECTIONS
from ..loader import existing_file_job
from .defaults import load_defaults
from .flatfile_ui import FILE_TYPES, FormatDialog
from .job_manager import RunningJob
from .run_jobs import FileLoadInputs, confirm_with_dialogs, existing_file_work, run_inputs
from .profile_ui import ProfileWindow, run_profile_note
from .row_limit_ui import RowLimitWindow, describe_limit
from .screens.settings import LOAD_METHOD_LABELS, ON_ERROR_LABELS, ON_ERROR_NOTES
from .theme import stripe
from .widgets import ERROR_FG, OK_FG, StatRow, fit_window, scrolling_body, show_error

log = logging.getLogger("tdg")

SKIP = "(do not load)"
METHODS = {k: v for k, v in LOAD_METHOD_LABELS.items() if k != "bulk"}  # bulk files write scripts instead of loading


class LoadFileWindow(tk.Toplevel):
    def __init__(self, parent, app) -> None:
        super().__init__(parent)
        self.app = app
        self.title("Load existing file")
        fit_window(self, 1000, 820)
        self.minsize(480, 320)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.adapter = app.state.adapter
        self.files: list[Path] = []
        self.fmt = FlatFileFormat()
        self.mapping: dict[str, str] = {}
        self.table_columns: list[str] = []
        self.job = None  # the RunningJob this window started last
        self.report = None
        defaults = load_defaults(app.state.base_dir)

        body = scrolling_body(self, padding=10)
        self.status = ttk.Label(body, wraplength=940, justify="left")
        self.status.pack(anchor="w", pady=(0, 6))

        source = ttk.LabelFrame(body, text="1. File", padding=8)
        source.pack(fill="x")
        source.columnconfigure(1, weight=1)
        ttk.Button(source, text="Browse...", command=self._browse).grid(row=0, column=0)
        self.files_note = ttk.Label(source, text="Choose one file, or all the parts of a split file.", wraplength=620,
                                    justify="left")
        self.files_note.grid(row=0, column=1, sticky="w", padx=8)
        ttk.Button(source, text="File format...", command=self._edit_format).grid(row=0, column=2)

        target = ttk.LabelFrame(body, text="2. Table", padding=8)
        target.pack(fill="x", pady=8)
        target.columnconfigure(1, weight=1)
        name = self.adapter.profile.name if self.adapter is not None else "not connected"
        ttk.Label(target, text="Connection").grid(row=0, column=0, sticky="w")
        ttk.Label(target, text=name).grid(row=0, column=1, sticky="w", padx=4)
        self.schema = tk.StringVar()
        self.table = tk.StringVar()
        ttk.Label(target, text="Schema").grid(row=1, column=0, sticky="w")
        self.schema_box = ttk.Combobox(target, textvariable=self.schema, state="readonly")
        self.schema_box.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        self.schema_box.bind("<<ComboboxSelected>>", lambda e: self._load_tables())
        ttk.Label(target, text="Table").grid(row=2, column=0, sticky="w")
        self.table_box = ttk.Combobox(target, textvariable=self.table)
        self.table_box.grid(row=2, column=1, sticky="ew", padx=4, pady=2)

        columns = ttk.LabelFrame(body, text="3. Columns", padding=8)
        columns.pack(fill="x")
        bar = ttk.Frame(columns)
        bar.pack(fill="x")
        ttk.Button(bar, text="Match columns", command=self.match).pack(side="left")
        self.match_note = ttk.Label(bar, text="Matches by name, or by position when the file has no header.")
        self.match_note.pack(side="left", padx=8)
        self.tree = ttk.Treeview(columns, columns=("file", "sample", "table"), show="headings", height=8,
                                 selectmode="browse")
        for c, text, width in (("file", "File column", 240), ("sample", "First value", 300), ("table", "Loads into", 240)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=width)
        self.tree.pack(fill="x", pady=6)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._selected())
        change = ttk.Frame(columns)
        change.pack(fill="x")
        ttk.Label(change, text="Selected file column loads into").pack(side="left")
        self.choice = tk.StringVar()
        self.choice_box = ttk.Combobox(change, textvariable=self.choice, state="readonly", width=34)
        self.choice_box.pack(side="left", padx=4)
        self.choice_box.bind("<<ComboboxSelected>>", lambda e: self._choose())

        options = ttk.LabelFrame(body, text="4. How to load", padding=8)
        options.pack(fill="x", pady=8)
        first = ttk.Frame(options)
        first.pack(anchor="w")
        ttk.Label(first, text="On error").pack(side="left")
        self.on_error = tk.StringVar(value=ON_ERROR_LABELS[defaults["on_error"]])
        on_error = ttk.Combobox(first, textvariable=self.on_error, values=list(ON_ERROR_LABELS.values()),
                                state="readonly", width=46)
        on_error.pack(side="left", padx=4)
        on_error.bind("<<ComboboxSelected>>", lambda e: self._on_error_changed())
        ttk.Label(first, text="Limit").pack(side="left", padx=(8, 0))
        self.limit = tk.StringVar(value=str(defaults["max_errors"]))
        self.limit_entry = ttk.Entry(first, textvariable=self.limit, width=10)
        self.limit_entry.pack(side="left", padx=4)
        self.on_error_note = ttk.Label(options, foreground="#57606a", wraplength=900, justify="left")
        self.on_error_note.pack(anchor="w")
        second = ttk.Frame(options)
        second.pack(anchor="w", pady=(6, 0))
        ttk.Label(second, text="Load method").pack(side="left")
        self.method = tk.StringVar(value=METHODS.get(defaults["load_method"], METHODS["insert"]))
        ttk.Combobox(second, textvariable=self.method, values=list(METHODS.values()), state="readonly",
                     width=46).pack(side="left", padx=4)
        ttk.Label(second, text="Connections").pack(side="left", padx=(8, 0))
        self.connections = tk.StringVar(value=str(defaults["parallel_connections"]))
        ttk.Entry(second, textvariable=self.connections, width=5).pack(side="left", padx=4)
        third = ttk.Frame(options)
        third.pack(anchor="w", pady=(6, 0))
        ttk.Label(third, text="Batch size").pack(side="left")
        self.batch = tk.StringVar(value=str(defaults["batch_size"]))
        ttk.Entry(third, textvariable=self.batch, width=10).pack(side="left", padx=4)
        ttk.Label(third, text="Commit every N batches").pack(side="left", padx=(8, 0))
        self.commit = tk.StringVar(value=str(defaults["commit_interval"]))
        ttk.Entry(third, textvariable=self.commit, width=6).pack(side="left", padx=4)
        limit = ttk.Frame(options)
        limit.pack(anchor="w", pady=(6, 0))
        ttk.Label(limit, text="Row limit").pack(side="left")
        self.limit_note = ttk.Label(limit, text=describe_limit(app.state.base_dir))
        self.limit_note.pack(side="left", padx=4)
        ttk.Button(limit, text="Change...", command=self._change_limit).pack(side="left", padx=4)
        self.clear = tk.BooleanVar()
        ttk.Checkbutton(options, text="Clear the table first (asks you to type CLEAR)", variable=self.clear).pack(
            anchor="w", pady=(6, 0))

        actions = ttk.Frame(body)
        actions.pack(fill="x")
        self.load_btn = ttk.Button(actions, text="Load", command=self.start, style="Accent.TButton")
        self.load_btn.pack(side="left")
        self.cancel_btn = ttk.Button(actions, text="Cancel", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=6)
        self.profile_btn = ttk.Button(actions, text="Data profile...", command=self._profile, state="disabled")
        self.profile_btn.pack(side="left")
        self.report_btn = ttk.Button(actions, text="Open Report step", command=self._open_report, state="disabled")
        self.report_btn.pack(side="left", padx=6)
        self.tiles = StatRow(body, {"rows": "Rows inserted", "rejected": "Rejected", "rate": "Rows per second",
                                    "elapsed": "Elapsed"})
        self.tiles.pack(fill="x", pady=8)
        self.result = tk.Text(body, height=7, wrap="word", font=("Segoe UI", 9), state="disabled")
        self.result.pack(fill="x")

        self._on_error_changed()
        self.after(500, self._poll)
        if self.adapter is None or self.adapter.db_type == "flatfile":
            self.say("Connect to a database on the Connect step first, then open this window again.", error=True)
            self.load_btn.state(["disabled"])
        else:
            self.say("Rows are added to the table. Passwords and the connection come from the Connect step.")
            self._load_schemas()

    # --- helpers -------------------------------------------------------------------------------------------------

    def say(self, text: str, error: bool = False, good: bool = False) -> None:
        self.status.configure(text=text, foreground=ERROR_FG if error else (OK_FG if good else ""))

    def _run(self, label: str, work, done, failed=None) -> None:
        def on_error(exc, tb):
            if self.winfo_exists():
                self.say(f"{label}: failed.", error=True)
                if failed:
                    failed(exc, tb)
                else:
                    show_error(self, label, exc, tb)

        def on_done(result):
            if self.winfo_exists():
                done(result)

        if not self.app.worker.run(label, work, on_done, on_error):
            self.say("Another task is running; try again in a moment.", error=True)

    def _selected_key(self, variable: tk.StringVar, labels: dict[str, str], default: str) -> str:
        return next((k for k, text in labels.items() if text == variable.get()), default)

    def _change_limit(self) -> None:
        base_dir = self.app.state.base_dir
        RowLimitWindow(self, base_dir, lambda: self.limit_note.configure(text=describe_limit(base_dir)))

    def _on_error_changed(self) -> None:
        choice = self._selected_key(self.on_error, ON_ERROR_LABELS, "limit")
        self.limit_entry.state(["!disabled" if choice == "limit" else "disabled"])
        self.on_error_note.configure(text=ON_ERROR_NOTES[choice])

    # --- file and table ------------------------------------------------------------------------------------------

    def _browse(self) -> None:
        paths = filedialog.askopenfilenames(parent=self, filetypes=FILE_TYPES)
        if paths:
            self.files = sorted(Path(p) for p in paths)
            more = f" and {len(self.files) - 1} more, loaded in name order" if len(self.files) > 1 else ""
            self.files_note.configure(text=f"{self.files[0]}{more}")
            self._columns_stale()

    def _edit_format(self) -> None:
        def chosen(fmt: FlatFileFormat) -> None:
            self.fmt = fmt
            self._columns_stale()

        FormatDialog(self, self.fmt, chosen, sample=str(self.files[0]) if self.files else "")

    def _load_schemas(self) -> None:
        adapter = self.adapter

        def done(result):
            schemas, current = result
            self.schema_box.configure(values=schemas)
            self.schema.set(current if current in schemas else (schemas[0] if schemas else ""))
            self._load_tables()

        self._run("Listing schemas", lambda: (adapter.list_schemas(), adapter.current_schema()), done)

    def _load_tables(self) -> None:
        adapter, schema = self.adapter, self.schema.get()
        self._run("Listing tables", lambda: adapter.list_tables(schema),
                  lambda rows: self.table_box.configure(values=[t for _, t, _ in rows]))
        self._columns_stale()

    def _full_table(self) -> str:
        table, schema = self.table.get().strip(), self.schema.get()
        return f"{schema}.{table}" if schema and "." not in table else table

    def _columns_stale(self) -> None:
        self.mapping, self.table_columns = {}, []
        self.tree.delete(*self.tree.get_children())
        self.match_note.configure(text="Press Match columns.", foreground="")

    # --- columns -------------------------------------------------------------------------------------------------

    def match(self) -> None:
        if self.adapter is None:
            return
        if not self.files:
            self.say("Choose a file first.", error=True)
            return
        if not self.table.get().strip():
            self.say("Choose a table first.", error=True)
            return
        path, fmt, adapter, table = self.files[0], self.fmt, self.adapter, self._full_table()

        def work():
            if not path.exists():
                raise ConfigError(f"File not found: {path}")
            names = file_columns(path, fmt)
            if not names:
                raise ConfigError(f"{path} is empty, so its columns are not known")
            sample = next(read_rows(path, fmt, len(names)), [None] * len(names))
            spec = adapter.get_table_spec(table)
            return names, sample, spec

        self._run("Reading the columns", work, self._show_columns)

    def _show_columns(self, result) -> None:
        names, sample, spec = result
        self.table_columns = [c.name for c in spec.columns]
        self.mapping = match_columns(names, self.table_columns, self.fmt.header)
        self.tree.delete(*self.tree.get_children())
        for name, value in zip(names, sample):
            self.tree.insert("", "end", iid=name, values=(name, "" if value is None else value,
                                                          self.mapping[name] or SKIP))
        stripe(self.tree)
        self.choice_box.configure(values=[SKIP] + self.table_columns)
        self._note_matches()

    def _note_matches(self) -> None:
        chosen = {t for t in self.mapping.values() if t}
        left = [c for c in self.table_columns if c not in chosen]
        text = f"{len(chosen)} of {len(self.mapping)} file columns will load."
        if left:
            text += f" Table columns with no file column: {', '.join(left[:8])}" + (" ..." if len(left) > 8 else "")
        self.match_note.configure(text=text)

    def _selected(self) -> None:
        selection = self.tree.selection()
        if selection:
            self.choice.set(self.mapping.get(selection[0]) or SKIP)

    def _choose(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        value = self.choice.get()
        self.mapping[selection[0]] = "" if value == SKIP else value
        self.tree.set(selection[0], "table", value)
        self._note_matches()

    # --- load ----------------------------------------------------------------------------------------------------

    def _settings(self) -> dict:
        numbers = {}
        for key, variable, label, low in (("batch_size", self.batch, "Batch size", 1),
                                          ("commit_interval", self.commit, "Commit every N batches", 1),
                                          ("max_errors", self.limit, "The limit of rejected rows", 0),
                                          ("parallel_connections", self.connections, "Connections", 1)):
            text = variable.get().strip()
            if not text.isdigit() or int(text) < low:
                raise ConfigError(f"{label} must be a whole number, {low} or more")
            numbers[key] = int(text)
        if numbers["parallel_connections"] > MAX_PARALLEL_CONNECTIONS:
            raise ConfigError(f"Connections must be a whole number from 1 to {MAX_PARALLEL_CONNECTIONS}")
        numbers["on_error"] = self._selected_key(self.on_error, ON_ERROR_LABELS, "limit")
        numbers["load_method"] = self._selected_key(self.method, METHODS, "insert")
        return numbers

    def start(self) -> None:
        if self.adapter is None:
            return
        if not self.mapping:
            self.say("Press Match columns first, and check how the columns load.", error=True)
            return
        try:
            settings = self._settings()
            job = existing_file_job(self._full_table(), clear=self.clear.get(), **settings)
        except ConfigError as exc:
            show_error(self, "Load existing file", exc)
            return
        state = self.app.state
        try:
            repository = self.app.repo_session.prepare(prompt=True)  # may ask for the repository password
        except Exception as exc:  # the repository is optional
            repository = None
            log.warning("Repository not used: %s", exc)
        inputs = run_inputs(state, f"Load {self.files[0].name}", job, repository, confirm_with_dialogs(self))
        load = FileLoadInputs(self._full_table(), list(self.files), self.fmt, dict(self.mapping), settings,
                              self.clear.get())
        running = RunningJob(inputs.name, "Load file", existing_file_work(inputs, load))
        running.on_finished.append(self._finished)
        self.app.submit_job(running)
        self.job = running
        self.report = None
        self.tiles.clear()
        self._show_result("")
        self.profile_btn.state(["disabled"])
        self.report_btn.state(["disabled"])
        waiting = running.status == "waiting"
        self.say(f"Job #{running.number} {'is waiting for a free place' if waiting else 'started'}. You can close this "
                 f"window or set up other work; the Jobs panel shows its progress.")

    def _poll(self) -> None:
        if not self.winfo_exists():
            return
        job = self.job
        if job is not None and job.active:
            _, inserted, rejected = job.figures()
            spent = max(job.elapsed, 0.001)
            self.tiles.display("rows", f"{inserted:,}", "good")
            self.tiles.display("rejected", f"{rejected:,}", "bad" if rejected else "")
            self.tiles.display("rate", f"{inserted / spent:,.0f}")
            self.tiles.display("elapsed", f"{spent:,.1f}s")
            self.say(f"Job #{job.number}: {job.status_text()}...")
        self.cancel_btn.state(["!disabled" if job is not None and job.active else "disabled"])
        self.after(500, self._poll)

    def _cancel(self) -> None:
        if self.job is not None and self.job.active:
            self.app.jobs.cancel(self.job)

    def _show_result(self, text: str) -> None:
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text)
        self.result.configure(state="disabled")

    def _finished(self, job) -> None:
        """UI thread, when the job ends. The application has already made it the Report step's run."""
        if job.error is not None:
            show_error(self if self.winfo_exists() else self.app.root, f"Job #{job.number} {job.name} failed",
                       job.error, job.details, record=False)
            if self.winfo_exists():
                self.say("The load did not finish.", error=True)
            return
        report = job.report
        if not self.winfo_exists():
            if report is not None and report.status == "failed":
                show_error(self.app.root, f"Job #{job.number} {job.name} failed", report.message)
            return
        if report is None or not report.tables:
            self.say(job.message or f"Job #{job.number}: {job.status}.")
            return
        shown = True
        self.report = report
        table = next(iter(report.tables.values()))
        good = report.status == "done"
        self.say(f"Load {report.status} in {report.elapsed:,.1f}s: {table.inserted:,} rows inserted into "
                 f"{table.physical}, {table.rejected:,} rejected.", error=not good, good=good)
        self.tiles.display("rows", f"{table.inserted:,}", "good")
        self.tiles.display("rejected", f"{table.rejected:,}", "bad" if table.rejected else "")
        self.tiles.display("elapsed", f"{report.elapsed:,.1f}s")
        lines = [str(i) for i in report.issues]
        if table.reject_file:
            lines.append(f"Reject file: {table.reject_file}")
        if report.log_file:
            lines.append(f"Log: {report.log_file}")
        self._show_result("\n".join(lines))
        self.profile_btn.state(["!disabled" if report.profiles else "disabled"])
        self.report_btn.state(["!disabled" if shown else "disabled"])
        if report.status == "failed":
            show_error(self, "Load failed", report.message or "The load did not finish; see the log.")

    def _profile(self) -> None:
        if self.report is not None and self.report.profiles:
            ProfileWindow(self, self.report.profiles, run_profile_note(self.report))

    def _open_report(self) -> None:
        if self.job is not None:
            self.app.show_report(self.job)
        self.app.root.lift()

    def close(self) -> None:
        if self.job is not None and self.job.active:
            self.app.set_status(f"Job #{self.job.number} goes on loading; the Jobs panel shows it")
        self.destroy()
