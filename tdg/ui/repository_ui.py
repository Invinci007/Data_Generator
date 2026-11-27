"""Tools > Repository (its own connection, check / create tables, DDL) and the Run history window."""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from ..adapters import create_adapter
from ..engine.errors import ConfigError
from ..loader import purge_repository_run, purge_run
from ..repository import DB_TYPES, RepoSettings, RepoStore, ddl_script, repository_owner, setup_script
from ..run_registry import RunRegistry
from .screens.report import open_path
from .widgets import ERROR_FG, OK_FG, show_error
from .widgets import fit_window, scrolling_body

DEFAULT_PORTS = {"oracle": 1521, "db2": 50000, "sqlserver": 1433}
DEFAULT_OPTIONS = {"oracle": {"mode": "auto"}, "db2": {}, "sqlserver": {"encrypt": True,
                                                                         "trust_server_certificate": False}}


def scrolled_text(parent, height: int = 14) -> tk.Text:
    """Read-mostly monospace text with both scroll bars (SQL is wide)."""
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    text = tk.Text(frame, font=("Consolas", 9), wrap="none", height=height)
    ys = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    xs = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
    text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    text.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    xs.grid(row=1, column=0, sticky="ew")
    return text


class RepositoryWindow(tk.Toplevel):
    """The repository has its own connection: another database, or the one being generated into (any schema).
    Several named repositories go to config/repositories.json (one is active); passwords are encrypted with
    config/repository.key."""

    def __init__(self, parent, app) -> None:
        super().__init__(parent)
        self.title("Repository (run history, saved jobs, shared connections)")
        fit_window(self, 1000, 880)
        self.minsize(480, 320)
        self.app = app
        base = app.state.base_dir
        self.saved = RepoSettings()
        self.v = {k: tk.StringVar() for k in ("db_type", "host", "port", "database", "user", "password", "options",
                                              "schema", "prefix")}
        self.enabled = tk.BooleanVar()
        self.name_var = tk.StringVar()

        body = scrolling_body(self, padding=10)
        top = ttk.Frame(body)
        top.pack(fill="x")
        ttk.Label(top, text="Repository").pack(side="left")
        self.name_box = ttk.Combobox(top, textvariable=self.name_var, state="readonly", width=32)
        self.name_box.pack(side="left", padx=6)
        self.name_box.bind("<<ComboboxSelected>>", lambda e: self._select(self.name_var.get()))
        ttk.Button(top, text="New...", command=self.new_repository).pack(side="left")
        ttk.Button(top, text="Rename...", command=self.rename_repository).pack(side="left", padx=6)
        ttk.Button(top, text="Delete", command=self.delete_repository).pack(side="left")
        self.active_note = ttk.Label(top, text="", foreground="#57606a")
        self.active_note.pack(side="left", padx=12)
        ttk.Checkbutton(body, text="Active: use this repository for every run (only one repository is active at a "
                                   "time; switch quickly in Tools > Active repository)",
                        variable=self.enabled).pack(anchor="w", pady=(6, 0))
        box = ttk.LabelFrame(body, text="Repository connection (Oracle, SQL Server or Db2) - its own database, or the one you generate into",
                             padding=8)
        box.pack(fill="x", pady=6)
        rows = (("Database type", "db_type", list(DB_TYPES)), ("Host", "host", None), ("Port", "port", None),
                ("Service name / database", "database", None), ("User", "user", None),
                ("Password", "password", None), ("Driver options (JSON)", "options", None),
                ("Schema (empty = login schema)", "schema", None), ("Table prefix", "prefix", None))
        for r, (label, key, choices) in enumerate(rows):
            ttk.Label(box, text=label).grid(row=r, column=0, sticky="w", pady=2, padx=(0, 8))
            if choices:
                w = ttk.Combobox(box, textvariable=self.v[key], values=choices, state="readonly", width=20)
                w.bind("<<ComboboxSelected>>", lambda e: self._type_changed())
            else:
                w = ttk.Entry(box, textvariable=self.v[key], width=50 if key == "options" else 36,
                              show="*" if key == "password" else "")
            w.grid(row=r, column=1, sticky="w", pady=2)
        self.pw_note = ttk.Label(box, foreground="#57606a")
        self.pw_note.grid(row=5, column=2, sticky="w", padx=8)
        self._password_note()
        ttk.Label(body, foreground="#57606a", wraplength=940, justify="left", text=(
            f"Saved in {RepoSettings.path(base)}; the password is encrypted with {RepoSettings.key_path(base)}. "
            "Copy both files (config folder) to another machine to use the repository there at once. Anyone with "
            "both files can decrypt the password, so keep the .key file as safe as the password; copy only the "
            ".json and that machine asks for the password.")).pack(anchor="w")

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=8)
        ttk.Button(bar, text="Test connection", command=self.test).pack(side="left")
        ttk.Button(bar, text="Save settings", command=self.save).pack(side="left", padx=6)
        ttk.Button(bar, text="Check tables", command=self.check).pack(side="left")
        ttk.Button(bar, text="Create repository tables", command=self.create, style="Accent.TButton"
                   ).pack(side="left", padx=6)
        ttk.Button(bar, text="Copy DDL", command=lambda: self.copy("ddl")).pack(side="left")
        ttk.Button(bar, text="Help", command=lambda: RepositoryHelpWindow(self, self._script_args())
                   ).pack(side="right")
        ttk.Button(bar, text="Run history...", command=lambda: RunHistoryWindow(self, app)).pack(side="right", padx=6)
        self.status = ttk.Label(body, text="", wraplength=940, justify="left")
        self.status.pack(anchor="w")

        self.scripts = ttk.Notebook(body)
        self.scripts.pack(fill="both", expand=True, pady=(8, 0))
        self.texts: dict[str, tk.Text] = {}
        for key, title, note in (
                ("setup", "1. Set up user / schema / privileges (DBA)",
                 "Run once as a DBA before creating the tables. Replace the <password> placeholders."),
                ("ddl", "2. CREATE tables (DDL)",
                 "'Create repository tables' runs these for you; or copy them and run them as the owner / DBA.")):
            tab = ttk.Frame(self.scripts, padding=4)
            self.scripts.add(tab, text=title)
            tools = ttk.Frame(tab)
            tools.pack(fill="x")
            ttk.Label(tools, text=note, foreground="#57606a").pack(side="left")
            ttk.Button(tools, text="Save as .sql...", command=lambda k=key: self.save_sql(k)).pack(side="right")
            ttk.Button(tools, text="Copy", command=lambda k=key: self.copy(k)).pack(side="right", padx=6)
            self.texts[key] = scrolled_text(tab)
        self.text = self.texts["ddl"]
        for key in ("db_type", "user", "database", "schema", "prefix"):
            self.v[key].trace_add("write", lambda *_: self._schedule_scripts())
        store = RepoStore(base)
        self._refresh_names(store.active or (store.names()[0] if store.names() else ""))

    # --- several named repositories -----------------------------------------------------------------------

    def _refresh_names(self, select: str = "") -> None:
        store = RepoStore(self.app.state.base_dir)
        names = store.names()
        self.name_box.configure(values=names)
        self.active_note.configure(text=f"Active: {store.active}" if store.active else "No active repository")
        if select and select in names:
            self.name_var.set(select)
            self._select(select)
        elif not names:
            self.name_var.set("")
            self._fill(RepoSettings())
            self.status.configure(text="No repository yet: press New... to add one.", foreground="")

    def _select(self, name: str) -> None:
        store = RepoStore(self.app.state.base_dir)
        self._fill(store.get(name) if name in store.items else RepoSettings(name=name))

    def _fill(self, s: RepoSettings) -> None:
        self.saved = s
        for key in ("db_type", "host", "database", "user", "schema"):
            self.v[key].set(str(getattr(s, key) or ""))
        self.v["db_type"].set(s.db_type or "oracle")
        self.v["port"].set(str(s.port or DEFAULT_PORTS.get(s.db_type or "oracle", "")))
        self.v["options"].set(json.dumps(s.options or DEFAULT_OPTIONS.get(s.db_type or "oracle", {})))
        self.v["prefix"].set(s.prefix or "TDG_")
        self.v["password"].set("")
        self.enabled.set(s.enabled)
        self._password_note()

    def new_repository(self) -> None:
        name = simpledialog.askstring("New repository", "Name for the repository (e.g. QA_REPO, PROD_HISTORY):",
                                      parent=self)
        if not name or not name.strip():
            return
        name = name.strip()
        if name in RepoStore(self.app.state.base_dir).items:
            show_error(self, "New repository", f"A repository named {name!r} already exists.")
            return
        self.name_box.configure(values=list(self.name_box.cget("values") or ()) + [name])
        self.name_var.set(name)
        self._fill(RepoSettings(name=name))
        self.status.configure(text=f"New repository {name}: fill in the connection, Test connection, then Save "
                                   f"settings or Create repository tables (Help shows the DBA "
                                   f"commands for the user / schema).", foreground="")

    def rename_repository(self) -> None:
        old = self.name_var.get()
        store = RepoStore(self.app.state.base_dir)
        if old not in store.items:
            return
        new = simpledialog.askstring("Rename repository", "New name:", initialvalue=old, parent=self)
        if not new or new.strip() == old:
            return
        try:
            store.rename(old, new)
            store.save()
        except (ConfigError, OSError) as exc:
            show_error(self, "Rename repository", exc)
            return
        self.app.repo_session.close()
        self._refresh_names(new.strip())
        self.app._refresh_context()

    def delete_repository(self) -> None:
        name = self.name_var.get()
        store = RepoStore(self.app.state.base_dir)
        if name not in store.items or not messagebox.askyesno(
                "Delete repository", f"Remove the repository settings {name!r} from this machine? (The tables in "
                f"the database are not touched.)", parent=self):
            return
        store.remove(name)
        store.save()
        self.app.repo_session.close()
        self._refresh_names(store.active or (store.names()[0] if store.names() else ""))
        self.app._refresh_context()

    # --- form ----------------------------------------------------------------------------------------

    def _password_note(self) -> None:
        self.pw_note.configure(text="saved (encrypted) - leave empty to keep it" if self.saved.password_enc
                               else "not saved yet")

    def _type_changed(self) -> None:
        db = self.v["db_type"].get()
        port = self.v["port"].get()
        if not port or (port.isdigit() and int(port) in DEFAULT_PORTS.values()):
            self.v["port"].set(str(DEFAULT_PORTS[db]))
        try:
            current = json.loads(self.v["options"].get() or "{}")
        except ValueError:
            current = {}
        if not current or current in DEFAULT_OPTIONS.values():
            self.v["options"].set(json.dumps(DEFAULT_OPTIONS[db]))

    def _settings(self) -> RepoSettings:
        """Settings from the form; a typed password is encrypted, an empty one keeps the saved password."""
        port = self.v["port"].get().strip()
        if port and not port.isdigit():
            raise ConfigError("Port must be a number")
        try:
            options = json.loads(self.v["options"].get() or "{}")
        except ValueError as exc:
            raise ConfigError(f"Driver options must be JSON: {exc}") from exc
        s = RepoSettings(enabled=self.enabled.get(), db_type=self.v["db_type"].get() or "oracle",
                         host=self.v["host"].get().strip(), port=int(port) if port else None,
                         database=self.v["database"].get().strip(), user=self.v["user"].get().strip(),
                         options=options, password_enc=self.saved.password_enc, schema=self.v["schema"].get().strip(),
                         prefix=(self.v["prefix"].get().strip() or "TDG_").upper(),
                         name=self.name_var.get() or "DEFAULT")
        if not s.configured:
            raise ConfigError("Enter at least the database type, host and service name / database")
        if self.v["password"].get():
            s.set_password(self.v["password"].get(), self.app.state.base_dir)
        return s

    def _form(self) -> RepoSettings | None:
        try:
            return self._settings()
        except ConfigError as exc:
            self.status.configure(text=str(exc), foreground=ERROR_FG)
            return None

    # --- actions -----------------------------------------------------------------------------------------

    def save(self) -> None:
        s = self._form()
        if s is None:
            return
        try:
            s.save(self.app.state.base_dir)
        except OSError as exc:
            show_error(self, "Repository", exc)
            return
        self.app.repo_session.close()
        self._refresh_names(s.name)
        self.app._refresh_context()
        self.status.configure(text=f"{s.name} saved to {RepoSettings.path(self.app.state.base_dir)}"
                                   + (" (active)" if s.enabled else " (not active)"), foreground=OK_FG)

    def test(self) -> None:
        s = self._form()
        if s is None:
            return
        try:
            profile = self.app.repo_session.profile_for(s, prompt=True)
        except ConfigError as exc:
            self.status.configure(text=str(exc), foreground=ERROR_FG)
            return

        def work():
            adapter = create_adapter(profile)
            adapter.connect()
            try:
                return adapter.server_version(), adapter.current_schema()
            finally:
                adapter.close()

        def done(result):
            version, schema = result
            self.status.configure(text=f"Connected: {version}. Login schema {schema}"
                                       + (f"; tables go to {s.schema}" if s.schema else "") + ".", foreground=OK_FG)

        self.app.worker.run("Testing repository connection", work, done,
                            lambda e, tb: self._failed("Repository connection failed", e, tb))

    def _failed(self, title: str, error, tb: str = "") -> None:
        """The short version stays on the status line; the dialog can be copied and says what to do."""
        self.status.configure(text=f"{title}. See the message for why and what to do.", foreground=ERROR_FG)
        show_error(self, title, error, tb)

    def _script_args(self) -> dict:
        return {"db_type": self.v["db_type"].get() or "oracle", "schema": self.v["schema"].get().strip(),
                "login": self.v["user"].get().strip(), "prefix": (self.v["prefix"].get().strip() or "TDG_").upper(),
                "database": self.v["database"].get().strip()}

    def _schedule_scripts(self) -> None:
        """Refresh both scripts shortly after the form changes (not on every key press)."""
        if getattr(self, "_scripts_job", None):
            self.after_cancel(self._scripts_job)
        self._scripts_job = self.after(300, self.show_ddl)

    def show_ddl(self) -> None:
        self._scripts_job = None
        a = self._script_args()
        owner = repository_owner(a["db_type"], a["schema"], a["login"])
        for key, text in (("ddl", ddl_script(a["db_type"], owner, a["prefix"])), ("setup", setup_script(**a))):
            self.texts[key].delete("1.0", "end")
            self.texts[key].insert("1.0", text)

    def copy(self, key: str = "ddl") -> None:
        self.show_ddl()
        self.clipboard_clear()
        self.clipboard_append(self.texts[key].get("1.0", "end-1c"))
        self.status.configure(text=("CREATE statements" if key == "ddl" else "Setup commands") + " copied to the "
                                   "clipboard.", foreground=OK_FG)

    def save_sql(self, key: str = "ddl") -> None:
        name = {"ddl": "tdg_repository_tables", "setup": "tdg_repository_setup"}[key]
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".sql",
                                            initialfile=f"{name}_{self.v['db_type'].get() or 'oracle'}.sql",
                                            filetypes=[("SQL", "*.sql")])
        if path:
            Path(path).write_text(self.texts[key].get("1.0", "end-1c"), encoding="utf-8")

    def check(self) -> None:
        settings = self._form()
        if settings is None:
            return

        def done(result):
            schema, missing = result
            if missing:
                self.status.configure(text=f"Schema {schema}: missing {', '.join(missing)}. Use 'Create repository "
                                           f"tables' (needs CREATE TABLE rights) or give the statements to a DBA.",
                                      foreground=ERROR_FG)
            else:
                self.status.configure(text=f"Schema {schema}: all repository tables exist.", foreground=OK_FG)

        self.app.repo_session.call("Checking repository", lambda r: (r.schema, r.missing_objects()), done,
                                   lambda e, tb: self._failed("Could not check the repository", e, tb),
                                   require_tables=False, settings=settings)

    def create(self) -> None:
        settings = self._form()
        if settings is None:
            return
        where = f"{settings.db_type} {settings.host}/{settings.database}, schema " \
                f"{settings.schema or (settings.user + ' (login schema)')}"
        if not messagebox.askyesno("Create repository tables", f"Create the missing repository tables "
                                   f"({settings.prefix}RUN, {settings.prefix}JOB, ...) and the sequence "
                                   f"{settings.prefix}SEQ in\n\n{where}\n\nas user {settings.user}? Existing tables "
                                   f"are left as they are.", parent=self):
            return

        def done(result):
            schema, created = result
            settings.enabled = True
            self.enabled.set(True)
            settings.save(self.app.state.base_dir)
            self.app.repo_session.close()
            self._refresh_names(settings.name)
            self.app._refresh_context()
            self.status.configure(text=(f"Created in {schema}: {', '.join(created)}. " if created else
                                        f"Nothing to create in {schema}. ") + "The repository is switched on "
                                        "and the settings are saved.", foreground=OK_FG)

        def failed(exc, tb):
            self.status.configure(text=f"Could not create the tables: {exc}. The user probably lacks the "
                                       f"privileges: see tab 1 (or Help) for the DBA commands, or give the CREATE "
                                       f"statements in tab 2 to a DBA.", foreground=ERROR_FG)
            self.show_ddl()
            self.scripts.select(0)
            show_error(self, "Could not create the repository tables", exc, tb)

        self.app.repo_session.call("Creating repository tables", lambda r: (r.schema, r.create()), done, failed,
                                   require_tables=False, settings=settings)


