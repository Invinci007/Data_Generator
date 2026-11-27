"""Start dialog: open a saved job (local file or repository) or start a new one. Each job's line also shows its
last run: status, rows inserted / rejected, date and log file; History... lists all its runs."""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..run_registry import RunRegistry
from .jobs import jobs_dir, list_saved_jobs, total_rows
from .widgets import ERROR_FG, show_error
from .widgets import fit_window, scrolling_body

COLUMNS = (("source", "Source", 110), ("tables", "Tables", 230), ("seed", "Seed", 85), ("rows", "Rows", 70),
           ("last", "Last run", 75), ("inserted", "Inserted", 75), ("rejected", "Rejected", 70),
           ("rundate", "Run date", 120), ("log", "Log file", 260))


def _when(value) -> str:
    if value is None:
        return ""
    return value.strftime("%Y-%m-%d %H:%M") if hasattr(value, "strftime") else str(value)[:16].replace("T", " ")


class StartDialog(tk.Toplevel):
    def __init__(self, parent, app, startup: bool = True) -> None:
        super().__init__(parent)
        self.title("Welcome - open a saved job or start a new one" if startup else "Open a saved job")
        self.transient(parent)
        fit_window(self, 1280, 520)
        self.app = app
        self.base_dir = Path(app.state.base_dir)
        self.show_at_start = tk.BooleanVar(value=app.state.ui.get("show_start_dialog", True))

        body = scrolling_body(self, padding=10)
        top = ttk.Frame(body)
        top.pack(fill="x")
        ttk.Label(top, text="Saved and recent jobs, repository jobs and examples, each with its last run. "
                            "Double-click to open.").pack(side="left")
        ttk.Button(top, text="Repository jobs", command=lambda: self.load_repository(prompt=True)).pack(side="right")
        ttk.Button(top, text="Upload to repository", command=self.upload).pack(side="right", padx=6)
        frame = ttk.Frame(body)
        frame.pack(fill="both", expand=True, pady=8)
        self.tree = ttk.Treeview(frame, columns=[c for c, _, _ in COLUMNS], show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="Job")
        self.tree.column("#0", width=300)
        for c, title, width in COLUMNS:
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width, anchor="e" if c in ("rows", "inserted", "rejected", "seed") else "w")
        self.tree.tag_configure("bad", foreground=ERROR_FG)
        ys = ttk.Scrollbar(frame, command=self.tree.yview)
        xs = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        self.tree.bind("<Return>", lambda e: self.open_selected())
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_path())
        self.path_label = ttk.Label(body, text="", foreground="#57606a")
        self.path_label.pack(anchor="w")

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="New job", command=self.new_job).pack(side="left")
        ttk.Button(bar, text="Browse...", command=self.browse).pack(side="left", padx=6)
        ttk.Button(bar, text="History...", command=self.history).pack(side="left")
        ttk.Checkbutton(bar, text="Show this window at startup", variable=self.show_at_start,
                        command=self._remember).pack(side="left", padx=12)
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="Open", command=self.open_selected, style="Accent.TButton").pack(side="right", padx=6)
        self.items: dict[str, dict] = {}
        self.refresh()
        self.tree.focus_set()
        if app.repo_session.enabled:  # without a password prompt; the button asks when needed
            self.load_repository(prompt=False)

    # --- listing --------------------------------------------------------------------------------------

    def _local_runs(self) -> dict[str, dict]:
        """Latest local run per job file path."""
        registry = RunRegistry(self.base_dir / "logs" / "run_registry.sqlite")
        try:
            runs = registry.run_details(limit=1000)
        finally:
            registry.close()
        latest: dict[str, dict] = {}
        for r in runs:
            key = str(r.get("template") or "")
            if key and key not in latest:
                latest[key] = r
        return latest

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self.items = {}
        runs = self._local_runs()
        jobs = list_saved_jobs(self.base_dir, self.app.state.ui.get("recent_templates", []), include_runs=False)
        for i, job in enumerate(jobs):
            run = runs.get(str(job.path)) or runs.get(str(job.path.resolve()))
            last = (run["status"], f"{run['inserted']:,}", f"{run['rejected']:,}", _when(run["started"]),
                    run["log_file"]) if run else ("", "", "", "", "")
            values = (job.source, job.error or job.tables, job.seed, f"{job.rows:,}" if not job.error else "") + last
            iid = f"L{i}"
            self.items[iid] = {"kind": "local", "path": job.path}
            failed = bool(job.error) or (run is not None and run["status"] in ("failed", "running"))
            self.tree.insert("", "end", iid=iid, text=job.name, values=values, tags=("bad",) if failed else ())
        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children[0])
            self.tree.focus(children[0])

    def load_repository(self, prompt: bool) -> None:
        def work(repo):
            return repo.list_jobs(), repo.last_runs_by_job()

        def done(result):
            if not self.winfo_exists():  # the window was closed meanwhile
                return
            jobs, last_runs = result
            for iid in [i for i, item in self.items.items() if item["kind"] == "repo"]:  # a reload replaces them
                self.tree.delete(iid)
                del self.items[iid]
            for i, job in enumerate(jobs):
                iid = f"R{i}"
                run = last_runs.get(job["JOB_NAME"])
                last = (run["STATUS"], f"{int(run['ROWS_INSERTED'] or 0):,}", f"{int(run['ROWS_REJECTED'] or 0):,}",
                        _when(run["STARTED"]), run["LOG_FILE"] or "") if run else ("", "", "", "", "")
                source = f"Repository v{job['VERSION']}"
                values = (source, job["TABLES"] or "", job["SEED"] if job["SEED"] is not None else "",
                          f"{int(job['ROWS_ESTIMATE'] or 0):,}") + last
                self.items[iid] = {"kind": "repo", "name": job["JOB_NAME"], "version": int(job["VERSION"]),
                                   "by": f"{job['CREATED_BY']} on {job['CREATED_MACHINE']}, {_when(job['CREATED_ON'])}"}
                failed = run is not None and run["STATUS"] in ("failed", "running")
                self.tree.insert("", 0, iid=iid, text=job["JOB_NAME"], values=values, tags=("bad",) if failed else ())
            name = self.app.repo_session.settings.name or "active"
            self.tree.yview_moveto(0)
            self.path_label.configure(text=f"{len(jobs)} job(s) in repository {name}, listed at the top." if jobs else
                                      f"Repository {name} has no jobs yet. File > Save job only saves a local file: "
                                      f"use File > Save job to repository, or select a job here and press "
                                      f"'Upload to repository'.")

        def failed(exc, _tb):
            if not self.winfo_exists():
                return
            if prompt:
                show_error(self, "Repository", exc)
            else:
                self.path_label.configure(text=f"Repository jobs not loaded ({exc}). Use 'Repository jobs'.")

        self.app.repo_session.call("Reading repository jobs", work, done, failed, prompt=prompt)

    def _show_path(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        item = self.items[sel[0]]
        self.path_label.configure(text=str(item["path"]) if item["kind"] == "local" else
                                  f"Repository job {item['name']} version {item['version']}, saved by {item['by']}")

    def _remember(self) -> None:
        self.app.state.ui["show_start_dialog"] = self.show_at_start.get()

    # --- actions ---------------------------------------------------------------------------------------

    def _selected(self) -> dict | None:
        sel = self.tree.selection()
        return self.items.get(sel[0]) if sel else None

    def open_selected(self) -> None:
        item = self._selected()
        if item is None:
            return
        if item["kind"] == "local":
            self.destroy()
            self.app.open_template(item["path"])
            return
        name, version = item["name"], item["version"]

        def done(result):
            template, loaded_version = result
            self.app.open_template_data(template, f"repository job {name} v{loaded_version}", (name, loaded_version))

        self.destroy()
        self.app.repo_session.call("Opening repository job", lambda repo: repo.load_job(name, version), done)

    def upload(self) -> None:
        """Store the selected local job in the repository (a new version when the name already exists)."""
        item = self._selected()
        if item is None or item["kind"] != "local":
            messagebox.showinfo("Upload to repository", "Select a local job first.", parent=self)
            return
        path = item["path"]
        try:
            with open(path, encoding="utf-8-sig") as f:
                template = json.load(f)
        except (OSError, ValueError) as exc:
            show_error(self, "Upload to repository", exc)
            return

        def work(repo):
            return repo.save_job(path.stem, template, "", repo.latest_version(path.stem), total_rows(template))

        def done(version):
            if self.winfo_exists():
                self.path_label.configure(text=f"Uploaded {path.stem} as version {version}.")
                self.load_repository(prompt=False)

        self.app.repo_session.call("Uploading job", work, done,
                                   lambda exc, _tb: show_error(self, "Upload to repository", exc))

    def history(self) -> None:
        from .repository_ui import RunHistoryWindow
        item = self._selected()
        if item is None:
            RunHistoryWindow(self, self.app)
        elif item["kind"] == "local":
            RunHistoryWindow(self, self.app, job_name=item["path"].stem, job_file=str(item["path"]))
        else:
            RunHistoryWindow(self, self.app, job_name=item["name"])

    def browse(self) -> None:
        folder = jobs_dir(self.base_dir)
        path = filedialog.askopenfilename(parent=self, title="Open job", filetypes=[("Job templates", "*.json")],
                                          initialdir=str(folder if folder.is_dir() else self.base_dir))
        if path:
            self.destroy()
            self.app.open_template(Path(path))

    def new_job(self) -> None:
        self.destroy()
        self.app.new_template(confirm=False)
