"""Step 2: choose or create a connection profile and test it. Passwords are never saved."""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from ...adapters import create_adapter
from ...adapters.base import ConnectionProfile
from ...connections import resolve_password, save_profiles
from ...engine.errors import ConfigError, TdgError
from ...engine.flatfile import FlatFileFormat
from ..flatfile_ui import FormatDialog
from ..widgets import ERROR_FG, OK_FG, LabeledEntries, show_error
from .base import Screen

DB_TYPES = {"oracle": "Oracle", "db2": "IBM Db2 (LUW)", "sqlserver": "SQL Server", "odbc": "ODBC data source",
            "flatfile": "Flat files"}
DEFAULT_PORTS = {"oracle": 1521, "db2": 50000, "sqlserver": 1433}
FIELD_LABELS = {  # database type -> (host label, database label)
    "oracle": ("Host", "Service name"), "db2": ("Host", "Database"), "sqlserver": ("Host", "Database"),
    "odbc": ("Connection string instead of a DSN (no password)", "ODBC data source name (DSN)"),
    "flatfile": ("Output folder (empty = same folder)", "Folder with the files")}
DISABLED_FIELDS = {"odbc": ("port",), "flatfile": ("port", "user", "password")}
DEFAULT_OPTIONS = {"oracle": {"mode": "auto"}, "db2": {"ssl": False},
                   "sqlserver": {"encrypt": True, "trust_server_certificate": False}, "odbc": {},
                   "flatfile": FlatFileFormat().to_options()}
NEW = "<new profile>"