REPOSITORY_HELP = """\
What the repository is
  Optional tables (in their own database, or in the one you generate into - any schema) that keep the run history
  of every machine, saved jobs (with versions) and shared connection profiles (without passwords).

Setting one up - step by step
  1. A DBA creates the owner user / schema and gives it the privileges (tab of your database type below:
     Copy, replace the <password> placeholders, run it). Oracle and Db2 users must be able to create tables
     and a sequence; on SQL Server the login needs a user in the repository database and a schema.
  2. In Tools > Repository: New..., give it a name (e.g. QA_REPO), fill in database type, host, port,
     service name / database, user and password. Schema: leave empty to use the login's own schema, or
     type the owner when the tool logs in as a different user.
  3. Test connection.
  4. Create repository tables (runs the CREATE statements as the login user). If the user may not create
     tables, Copy DDL instead and let the DBA run it as the owner, then run the grants for the login
     (step 3/4 of the setup commands).
  5. Check tables - "all repository tables exist" means it is ready; the repository is now active.

Privileges in short
  Owner (creates the tables):
    Oracle      CREATE SESSION, CREATE TABLE, CREATE SEQUENCE + tablespace quota
    SQL Server  database user, CREATE TABLE, CREATE SEQUENCE, owner of the schema
    Db2         CONNECT, CREATETAB, USE OF TABLESPACE, schema authorization
  A separate login that only uses the tables:
    SELECT, INSERT, UPDATE, DELETE on the TDG_ tables, and the sequence:
    Oracle SELECT on TDG_SEQ / SQL Server UPDATE (schema grant covers it) / Db2 USAGE on TDG_SEQ

Several repositories
  Each has a name; exactly one is active (Tools > Active repository, "(none)" stops recording). The command
  line can use another one with --repository NAME.

Moving to another machine
  Copy config\\repositories.json and config\\repository.key. The key decrypts the saved passwords: keep it
  as safe as a password. Copy only the .json and the tool asks for the password instead.
"""


