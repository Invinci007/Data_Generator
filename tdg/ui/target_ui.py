"""Settings > Target: read the structure from the job's connection and load into another schema, table or database."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..adapters import create_adapter
from ..connections import resolve_password
from ..engine.errors import ConfigError, TdgError
from ..engine.table_copy import COPY_DATABASES
from .theme import stripe
from .widgets import ERROR_FG, OK_FG, edit_cell, show_error
from .widgets import fit_window, scrolling_body

SAME_CONNECTION = "(this connection)"
IF_EXISTS_LABELS = {"stop": "Stop with an error", "append": "Add the rows to it", "clear": "Clear it, then add the rows"}


def describe(template: dict) -> str:
    """One line for the Settings screen."""
    target = template.get("target") or {}
    if not target:
        return "Off: rows go into the tables the structure is read from."
    where = target.get("connection") or "this connection"
    schema = target.get("schema") or "same schema"
    return f"On: {where}, {schema}; existing tables: {IF_EXISTS_LABELS.get(target.get('if_exists', 'stop'), '')}."


class TargetWindow(tk.Toplevel):
    def __init__(self, parent, app, on_close) -> None:
        super().__init__(parent)
        self.title("Target: where the rows are loaded")
        fit_window(self, 1040, 760)
        self.minsize(480, 320)
        self.app = app
        self.state_ = app.state
        self.on_close = on_close
        template = self.state_.template
        target = template.get("target") or {}
        self.enabled = tk.BooleanVar(value=bool(target))
        self.connection = tk.StringVar(value=target.get("connection") or SAME_CONNECTION)
        self.password = tk.StringVar()
        self.schema = tk.StringVar(value=target.get("schema") or "")
        self.if_exists = tk.StringVar(value=IF_EXISTS_LABELS.get(target.get("if_exists", "stop")))

        body = scrolling_body(self, padding=12)
        ttk.Checkbutton(body, text="Load into another schema, table or database (the structure is read from the job's "
                                   "connection)", variable=self.enabled).pack(anchor="w")
        ttk.Label(body, foreground="#64748b", wraplength=990, justify="left", text=(
            "Tables that do not exist on the target are created from the source structure when the run starts. The "
            "rows are generated, never copied from the source. Works from Oracle to Oracle and from SQL Server to SQL "
            "Server.")).pack(anchor="w", pady=(2, 8))

        form = ttk.LabelFrame(body, text="Target", padding=8)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="Connection").grid(row=0, column=0, sticky="w", padx=(0, 8))
        box = ttk.Combobox(form, textvariable=self.connection, state="readonly", values=self._connections())
        box.grid(row=0, column=1, sticky="ew")
        box.bind("<<ComboboxSelected>>", lambda e: self._connection_changed())
        ttk.Button(form, text="Connect", command=self.connect, style="Accent.TButton").grid(row=0, column=2, padx=(6, 0))
        ttk.Label(form, text="Password (not saved)").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.password, show="*").grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(form, text="Schema for all tables").grid(row=2, column=0, sticky="w")
        self.schema_box = ttk.Combobox(form, textvariable=self.schema)
        self.schema_box.grid(row=2, column=1, sticky="ew")
        self.schema_box.bind("<<ComboboxSelected>>", lambda e: self._fill())
        self.schema_box.bind("<FocusOut>", lambda e: self._fill())
        ttk.Label(form, text="If a target table exists").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Combobox(form, textvariable=self.if_exists, state="readonly", values=list(IF_EXISTS_LABELS.values())
                     ).grid(row=3, column=1, sticky="ew", pady=3)

        ttk.Label(body, text="Double-click a target schema or table to change it for one table.").pack(anchor="w",
                                                                                                        pady=(10, 2))
        grid = ttk.Frame(body)
        grid.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(grid, columns=("schema", "table", "state"), show="tree headings", height=7)
        for column, title, width in (("#0", "Source table", 340), ("schema", "Target schema", 200),
                                     ("table", "Target table", 260), ("state", "On the target", 150)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width)
        scroll = ttk.Scrollbar(grid, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", self._double_click)
        self.overrides: dict[str, dict] = {t["name"]: dict(t.get("target") or {}) for t in template.get("tables", [])}

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=8)
        ttk.Button(bar, text="Check target and show DDL", command=self.check).pack(side="left")
        ttk.Button(bar, text="Copy DDL", command=self.copy).pack(side="left", padx=6)
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="OK", command=self.ok, style="Accent.TButton").pack(side="right", padx=6)
        self.status = ttk.Label(body, text="", wraplength=990, justify="left")
        self.status.pack(anchor="w")
        self.ddl = tk.Text(body, font=("Consolas", 9), wrap="none", height=12)
        self.ddl.pack(fill="both", expand=True, pady=(6, 0))
        self._fill()
        self._load_schemas()

    # --- connection ------------------------------------------------------------------------------------

    def _source_type(self) -> str:
        return self.state_.profile.db_type if self.state_.profile else ""

    def _connections(self) -> list[str]:
        source = self._source_type()
        names = sorted(n for n, p in self.state_.profiles.items()
                       if p.db_type == source and n != (self.state_.profile.name if self.state_.profile else ""))
        return [SAME_CONNECTION] + names

    def _connection_changed(self) -> None:
        self._load_schemas()

    def _adapter(self):
        """The connection the target is on, or None when it is not connected yet."""
        name = self.connection.get()
        if name == SAME_CONNECTION:
            return self.state_.adapter
        adapter = self.state_.target_adapter
        return adapter if adapter is not None and adapter.profile.name == name else None

    def connect(self) -> None:
        name = self.connection.get()
        if name == SAME_CONNECTION:
            self._load_schemas()
            return
        profile = self.state_.profiles.get(name)
        if profile is None:
            return
        password = self.password.get()
        if not password:
            try:
                password = resolve_password(profile, prompt=False)
            except ConfigError as exc:
                self.status.configure(text=f"{exc}. Or type it in the Password field.", foreground=ERROR_FG)
                return
        copy = type(profile).from_dict(profile.name, profile.to_dict())
        copy.password = password
        old = self.state_.target_adapter

        def work():
            if old is not None:
                old.close()
            adapter = create_adapter(copy)
            adapter.connect()
            return adapter, adapter.server_version()

        def done(result):
            self.state_.target_adapter, version = result
            if self.winfo_exists():
                self.status.configure(text=f"Connected: {version}", foreground=OK_FG)
                self._load_schemas()

        def failed(exc, tb):
            self.state_.target_adapter = None
            if self.winfo_exists():
                self.status.configure(text="Connection failed. See the message for why and what to do.",
                                      foreground=ERROR_FG)
                show_error(self, "Target connection failed", exc, tb)

        self._run(f"Connecting to {name}", work, done, failed)

    def _load_schemas(self) -> None:
        adapter = self._adapter()
        if adapter is None:
            self.schema_box.configure(values=[])
            return

        def done(schemas):
            if self.winfo_exists():
                self.schema_box.configure(values=schemas)

        self._run("Reading schemas", adapter.list_schemas, done, lambda exc, tb: None)

    def _run(self, label, work, done, failed) -> None:
        if not self.app.worker.run(label, work, done, failed):
            self.status.configure(text="Another task is running; try again in a moment.", foreground=ERROR_FG)

    # --- tables ------------------------------------------------------------------------------------------

    def _fill(self, states: dict[str, str] | None = None) -> None:
        self.tree.delete(*self.tree.get_children())
        default = self.schema.get().strip()
        for name, override in self.overrides.items():
            schema, _, table = name.rpartition(".")
            self.tree.insert("", "end", iid=name, text=name, values=(
                override.get("schema") or default or schema, override.get("table") or table,
                (states or {}).get(name.upper(), "")))
        stripe(self.tree)

    def _double_click(self, event) -> None:
        item, column = self.tree.identify_row(event.y), self.tree.identify_column(event.x)
        key = {"#1": "schema", "#2": "table"}.get(column)
        if not item or key is None:
            return

        def commit(value: str) -> None:
            value = value.strip()
            if value:
                self.overrides[item][key] = value
            else:
                self.overrides[item].pop(key, None)
            self._fill()

        edit_cell(self.tree, item, key, commit)

    # --- saving and checking -----------------------------------------------------------------------------

    def _apply(self) -> None:
        template = self.state_.template
        if not self.enabled.get():
            template.pop("target", None)
            for t in template.get("tables", []):
                t.pop("target", None)
            return
        name = self.connection.get()
        wanted = next((k for k, text in IF_EXISTS_LABELS.items() if text == self.if_exists.get()), "stop")
        template["target"] = {"connection": None if name == SAME_CONNECTION else name,
                              "schema": self.schema.get().strip(), "if_exists": wanted}
        for t in template.get("tables", []):
            override = {k: v for k, v in self.overrides.get(t["name"], {}).items() if v}
            if override:
                t["target"] = override
            else:
                t.pop("target", None)

    def ok(self) -> None:
        self._apply()
        self.app.invalidate_from(5)
        self.on_close()
        self.destroy()

    def copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.ddl.get("1.0", "end-1c"))
        self.status.configure(text="DDL copied to the clipboard.", foreground=OK_FG)

    def check(self) -> None:
        from ..loader import Loader
        from .screens.preview import build_job_env

        if not self.enabled.get():
            self.status.configure(text="Tick the box at the top first.", foreground=ERROR_FG)
            return
        if self.state_.adapter is None:
            self.status.configure(text="Test the connection on the Connect step first.", foreground=ERROR_FG)
            return
        if self._source_type() not in COPY_DATABASES:
            self.status.configure(text="A different target works from Oracle to Oracle and from SQL Server to SQL "
                                       "Server.", foreground=ERROR_FG)
            return
        self._apply()
        state = self.state_
        try:
            job, env = build_job_env(state)
        except TdgError as exc:
            self.status.configure(text=str(exc), foreground=ERROR_FG)
            show_error(self, "Check target", exc)
            return

        def work():
            loader = Loader(job, state.adapter, env, state.base_dir, confirm_clear=True,
                            target_adapter=state.target_for_job())
            issues = loader.check_target()
            return issues, loader.target_exists, loader.target_ddl()

        def done(result):
            if not self.winfo_exists():
                return
            issues, exists, ddl = result
            self._fill({k: "exists" if v else "will be created" for k, v in exists.items()})
            self.ddl.delete("1.0", "end")
            self.ddl.insert("1.0", ddl or "-- Nothing to create: every target table exists.\n")
            errors = [str(i) for i in issues if i.is_error]
            warnings = [str(i) for i in issues if not i.is_error]
            self.status.configure(text="\n".join(errors or warnings or ["The target is ready."]),
                                  foreground=ERROR_FG if errors else OK_FG)
            if errors:
                show_error(self, "Check target", "\n".join(errors))

        def failed(exc, tb):
            if self.winfo_exists():
                show_error(self, "Check target", exc, tb)

        self._run("Checking the target", work, done, failed)
