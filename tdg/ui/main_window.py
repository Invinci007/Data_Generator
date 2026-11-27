"""Main window: step navigator on the left, one screen at a time on the right, status bar at the bottom."""
from __future__ import annotations

import json
import logging
import re
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .. import __version__
from ..connections import load_profiles
from ..engine.errors import TdgError
from ..engine.job import Job
from ..loader import setup_logging
from ..paths import base_dir as default_base_dir
from ..repository import RepoStore
from ..loader import RunReport
from .compare_ui import CompareWindow
from .configuration_ui import ConfigurationWindow
from .defaults import load_defaults
from .dictionary_manager import DictionaryManager
from .job_manager import JobManager, RunningJob
from .jobs_ui import JobsWindow
from .flatfile_ui import ConvertWindow
from .jobs import jobs_dir, remember_recent, suggest_job_name, total_rows
from .load_file_ui import LoadFileWindow
from .row_limit_ui import RowLimitWindow
from .repo_session import RepoSession
from .repository_ui import RepositoryWindow, RunHistoryWindow
from .start_dialog import StartDialog
from .presets_ui import PresetWindow
from .regex_editor import PatternLibraryWindow, RegexEditor
from .screens import STEPS
from .state import AppState, new_template
from .theme import SIDEBAR_DONE, SIDEBAR_MUTED, apply_theme
from .widgets import ScrollHost, show_error
from .worker import UiQueue, Worker

BASE_DIR = default_base_dir()
REPORT_STEP = 7
ICONS = {"done": "✓", "current": "▶", "open": "•", "locked": "○"}
STEP_NOTES = {
    "Prerequisites": "Check Python, the database drivers and the project files on this machine.",
    "Connect": "Choose a database, ODBC source or folder of flat files, and test the connection.",
    "Tables": "Pick the tables to generate, and which ones to clear first.",
    "Columns": "Decide how each column gets its values, with row counts and rules per table.",
    "Settings": "Country, dictionaries, seed, batching, load mode and load method.",
    "Preview": "See sample rows and every validation message. Nothing is written yet.",
    "Run": "Generate the data and load it, with live progress.",
    "Report": "What was written, what was rejected, and the profile of the data."}


def window_size(saved: str | None, screen_width: int, screen_height: int) -> str:
    """The remembered size if it fits this screen (the job may have moved to a smaller one), else the default size."""
    match = re.match(r"(\d+)x(\d+)", saved or "")
    if match and int(match.group(1)) <= screen_width and int(match.group(2)) <= screen_height:
        return saved
    return f"{min(1320, screen_width - 40)}x{min(840, screen_height - 90)}"