class RepositoryHelpWindow(tk.Toplevel):
    """How to set up a repository, with the DBA commands for each database type ready to copy."""

    def __init__(self, parent, args: dict) -> None:
        super().__init__(parent)
        self.title("Repository help")
        fit_window(self, 1000, 700)
        body = scrolling_body(self, padding=10)
        tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True)
        guide = ttk.Frame(tabs, padding=4)
        tabs.add(guide, text="How to set up")
        text = scrolled_text(guide)
        text.insert("1.0", REPOSITORY_HELP)
        text.configure(state="disabled")
        for db_type, title in (("oracle", "Oracle"), ("sqlserver", "SQL Server"), ("db2", "IBM Db2")):
            tab = ttk.Frame(tabs, padding=4)
            tabs.add(tab, text=f"{title}: user, schema, privileges")
            a = dict(args, db_type=db_type)
            script = setup_script(**a) + "\n\n" + ddl_script(
                db_type, repository_owner(db_type, a["schema"], a["login"]), a["prefix"])
            bar = ttk.Frame(tab)
            bar.pack(fill="x")
            ttk.Label(bar, text="Setup commands followed by the CREATE statements, using the names in the form.",
                      foreground="#57606a").pack(side="left")
            box = scrolled_text(tab)
            box.insert("1.0", script)
            ttk.Button(bar, text="Copy all", command=lambda b=box: self._copy(b)).pack(side="right")
            if db_type == args["db_type"]:
                tabs.select(tab)

    def _copy(self, box: tk.Text) -> None:
        self.clipboard_clear()
        self.clipboard_append(box.get("1.0", "end-1c"))