class ConnectScreen(Screen):
    def build(self) -> None:
        self.vars = {k: tk.StringVar() for k in ("profile", "name", "db_type", "host", "port", "database", "user",
                                                 "password", "options")}
        self.production = tk.BooleanVar()
        top = ttk.Frame(self)
        top.pack(fill="both", expand=True)
        form = LabeledEntries(top)
        form.pack(side="left", anchor="n")
        self._build_schema_panel(top)
        self.profile_box = form.add("Saved profile", self.vars["profile"], choices=[])
        self.profile_box.bind("<<ComboboxSelected>>", lambda e: self._load_profile())
        form.add("Profile name", self.vars["name"])
        type_box = form.add("Database type", self.vars["db_type"], choices=list(DB_TYPES))
        type_box.bind("<<ComboboxSelected>>", lambda e: self._type_changed())
        self.form = form
        self.field_rows = {}
        for key, label, kwargs in (("host", "Host", {}), ("port", "Port", {"width": 10}),
                                   ("database", "Service name / database", {}), ("user", "User", {}),
                                   ("password", "Password (not saved)", {"show": "*"})):
            self.field_rows[key] = form.row
            form.add(label, self.vars[key], **kwargs)
        self.file_bar = ttk.Frame(form)
        self.file_bar.grid(row=form.row, column=1, sticky="w", pady=2)
        self.file_bar_row = form.row
        form.row += 1
        ttk.Button(self.file_bar, text="Choose folder...", command=lambda: self._choose_folder("database")
                   ).pack(side="left")
        ttk.Button(self.file_bar, text="Output folder...", command=lambda: self._choose_folder("host")
                   ).pack(side="left", padx=6)
        ttk.Button(self.file_bar, text="File format...", command=self._edit_format).pack(side="left")
        form.add("Driver / file options (JSON)", self.vars["options"], width=60)
        form.add_check("Production (blocked unless config/policy.json allows it)", self.production)

        buttons = ttk.Frame(form)
        buttons.grid(row=form.row, column=0, columnspan=2, sticky="w", pady=10)
        form.row += 1
        ttk.Button(buttons, text="Test connection", command=self.test, style="Accent.TButton").pack(side="left")
        ttk.Button(buttons, text="Save profile", command=self.save_profile).pack(side="left", padx=6)
        ttk.Button(buttons, text="Work offline", command=self.offline).pack(side="left", padx=(24, 0))
        shared = ttk.Frame(form)
        shared.grid(row=form.row, column=0, columnspan=2, sticky="w")
        form.row += 1
        ttk.Label(shared, text="Shared profiles (repository):").pack(side="left")
        ttk.Button(shared, text="Load", command=self.load_shared).pack(side="left", padx=4)
        ttk.Button(shared, text="Publish this profile", command=self.publish).pack(side="left")
        self.result = ttk.Label(self, text="", wraplength=760, justify="left")
        self.result.pack(anchor="w")
        ttk.Label(self, foreground="#57606a", wraplength=760, justify="left", text=(
            "Password: leave empty to use TDG_PASSWORD_<PROFILE> or the OS keyring. Oracle options: "
            '{"mode": "auto" | "thin" | "thick", "lib_dir": "...", "tcps": true}.  Db2: {"ssl": true}.  '
            'SQL Server: {"odbc_driver": "...", "encrypt": true, "trust_server_certificate": true, '
            '"trusted_connection": true, "identity_insert": true}. ODBC: uses a data source from the Windows ODBC '
            'Data Sources tool, with {"schema": "..."} if needed. Flat files: each file in the folder is a table; '
            'use File format... for the delimiter, text qualifier and the rest.')).pack(anchor="w", pady=(12, 0))
        self.vars["db_type"].set("oracle")
        self._type_changed()

    # --- schema list (shown after a successful Test connection) ---------------------------------

    def _build_schema_panel(self, parent) -> None:
        box = ttk.LabelFrame(parent, text="Schemas on this database", padding=8)
        box.pack(side="left", fill="both", expand=True, padx=(24, 0))
        bar = ttk.Frame(box)
        bar.pack(fill="x")
        ttk.Label(bar, text="Filter").pack(side="left")
        self.schema_filter = tk.StringVar()
        self.schema_filter.trace_add("write", lambda *a: self._fill_schemas())
        ttk.Entry(bar, textvariable=self.schema_filter, width=24).pack(side="left", padx=4)
        self.schema_count = ttk.Label(bar, text="")
        self.schema_count.pack(side="right")
        frame = ttk.Frame(box)
        frame.pack(fill="both", expand=True, pady=6)
        self.schema_list = tk.Listbox(frame, height=14, exportselection=False, activestyle="dotbox")
        scroll = ttk.Scrollbar(frame, command=self.schema_list.yview)
        self.schema_list.configure(yscrollcommand=scroll.set)
        self.schema_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.schema_list.bind("<<ListboxSelect>>", lambda e: self._schema_picked())
        self.schema_list.bind("<Double-1>", lambda e: (self._schema_picked(), self.app.next()))
        self.schema_note = ttk.Label(box, text="Test the connection to list the schemas.", foreground="#57606a",
                                     wraplength=380, justify="left")
        self.schema_note.pack(anchor="w")

    def _fill_schemas(self) -> None:
        schemas = self.app_state.schemas or []
        wanted = self.schema_filter.get().strip().upper()
        shown = [s for s in schemas if wanted in s.upper()]
        self.schema_list.delete(0, "end")
        for s in shown:
            self.schema_list.insert("end", s)
        self.schema_count.configure(text=f"{len(shown)} of {len(schemas)}" if schemas else "")
        if self.app_state.schema in shown:
            i = shown.index(self.app_state.schema)
            self.schema_list.selection_set(i)
            self.schema_list.see(i)

    def _schema_picked(self) -> None:
        sel = self.schema_list.curselection()
        if not sel:
            return
        self.app_state.schema = self.schema_list.get(sel[0])
        self.schema_note.configure(text=f"Selected: {self.app_state.schema}. The Tables step opens this schema "
                                        f"(double-click to go there now).")

    def on_show(self) -> None:
        names = sorted(self.app_state.profiles)
        self.profile_box.configure(values=[NEW] + names)
        if not self.vars["profile"].get():
            wanted = self.app_state.template.get("connection_profile") or self.app_state.ui.get("last_profile")
            self.vars["profile"].set(wanted if wanted in names else NEW)
            self._load_profile()

    def _type_changed(self) -> None:
        db = self.vars["db_type"].get()
        port = self.vars["port"].get()
        if not port or port.isdigit() and int(port) in DEFAULT_PORTS.values():
            self.vars["port"].set(str(DEFAULT_PORTS.get(db, "")))
        try:
            current = json.loads(self.vars["options"].get() or "{}")
        except ValueError:
            current = {}
        if not current or current in DEFAULT_OPTIONS.values():
            self.vars["options"].set(json.dumps(DEFAULT_OPTIONS[db]))
        self._show_fields()

    def _show_fields(self) -> None:
        """Host and database mean something else for ODBC and flat files; some fields do not apply."""
        db = self.vars["db_type"].get()
        host, database = FIELD_LABELS.get(db, FIELD_LABELS["oracle"])
        for key, text in (("host", host), ("database", database)):
            self.form.grid_slaves(row=self.field_rows[key], column=0)[0].configure(text=text)
        off = DISABLED_FIELDS.get(db, ())
        for key, row in self.field_rows.items():
            self.form.grid_slaves(row=row, column=1)[0].state(["disabled" if key in off else "!disabled"])
        if db == "flatfile":
            self.file_bar.grid()
        else:
            self.file_bar.grid_remove()

    def _choose_folder(self, key: str) -> None:
        path = filedialog.askdirectory(parent=self, initialdir=self.vars[key].get() or None)
        if path:
            self.vars[key].set(path)

    def _edit_format(self) -> None:
        try:
            options = json.loads(self.vars["options"].get() or "{}")
            fmt = FlatFileFormat.from_options(options)
        except (ValueError, TdgError) as exc:
            show_error(self, "File format", exc)
            return
        FormatDialog(self, fmt, lambda new: self.vars["options"].set(json.dumps({**options, **new.to_options()})))

    def _load_profile(self) -> None:
        name = self.vars["profile"].get()
        p = self.app_state.profiles.get(name)
        if p is None:
            return
        self.vars["name"].set(p.name)
        self.vars["db_type"].set(p.db_type)
        self.vars["host"].set(p.host)
        self.vars["port"].set(str(p.port or DEFAULT_PORTS.get(p.db_type, "")))
        self.vars["database"].set(p.database)
        self.vars["user"].set(p.user)
        self.vars["password"].set("")
        self.vars["options"].set(json.dumps(p.options))
        self.production.set(p.production)
        self._show_fields()

    def _profile_from_form(self) -> ConnectionProfile:
        name = self.vars["name"].get().strip()
        if not name:
            raise ConfigError("Give the profile a name")
        try:
            options = json.loads(self.vars["options"].get() or "{}")
        except ValueError as exc:
            raise ConfigError(f"Driver options must be JSON: {exc}") from exc
        port = self.vars["port"].get().strip()
        if port and not port.isdigit():
            raise ConfigError("Port must be a number")
        return ConnectionProfile(name=name, db_type=self.vars["db_type"].get(), host=self.vars["host"].get().strip(),
                                 port=int(port) if port else None, database=self.vars["database"].get().strip(),
                                 user=self.vars["user"].get().strip(), production=self.production.get(),
                                 options=options)

    def save_profile(self) -> None:
        try:
            profile = self._profile_from_form()
        except ConfigError as exc:
            show_error(self, "Profile", exc)
            return
        self.app_state.profiles[profile.name] = profile
        try:
            save_profiles(self.app_state.connections_file, self.app_state.profiles)
        except OSError as exc:
            show_error(self, "Cannot save profile", exc)
            return
        self.profile_box.configure(values=[NEW] + sorted(self.app_state.profiles))
        self.vars["profile"].set(profile.name)
        self.app.set_status(f"Saved profile {profile.name} (without password)")

    def test(self) -> None:
        try:
            profile = self._profile_from_form()
        except ConfigError as exc:
            show_error(self, "Profile", exc)
            return
        profile.password = self.vars["password"].get()
        if not profile.password:
            try:
                profile.password = resolve_password(profile, prompt=False)
            except ConfigError as exc:
                show_error(self, "Password", str(exc) + "\n\nOr type it in the Password field.")
                return
        old = self.app_state.adapter

        def work():
            if old is not None:
                try:
                    old.close()
                except Exception:
                    pass
            adapter = create_adapter(profile)
            adapter.connect()
            version = adapter.server_version()
            try:  # listing schemas must not turn a good connection into a failure
                schemas, current, schema_error = adapter.list_schemas(), adapter.current_schema(), ""
            except Exception as exc:
                schemas, current, schema_error = [], None, adapter.error_text(exc)
            return adapter, version, schemas, current, schema_error

        def done(result) -> None:
            adapter, version, schemas, current, schema_error = result
            self.app_state.adapter, self.app_state.profile, self.app_state.offline = adapter, profile, False
            self.app_state.template["connection_profile"] = profile.name
            self.app_state.specs = {}
            self.app_state.schemas = schemas
            if self.app_state.schema not in schemas:
                self.app_state.schema = current if current in schemas else (schemas[0] if schemas else None)
            self.result.configure(text=f"Connected: {version}", foreground=OK_FG)
            self.schema_filter.set("")
            self._fill_schemas()
            if schema_error:
                self.schema_note.configure(text=f"Could not list schemas: {schema_error}", foreground=ERROR_FG)
            else:
                self.schema_note.configure(
                    text=f"{len(schemas)} schema(s). Your login schema is {current}. Select the schema to work in; "
                         f"the Tables step opens it (double-click to go there now).", foreground="#57606a")
            self.app.invalidate_from(2)

        def failed(exc, tb) -> None:
            self.app_state.adapter = None
            self.result.configure(text="Connection failed. See the message for why and what to do.",
                                  foreground=ERROR_FG)
            show_error(self, "Connection failed", exc, tb)

        self.app.worker.run(f"Connecting to {profile.name}", work, done, failed)

    # --- shared profiles in the repository (never passwords) -------------------------------------------

    def publish(self) -> None:
        try:
            profile = self._profile_from_form()
        except ConfigError as exc:
            show_error(self, "Publish profile", exc)
            return
        self.app.repo_session.call(
            "Publishing profile", lambda repo: repo.publish_connection(profile),
            lambda _r: self.app.set_status(f"Published {profile.name} to the repository (without password)"))

    def load_shared(self) -> None:
        def done(shared):
            if not shared:
                self.app.set_status("The repository has no shared profiles yet")
                return
            added = [n for n in shared if n not in self.app_state.profiles]
            self.app_state.profiles.update(shared)
            try:
                save_profiles(self.app_state.connections_file, self.app_state.profiles)
            except OSError as exc:
                show_error(self, "Shared profiles", exc)
            self.profile_box.configure(values=[NEW] + sorted(self.app_state.profiles))
            self.app.set_status(f"Loaded {len(shared)} shared profile(s), {len(added)} new: "
                                f"{', '.join(added) or '-'}. Passwords are typed on each machine.")

        self.app.repo_session.call("Loading shared profiles", lambda repo: repo.list_connections(), done)

    def offline(self) -> None:
        tables = self.app_state.template.get("tables", [])
        if not tables or any(t.get("schema") is None for t in tables):
            messagebox.showinfo("Work offline", "Offline work needs a template whose tables all carry a 'schema' "
                                "block (File > Open template, e.g. examples/customer_offline.json). Output is "
                                "written to CSV files.", parent=self)
            return
        self.app_state.offline = True
        self.app_state.adapter = None
        self.app_state.template["load_mode"] = "file"
        self.result.configure(text="Working offline: metadata from the template, output to CSV files.",
                              foreground=OK_FG)
        self.app.invalidate_from(2)

    def can_leave(self) -> bool:
        if self.app_state.adapter is None and not self.app_state.offline:
            messagebox.showinfo("Connect", "Test a connection first, or choose Work offline.", parent=self)
            return False
        return True