class App:
    def __init__(self, root: tk.Tk, base_dir: Path = BASE_DIR) -> None:
        self.root = root
        self.state = AppState(base_dir=Path(base_dir))
        self.state.load_ui()
        try:
            self.log_file = setup_logging(self.state.base_dir)
        except OSError:
            self.log_file = None
        self.ui = UiQueue(root, on_error=self._callback_error)
        root.report_callback_exception = lambda exc, value, tb: self._callback_error(
            "".join(traceback.format_exception(exc, value, tb)))
        self.worker = Worker(self.ui, self._set_busy,
                             lambda exc, tb: show_error(self.root, "Something went wrong", exc, tb))
        # long jobs run here, each on its own thread and connection; the worker above is for short screen tasks
        self.jobs = JobManager(self.ui.post, lambda: load_defaults(self.state.base_dir)["max_jobs"])
        self.jobs_window = None
        self._closing = False
        self.repo_session = RepoSession(self)
        self._apply_defaults()
        self.current = 0
        self.unlocked = 0
        self.screens = []

        root.title(f"Synthetic Test Data Generator {__version__}")
        root.geometry(window_size(self.state.ui.get("geometry"), root.winfo_screenwidth(), root.winfo_screenheight()))
        root.minsize(760, 480)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        apply_theme(root)
        self._menu()
        self._layout()
        self.jobs.add_listener(self._jobs_changed)
        try:
            self.state.profiles = load_profiles(self.state.connections_file)
        except TdgError as exc:
            self.set_status(str(exc))
        self.screens = [cls(self.host.canvas, self) for _, cls in STEPS]
        for screen in self.screens:
            self.host.add_child(screen)
        last = self.state.ui.get("last_template")
        if last and Path(last).exists():
            self.open_template(Path(last), quiet=True)
        self.show(0)
        if self.state.ui.get("show_start_dialog", True):
            root.after(300, lambda: self.open_saved_jobs(startup=True))

    # --- running jobs --------------------------------------------------------------------------------

    def _apply_defaults(self) -> None:
        """Tools > Configuration: a new job and the output folder start from it."""
        defaults = load_defaults(self.state.base_dir)
        self.state.template = new_template(defaults)
        self.state.output_dir = Path(defaults["output_dir"]) if defaults["output_dir"] else None

    def submit_job(self, job: RunningJob) -> RunningJob:
        job.on_finished.insert(0, self._job_finished)
        return self.jobs.submit(job)

    def _job_finished(self, job: RunningJob) -> None:
        """The latest finished job becomes the Report step's run."""
        report = job.report or RunReport(run_id="-", status=job.status if job.status != "done" else "failed",
                                         message=job.message)
        self.state.last_report = report
        self.state.last_job = job
        self.unlocked = max(self.unlocked, REPORT_STEP)
        if not self._closing:
            self._refresh_nav()
            self.set_status(f"Job #{job.number} {job.name}: {job.status}")
            if self.current == REPORT_STEP:
                self.screens[REPORT_STEP].on_show()

    def show_report(self, job: RunningJob) -> None:
        """Show this job on the Report step."""
        if job.active:
            self.set_status(f"Job #{job.number} is still running")
            return
        self._job_finished(job)
        self.screens[self.current].save()
        self.show(REPORT_STEP)

    def show_jobs(self) -> None:
        if self.jobs_window is not None and self.jobs_window.winfo_exists():
            self.jobs_window.lift()
            return
        self.jobs_window = JobsWindow(self.root, self)

    def _jobs_changed(self) -> None:
        if self._closing or "jobs" not in self.chips:
            return
        running, waiting = len(self.jobs.running()), sum(1 for j in self.jobs.jobs if j.status == "waiting")
        text = f"Jobs: {running} running" + (f", {waiting} waiting" if waiting else "")
        self.chips["jobs"].configure(text=text if running or waiting else "Jobs: none running",
                                     style="ChipOn.TLabel" if running else "Chip.TLabel")

    # --- saved jobs -------------------------------------------------------------------------------

    def open_saved_jobs(self, startup: bool = False) -> None:
        StartDialog(self.root, self, startup=startup)

    def open_template_data(self, data: dict, label: str, repo_job: tuple[str, int] | None = None) -> None:
        """Load a job that is not a local file (repository job, a run's job copy)."""
        try:
            job = Job.from_dict(data)
        except TdgError as exc:
            show_error(self.root, "Cannot open job", exc)
            return
        self.state.template = job.to_dict()
        self.state.template_path = None
        self.state.repo_job = repo_job
        self.state.specs = {}
        if self.screens:
            self.invalidate_from(min(self.unlocked, 2))
            self.screens[self.current].on_show()
        self.set_status(f"Opened {label}")
        self._refresh_context()

    def save_to_repository(self) -> None:
        self.screens[self.current].save()
        try:
            Job.from_dict(self.state.template)
        except TdgError as exc:
            show_error(self.root, "Save job to repository", exc)
            return
        loaded = self.state.repo_job
        default = loaded[0] if loaded else self.suggested_job_name()[:-len(".json")]
        name = simpledialog.askstring("Save job to repository", "Job name:", initialvalue=default,
                                      parent=self.root)
        if not name or not name.strip():
            return
        name = name.strip()
        description = simpledialog.askstring("Save job to repository", "Description (optional):",
                                             parent=self.root) or ""
        template = dict(self.state.template)
        rows = total_rows(template)

        def check(repo):
            latest = repo.latest_version(name)
            who = repo.job_versions(name)[0] if latest is not None else None
            return latest, who

        def save(expected):
            def work(repo):
                return repo.save_job(name, template, description, expected, rows)

            def done(version):
                self.state.repo_job = (name, version)
                self.set_status(f"Saved {name} version {version} to the repository")
                self._refresh_context()

            self.repo_session.call("Saving job to repository", work, done)

        def checked(result):
            latest, who = result
            if latest is None:
                save(None)
            elif loaded == (name, latest):
                save(latest)
            elif messagebox.askyesno("Save job to repository",
                                     f"{name!r} already exists (version {latest}, saved by {who['CREATED_BY']} on "
                                     f"{who['CREATED_MACHINE']}). Save this job as version {latest + 1}?",
                                     parent=self.root):
                save(latest)

        self.repo_session.call("Checking repository", check, checked)

    def _fill_recent(self) -> None:
        self.recent_menu.delete(0, "end")
        recent = [p for p in self.state.ui.get("recent_templates", []) if Path(p).exists()]
        if not recent:
            self.recent_menu.add_command(label="(none yet)", state="disabled")
        for p in recent:
            self.recent_menu.add_command(label=str(p), command=lambda p=p: self.open_template(Path(p)))

    def suggested_job_name(self) -> str:
        s = self.state
        database = (s.profile.database or s.profile.name) if s.profile and s.adapter else None
        rows = None
        report = s.last_report
        if report is not None and getattr(report, "status", "") == "done":
            rows = sum(t.inserted for t in report.tables.values()) or None
        return suggest_job_name(s.template, database, rows)

    # --- layout ---------------------------------------------------------------------------------

    def _menu(self) -> None:
        bar = tk.Menu(self.root)
        file_menu = tk.Menu(bar, tearoff=False)
        file_menu.add_command(label="New job", command=self.new_template)
        file_menu.add_command(label="Open saved job...", command=lambda: self.open_saved_jobs(startup=False))
        self.recent_menu = tk.Menu(file_menu, tearoff=False, postcommand=self._fill_recent)
        file_menu.add_cascade(label="Open recent", menu=self.recent_menu)
        file_menu.add_command(label="Open job file...", command=self.ask_open_template)
        file_menu.add_separator()
        file_menu.add_command(label="Save job", command=self.save_template)
        file_menu.add_command(label="Save job as...", command=lambda: self.save_template(ask=True))
        file_menu.add_command(label="Save job to repository...", command=self.save_to_repository)
        file_menu.add_separator()
        file_menu.add_command(label="Compare data...", command=lambda: CompareWindow(self.root, self))
        file_menu.add_command(label="Convert file to DDL / DML...", command=lambda: ConvertWindow(self.root, self))
        file_menu.add_command(label="Load existing file...", command=lambda: LoadFileWindow(self.root, self))
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.quit)
        bar.add_cascade(label="File", menu=file_menu)
        go_menu = tk.Menu(bar, tearoff=False)
        for i, (title, _) in enumerate(STEPS):
            go_menu.add_command(label=title, command=lambda i=i: self.jump(i))
        bar.add_cascade(label="Steps", menu=go_menu)
        tools = tk.Menu(bar, tearoff=False)
        tools.add_command(label="Dictionary manager...",
                          command=lambda: DictionaryManager(self.root, self.state.base_dir))
        tools.add_command(label="Pattern library...",
                          command=lambda: PatternLibraryWindow(self.root, self.state.base_dir))
        tools.add_command(label="Regex editor...", command=lambda: RegexEditor(self.root, self.state.base_dir))
        tools.add_command(label="Column presets...", command=lambda: PresetWindow(self.root, self.state.base_dir))
        tools.add_command(label="Row limit...", command=lambda: RowLimitWindow(self.root, self.state.base_dir))
        tools.add_command(label="Configuration...", command=lambda: ConfigurationWindow(self.root, self))
        tools.add_command(label="Jobs...", command=self.show_jobs)
        tools.add_separator()
        tools.add_command(label="Repository...", command=lambda: RepositoryWindow(self.root, self))
        self.active_repo_menu = tk.Menu(tools, tearoff=False, postcommand=self._fill_active_repo_menu)
        tools.add_cascade(label="Active repository", menu=self.active_repo_menu)
        tools.add_command(label="Run history...", command=lambda: RunHistoryWindow(self.root, self))
        tools.add_separator()
        tools.add_command(label="Prerequisite check", command=lambda: self.jump(0))
        bar.add_cascade(label="Tools", menu=tools)
        help_menu = tk.Menu(bar, tearoff=False)
        help_menu.add_command(label="About", command=lambda: messagebox.showinfo(
            "About", f"Synthetic Test Data Generator {__version__}\nOracle, IBM Db2, SQL Server, ODBC and flat files",
            parent=self.root))
        bar.add_cascade(label="Help", menu=help_menu)
        self.root.config(menu=bar)

    def _layout(self) -> None:
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(0, weight=1)
        self._sidebar()

        right = ttk.Frame(self.root, style="App.TFrame", padding=(22, 16, 22, 12))
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)

        head = ttk.Frame(right, style="App.TFrame")
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        self.title_var = tk.StringVar()
        self.subtitle_var = tk.StringVar()
        ttk.Label(head, textvariable=self.title_var, style="Header.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(head, textvariable=self.subtitle_var, style="Subhead.TLabel").grid(row=1, column=0, sticky="w")
        self.step_var = tk.StringVar()
        ttk.Label(head, textvariable=self.step_var, style="Step.TLabel").grid(row=0, column=1, sticky="se")
        self.step_bar = ttk.Progressbar(head, mode="determinate", maximum=len(STEPS), length=200)
        self.step_bar.grid(row=1, column=1, sticky="e", pady=(2, 0))

        card = ttk.Frame(right, style="Card.TFrame", padding=14)
        card.grid(row=1, column=0, sticky="nsew", pady=12)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.host = ScrollHost(card)
        self.host.grid(row=0, column=0, sticky="nsew")

        buttons = ttk.Frame(right, style="App.TFrame")
        buttons.grid(row=2, column=0, sticky="ew")
        self.back_btn = ttk.Button(buttons, text="◀  Back", command=self.back)
        self.back_btn.pack(side="left")
        self.next_btn = ttk.Button(buttons, text="Next  ▶", command=self.next, style="Accent.TButton")
        self.next_btn.pack(side="right")
        self.progress = ttk.Progressbar(buttons, mode="indeterminate", length=160)

        self.status_var = tk.StringVar()
        status = ttk.Frame(self.root, style="Status.TFrame", padding=(14, 5))
        status.grid(row=1, column=1, sticky="ew")
        ttk.Label(status, textvariable=self.status_var, style="Status.TLabel").pack(side="left")
        self.chips: dict[str, ttk.Label] = {}
        for key in ("seed", "country", "dictionary", "repository", "connection", "jobs"):  # packed from the right
            chip = ttk.Label(status, style="Chip.TLabel")
            chip.pack(side="right", padx=(6, 0))
            self.chips[key] = chip
        self.chips["jobs"].bind("<Button-1>", lambda e: self.show_jobs())
        self.chips["jobs"].configure(text="Jobs: none running", cursor="hand2")

    def _sidebar(self) -> None:
        side = ttk.Frame(self.root, style="Sidebar.TFrame")
        side.grid(row=0, column=0, rowspan=2, sticky="ns")
        brand = ttk.Frame(side, style="Sidebar.TFrame", padding=(18, 18, 18, 14))
        brand.pack(fill="x")
        ttk.Label(brand, text="◆  Test Data", style="Brand.TLabel").pack(anchor="w")
        ttk.Label(brand, text=f"Synthetic data generator  ·  v{__version__}", style="BrandSub.TLabel").pack(anchor="w")
        ttk.Label(side, text="STEPS", style="SideHead.TLabel", padding=(18, 4)).pack(anchor="w")
        quick = ttk.Frame(side, style="Sidebar.TFrame", padding=(0, 0, 0, 12))
        quick.pack(side="bottom", fill="x")  # packed first, so the buttons stay on a short window
        self.nav = ttk.Treeview(side, show="tree", selectmode="browse", style="Nav.Treeview", height=len(STEPS),
                                takefocus=False)
        self.nav.column("#0", width=236, stretch=True)
        self.nav.tag_configure("done", foreground=SIDEBAR_DONE)
        self.nav.tag_configure("locked", foreground=SIDEBAR_MUTED)
        for i, (title, _) in enumerate(STEPS):
            self.nav.insert("", "end", iid=str(i), text=title)
        self.nav.pack(fill="both", expand=True)
        self.nav.bind("<<TreeviewSelect>>", self._nav_clicked)

        ttk.Label(quick, text="QUICK ACTIONS", style="SideHead.TLabel", padding=(18, 10, 18, 4)).pack(anchor="w")
        for text, command in (("Open a job", lambda: self.open_saved_jobs(startup=False)),
                              ("Save job", self.save_template),
                              ("Jobs", self.show_jobs),
                              ("Compare data", lambda: CompareWindow(self.root, self)),
                              ("Run history", lambda: RunHistoryWindow(self.root, self))):
            ttk.Button(quick, text=text, style="Side.TButton", command=command, takefocus=False).pack(fill="x")

    # --- navigation -----------------------------------------------------------------------------

    def _refresh_nav(self) -> None:
        for i, (title, _) in enumerate(STEPS):
            if i == self.current:
                kind = "current"
            elif i < self.unlocked:
                kind = "done"
            elif i == self.unlocked:
                kind = "open"
            else:
                kind = "locked"
            self.nav.item(str(i), text=f"   {ICONS[kind]}   {title}", tags=(kind,))
        self.back_btn.state(["!disabled"] if self.current > 0 else ["disabled"])
        last = self.current == len(STEPS) - 1
        self.next_btn.config(text="Finish  ✓" if last else "Next  ▶")
        self._refresh_context()

    def _refresh_context(self) -> None:
        s = self.state
        conn = s.profile.name if s.profile and s.adapter else ("offline" if s.offline else "not connected")
        try:
            repo = RepoStore(s.base_dir).active or "off"
        except Exception:  # noqa: BLE001 - a damaged repositories.json must not break the status bar
            repo = "?"
        connected = bool(s.profile and s.adapter)
        target = s.template.get("target")
        if target:
            conn += f" → {target.get('connection') or target.get('schema') or 'target'}"
        self.chips["connection"].configure(text=f"● {conn}" if connected else f"○ {conn}",
                                           style="ChipOn.TLabel" if connected else "Chip.TLabel")
        self.chips["repository"].configure(text=f"Repository: {repo}",
                                           style="Chip.TLabel" if repo in ("off", "?") else "ChipOn.TLabel")
        self.chips["dictionary"].configure(text=f"Dictionary: {s.template.get('dictionary_profile') or '-'}")
        self.chips["country"].configure(text=f"Country: {s.template.get('country') or '-'}")
        self.chips["seed"].configure(text=f"Seed: {s.template.get('seed', '-')}")

    def _fill_active_repo_menu(self) -> None:
        menu = self.active_repo_menu
        menu.delete(0, "end")
        store = RepoStore(self.state.base_dir)
        self._active_repo_var = tk.StringVar(master=self.root, value=store.active)
        menu.add_radiobutton(label="(none - do not record runs)", value="", variable=self._active_repo_var,
                             command=lambda: self.set_active_repository(""))
        for name in store.names():
            menu.add_radiobutton(label=name, value=name, variable=self._active_repo_var,
                                 command=lambda n=name: self.set_active_repository(n))
        if not store.names():
            menu.add_command(label="No repository yet: Tools > Repository... > New...", state="disabled")

    def set_active_repository(self, name: str) -> None:
        store = RepoStore(self.state.base_dir)
        try:
            store.set_active(name)
            store.save()
        except (TdgError, OSError) as exc:
            show_error(self.root, "Active repository", exc)
            return
        self.repo_session.close()
        self._refresh_context()
        self.status_var.set(f"Active repository: {name}" if name else "Repository switched off")

    def show(self, index: int) -> None:
        self.current = index
        screen = self.screens[index]
        self.title_var.set(STEPS[index][0])
        self.subtitle_var.set(STEP_NOTES.get(STEPS[index][0], ""))
        self.step_var.set(f"Step {index + 1} of {len(STEPS)}")
        self.step_bar["value"] = index + 1
        self.host.show_child(screen)
        self._refresh_nav()
        if self.nav.selection() != (str(index),):
            self.nav.selection_set(str(index))
        screen.on_show()

    def _nav_clicked(self, _event=None) -> None:
        sel = self.nav.selection()
        if sel and int(sel[0]) != self.current:
            self.jump(int(sel[0]))

    def jump(self, index: int) -> None:
        if index > self.unlocked:
            self.set_status("Finish the earlier steps first")
            self.nav.selection_set(str(self.current))
            return
        if self.worker.busy:
            self.nav.selection_set(str(self.current))
            return
        screen = self.screens[self.current]
        screen.save()
        if index <= self.current:
            self.show(index)
            return
        # Going forward must pass the same checks as Next (e.g. Tables reads metadata and fills the job).
        self.nav.selection_set(str(self.current))

        def proceed() -> None:
            self.unlocked = max(self.unlocked, self.current + 1)
            self.show(index)

        screen.leave(proceed)

    def back(self) -> None:
        if self.current > 0:
            self.jump(self.current - 1)

    def next(self) -> None:
        if self.worker.busy:
            return
        screen = self.screens[self.current]
        screen.save()

        def proceed() -> None:
            if self.current < len(STEPS) - 1:
                self.unlocked = max(self.unlocked, self.current + 1)
                self.show(self.current + 1)

        screen.leave(proceed)

    def invalidate_from(self, index: int) -> None:
        """Something upstream changed: later steps must be re-validated."""
        self.unlocked = min(self.unlocked, index)
        if index <= 5:
            self.state.preview_ok = False
        self._refresh_nav()

    def _callback_error(self, details: str) -> None:
        """Any exception inside a UI event or callback: log it and tell the user instead of failing silently."""
        logging.getLogger("tdg").error("UI error:\n%s", details)
        last = details.strip().splitlines()[-1] if details.strip() else "unknown error"
        where = f"Full details are also in {self.log_file}\n\n" if self.log_file else ""
        if hasattr(self, "status_var"):
            self.set_status(f"Error: {last}")
        show_error(self.root, "Unexpected error", last, where + details)

    # --- status and busy state --------------------------------------------------------------

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _set_busy(self, busy: bool, label: str) -> None:
        if busy:
            self.set_status(label + "...")
            self.progress.pack(side="right", padx=8)
            self.progress.start(12)
            self.next_btn.state(["disabled"])
            self.back_btn.state(["disabled"])
            self.root.config(cursor="watch")
        else:
            self.progress.stop()
            self.progress.pack_forget()
            self.set_status("Ready")
            self.root.config(cursor="")
            self.next_btn.state(["!disabled"])
            self._refresh_nav()

    # --- templates ------------------------------------------------------------------------------

    def new_template(self, confirm: bool = True) -> None:
        if confirm and self.state.template.get("tables") and not messagebox.askyesno(
                "New job", "Discard the current configuration?", parent=self.root):
            return
        self._apply_defaults()
        self.state.template_path = None
        self.state.repo_job = None
        self.state.specs = {}
        self.state.ui["last_template"] = None
        self.invalidate_from(min(self.unlocked, 2))
        self.show(min(self.current, 2))
        self.set_status("New job")

    def ask_open_template(self) -> None:
        folder = jobs_dir(self.state.base_dir)
        path = filedialog.askopenfilename(parent=self.root, title="Open job",
                                          filetypes=[("Job templates", "*.json"), ("All files", "*.*")],
                                          initialdir=str(folder if folder.is_dir() else self.state.base_dir))
        if path:
            self.open_template(Path(path))

    def open_template(self, path: Path, quiet: bool = False) -> None:
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
            job = Job.from_dict(data)  # validates and migrates
        except (OSError, ValueError, TdgError) as exc:
            if not quiet:
                show_error(self.root, "Cannot open template", exc)
            return
        self.state.template = job.to_dict()
        self.state.template_path = path
        self.state.repo_job = None
        self.state.specs = {}
        self.state.ui["last_template"] = str(path)
        remember_recent(self.state.ui, path)
        if self.screens:
            self.invalidate_from(min(self.unlocked, 2))
            self.screens[self.current].on_show()
        self.set_status(f"Opened {path}")
        self._refresh_context()

    def save_template(self, ask: bool = False) -> None:
        self.screens[self.current].save()
        path = self.state.template_path
        # never overwrite a shipped example or a run's job copy silently: ask for a name instead
        protected = path is not None and (path.parent.name == "examples" or path.name == "job.json")
        if ask or path is None or protected:
            folder = jobs_dir(self.state.base_dir)
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                folder = self.state.base_dir
            name = filedialog.asksaveasfilename(parent=self.root, title="Save job", defaultextension=".json",
                                                filetypes=[("Job templates", "*.json")], initialdir=str(folder),
                                                initialfile=self.suggested_job_name())
            if not name:
                return
            path = Path(name)
        try:
            job = Job.from_dict(self.state.template)
            job.save(path)
        except (OSError, TdgError) as exc:
            show_error(self.root, "Cannot save job", exc)
            return
        self.state.template_path = path
        self.state.ui["last_template"] = str(path)
        remember_recent(self.state.ui, path)
        self.state.save_ui()
        self.set_status(f"Saved {path}")

    def quit(self) -> None:
        if self._closing:
            return
        active = self.jobs.active()
        if active:
            if not messagebox.askyesno(
                    "Quit", f"{len(active)} job(s) are still running or waiting. Cancel them and quit? Rows already "
                            f"committed stay in the database.", icon="warning", parent=self.root):
                return
        elif self.worker.busy and not messagebox.askyesno(
                "Quit", "Work is still running. Quit anyway?", parent=self.root):
            return
        self._closing = True
        self.jobs.cancel_all()
        self._close_when_jobs_stop()

    def _close_when_jobs_stop(self, waited: float = 0.0) -> None:
        """Running jobs stop after their current batch, so that what they committed is recorded for Purge."""
        if self.jobs.running() and waited < 120:
            self.set_status(f"Stopping {len(self.jobs.running())} job(s) after their current batch...")
            self.root.after(500, lambda: self._close_when_jobs_stop(waited + 0.5))
            return
        self._close()

    def _close(self) -> None:
        self.jobs.close()
        self.state.ui["geometry"] = self.root.geometry()
        if self.state.profile:
            self.state.ui["last_profile"] = self.state.profile.name
        self.state.save_ui()
        self.repo_session.close()
        for adapter in (self.state.adapter, self.state.target_adapter):
            if adapter is not None:
                try:
                    adapter.close()
                except Exception:
                    pass
        self.root.destroy()


def launch(base_dir: Path = BASE_DIR) -> int:
    root = tk.Tk()
    App(root, base_dir)
    root.mainloop()
    return 0