class RunHistoryWindow(tk.Toplevel):
    """Runs from the repository (all machines) and from this machine's local registry."""

    COLUMNS = (("source", "Source", 80), ("job", "Job", 200), ("machine", "Machine / user", 160),
               ("status", "Status", 80), ("inserted", "Inserted", 80), ("rejected", "Rejected", 80),
               ("started", "Started", 140), ("error", "Error", 260), ("log", "Log file", 300))

    def __init__(self, parent, app, job_name: str | None = None, job_file: str | None = None) -> None:
        super().__init__(parent)
        self.title("Run history" + (f" - {job_name}" if job_name else ""))
        fit_window(self, 1250, 520)
        self.app, self.job_name, self.job_file = app, job_name, job_file
        body = scrolling_body(self, padding=10)
        frame = ttk.Frame(body)
        frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frame, columns=[c for c, _, _ in self.COLUMNS], show="tree headings")
        self.tree.heading("#0", text="Run")
        self.tree.column("#0", width=170)
        for c, title, width in self.COLUMNS:
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width, anchor="e" if c in ("inserted", "rejected") else "w")
        self.tree.tag_configure("failed", foreground=ERROR_FG)
        ys = ttk.Scrollbar(frame, command=self.tree.yview)
        xs = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda e: self.details())
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Open this run's job", command=self.open_job).pack(side="left")
        ttk.Button(bar, text="Open log", command=self.open_log).pack(side="left", padx=6)
        ttk.Button(bar, text="Details", command=self.details).pack(side="left")
        ttk.Button(bar, text="Purge this run...", command=self.purge).pack(side="left", padx=6)
        ttk.Button(bar, text="Refresh", command=self.refresh).pack(side="left")
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="right")
        self.note = ttk.Label(body, text="", foreground="#57606a")
        self.note.pack(anchor="w")
        self.rows: dict[str, dict] = {}
        self.refresh()

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        registry = RunRegistry(self.app.state.base_dir / "logs" / "run_registry.sqlite")
        try:
            local = registry.run_details(self.job_file)
        finally:
            registry.close()
        for r in local:
            if self.job_name and not self.job_file and Path(r["template"] or "").stem != self.job_name:
                continue
            self._add(f"L:{r['run_id']}", {
                "kind": "local", "run_id": r["run_id"], "job_file": r["job_file"], "log": r["log_file"],
                "connection": r["connection"], "message": r["message"]},
                r["run_id"], ("Local", Path(r["template"] or "").name, "this machine", r["status"],
                              f"{r['inserted']:,}", f"{r['rejected']:,}", r["started"] or "", r["message"],
                              r["log_file"]), r["status"])
        if self.app.repo_session.enabled:
            self.note.configure(text="Loading runs from the repository...")
            self.app.repo_session.call("Reading run history", lambda repo: repo.runs(self.job_name), self._repo_runs,
                                       self._history_failed, prompt=True)
        else:
            self.note.configure(text="Showing this machine's runs. Enable the repository (Tools > Repository) "
                                     "to see runs from every machine.")

    def _history_failed(self, error, tb: str = "") -> None:
        self.note.configure(text="Could not read the repository; showing this machine's runs.", foreground=ERROR_FG)
        show_error(self, "Run history", error, tb)

    def _add(self, iid: str, data: dict, text: str, values: tuple, status: str) -> None:
        if self.tree.exists(iid):
            return
        self.rows[iid] = data
        self.tree.insert("", "end", iid=iid, text=text, values=[str(v) if v is not None else "" for v in values],
                         tags=("failed",) if status in ("failed", "running") else ())

    def _repo_runs(self, runs: list[dict]) -> None:
        self.note.configure(text=f"{len(runs)} run(s) from the repository and this machine's local runs.",
                            foreground="#57606a")
        local_ids = {d["run_id"] for d in self.rows.values() if d["kind"] == "local"}
        for r in runs:
            if r["RUN_ID"] in local_ids and self.tree.exists(f"L:{r['RUN_ID']}"):
                # same run recorded locally too: show it once, with the repository detail
                self.tree.delete(f"L:{r['RUN_ID']}")
                self.rows.pop(f"L:{r['RUN_ID']}", None)
            started = r["STARTED"].strftime("%Y-%m-%d %H:%M:%S") if hasattr(r["STARTED"], "strftime") else r["STARTED"]
            self._add(f"R:{r['RUN_SEQ']}", {"kind": "repo", "run_seq": int(r["RUN_SEQ"]), "run_id": r["RUN_ID"],
                                            "log": r["LOG_FILE"], "target": r["TARGET_ID"],
                                            "message": r["ERROR_MESSAGE"] or "", "row": r},
                      f"#{r['RUN_SEQ']} {r['RUN_ID']}",
                      ("Repository", r["JOB_NAME"] or "", f"{r['MACHINE']} / {r['OS_USER']}", r["STATUS"],
                       f"{int(r['ROWS_INSERTED'] or 0):,}", f"{int(r['ROWS_REJECTED'] or 0):,}", started,
                       r["ERROR_MESSAGE"] or "", r["LOG_FILE"] or ""), r["STATUS"])

    def _selected(self) -> dict | None:
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    def details(self) -> None:
        row = self._selected()
        if row is None:
            return
        if row["kind"] == "repo":
            text = "\n".join(f"{k}: {v}" for k, v in row["row"].items())

            def done(tables):
                lines = [f"  {t['TABLE_NAME']}: inserted {t['ROWS_INSERTED']}, rejected {t['ROWS_REJECTED']}, "
                         f"cleared {t['ROWS_CLEARED']} {t['CLEAR_METHOD'] or ''}  {t['REJECT_FILE'] or ''}"
                         for t in tables]
                show_error(self, "Run details", f"Run #{row['run_seq']}", text + "\n\nTables:\n" + "\n".join(lines))

            self.app.repo_session.call("Reading run", lambda repo: repo.run_tables(row["run_seq"]), done)
        else:
            show_error(self, "Run details", f"Run {row['run_id']}", json.dumps(row, indent=1, default=str))

    def open_job(self) -> None:
        row = self._selected()
        if row is None:
            return
        if row["kind"] == "local":
            if row.get("job_file") and Path(row["job_file"]).exists():
                self.app.open_template(Path(row["job_file"]))
                self.destroy()
            else:
                show_error(self, "Open job", "This run's job copy is not on this machine.")
            return

        def done(template):
            self.app.open_template_data(template, f"run #{row['run_seq']}")
            self.destroy()

        self.app.repo_session.call("Reading the run's job", lambda repo: repo.run_job(row["run_seq"]), done)

    def open_log(self) -> None:
        row = self._selected()
        if row is None:
            return
        path = Path(row.get("log") or "")
        if path.name and path.exists():
            open_path(path)
        else:
            show_error(self, "Open log", f"The log file is not on this machine: {row.get('log') or '(none)'}"
                                         "\nIt is on the machine shown in the 'Machine / user' column.")

    def purge(self) -> None:
        row = self._selected()
        adapter = self.app.state.adapter
        if row is None:
            return
        if adapter is None:
            show_error(self, "Purge run", "Connect to the target database first (step 2).")
            return
        label = f"#{row['run_seq']}" if row["kind"] == "repo" else row["run_id"]
        if not messagebox.askyesno("Purge run", f"Delete every row run {label} inserted, using connection "
                                   f"{adapter.profile.name}?", icon="warning", parent=self):
            return
        base = self.app.state.base_dir

        def done(removed):
            text = "\n".join(f"{t}: {n:,} rows deleted" for t, n in removed.items()) or "Nothing recorded."
            messagebox.showinfo("Purge run", text, parent=self)

        if row["kind"] == "repo":
            self.app.repo_session.call("Purging run", lambda repo: purge_repository_run(row["run_seq"], adapter, repo),
                                       done)
        else:
            def work():
                registry = RunRegistry(base / "logs" / "run_registry.sqlite")
                try:
                    return purge_run(row["run_id"], adapter, registry)
                finally:
                    registry.close()
            self.app.worker.run("Purging run", work, done, lambda e, tb: show_error(self, "Purge failed", e, tb))
