"""Step 6: generate sample rows in memory and run every validation. Nothing is written anywhere."""
from __future__ import annotations

from pathlib import Path
from tkinter import messagebox, ttk

from ...connections import AdminPolicy
from ...engine.environment import Environment
from ...engine.file_run import file_size_issues
from ...engine.generator import JobRunner
from ...engine.job import Job
from ...engine.parallel import parallel_plan
from ...engine.profiler import profile_rows
from ...explain import log_error
from ...loader import Loader
from ...prereq import connection_hint
from ..defaults import load_defaults
from ..profile_ui import ProfileWindow
from ..theme import stripe
from ..widgets import ERROR_FG, WARN_FG, show_error
from .base import Screen

PREVIEW_ROWS = 25


def build_job_env(state):
    job = Job.from_dict(state.template)
    env = Environment.from_job(job, state.base_dir)
    return job, env


class PreviewScreen(Screen):
    def build(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="Generate preview", command=self.refresh, style="Accent.TButton").pack(side="left")
        ttk.Button(bar, text="Data profile...", command=self.show_profile).pack(side="left", padx=6)
        self._preview: dict = {}
        self.summary = ttk.Label(bar, text="")
        self.summary.pack(side="left", padx=12)
        paned = ttk.PanedWindow(self, orient="vertical")
        paned.pack(fill="both", expand=True, pady=6)
        issues = ttk.Frame(paned)
        self.issues = ttk.Treeview(issues, columns=("where", "message"), show="headings", height=6)
        self.issues.heading("where", text="Where")
        self.issues.heading("message", text="Validation message")
        self.issues.column("where", width=220, stretch=False)
        self.issues.column("message", width=800)
        self.issues.tag_configure("error", foreground=ERROR_FG)
        self.issues.tag_configure("warning", foreground=WARN_FG)
        self.issues.pack(fill="both", expand=True)
        self.issues.bind("<Double-1>", self._issue_details)
        paned.add(issues, weight=1)
        self._failure_details = ""
        self.rows = ttk.Notebook(paned)
        paned.add(self.rows, weight=3)
        self._errors = True
        self.preview_count = PREVIEW_ROWS

    def on_show(self) -> None:
        if not self.app_state.preview_ok:
            self.refresh()

    def refresh(self) -> None:
        state = self.app_state
        self.preview_count = rows = load_defaults(state.base_dir)["preview_rows"]  # Tools > Configuration

        def work():
            job, env = build_job_env(state)
            if state.adapter is not None and job.load_mode != "file":
                loader = Loader(job, state.adapter, env, state.base_dir, confirm_clear=True,
                                policy=AdminPolicy.load(state.base_dir / "config" / "policy.json"),
                                target_adapter=state.target_for_job())
                issues = loader.prepare()
                errors = [i for i in issues if i.is_error]
                preview = {} if errors else loader.runner.preview(rows)
                return issues, preview
            specs = state.all_specs()
            runner = JobRunner(job, env, specs)
            issues = runner.plan()
            preview = {} if any(i.is_error for i in issues) else runner.preview(rows)
            found = list(runner.issues if preview else issues)
            if preview:
                out_dir = Path(state.output_dir or state.base_dir / "output")
                found += file_size_issues(job, runner, out_dir)
                runner.plan()
                found += parallel_plan(job, runner)[1]
            return found, preview

        def failed(exc, tb):
            db = state.profile.db_type if state.profile else ""
            hint = connection_hint(db, exc)
            self._show([], {}, str(exc) + ("   (how to fix: double-click this line)" if hint else ""))
            self._failure_details = (hint + "\n\n" if hint else "") + tb
            show_error(self, "Preview failed", exc, self._failure_details)

        self.app.worker.run("Generating preview", work, lambda r: self._show(r[0], r[1]), failed)

    def show_profile(self) -> None:
        if not self._preview:
            messagebox.showinfo("Data profile", "Generate a valid preview first.", parent=self)
            return
        specs = {k.upper(): v for k, v in self.app_state.all_specs().items()}
        profiles = []
        for table, rows in self._preview.items():
            spec = specs.get(table.upper())
            kinds = {c.name: c.type for c in spec.columns} if spec else {}
            profiles.append(profile_rows(table, rows, kinds))
        ProfileWindow(self, profiles, f"Based on the {self.preview_count} preview rows per table; after a run, the Report "
                                      f"step has the same profile for all rows.")

    def _issue_details(self, _event=None) -> None:
        """Double-click a message to see it in full in a copyable dialog."""
        sel = self.issues.selection()
        if not sel:
            return
        where, message = self.issues.item(sel[0], "values")
        details = self._failure_details if sel[0] == self.issues.get_children()[0] and self._failure_details else ""
        show_error(self, f"Validation message{': ' + where if where else ''}", message, details, record=False)

    def _show(self, issues, preview, failure: str = "") -> None:
        if not failure:
            self._failure_details = ""
        self._preview = preview
        self.issues.delete(*self.issues.get_children())
        for child in self.rows.winfo_children():
            child.destroy()
        if failure:
            self.issues.insert("", "end", values=("", failure), tags=("error",))
        for i in issues:
            where = ".".join(p for p in (i.table, i.column) if p)
            self.issues.insert("", "end", values=(where, i.message), tags=(i.level,))
            if i.is_error:
                log_error("Preview", str(i))
        errors = bool(failure) or any(i.is_error for i in issues)
        warnings = sum(1 for i in issues if not i.is_error)
        self._errors = errors
        self.app_state.preview_ok = not errors
        self.summary.configure(
            text=("Fix the errors above, then generate again. Double-click a message to see why and what to do."
                  if errors else f"Valid. {warnings} warning(s). Double-click a message to see why and what to do. "
                                 f"Showing up to {self.preview_count} rows per table."),
            foreground=ERROR_FG if errors else "")
        for table, rows in preview.items():
            frame = ttk.Frame(self.rows)
            columns = list(rows[0].keys()) if rows else []
            tree = ttk.Treeview(frame, columns=columns, show="headings")
            for c in columns:
                tree.heading(c, text=c)
                tree.column(c, width=max(80, min(220, len(c) * 10)), stretch=False)
            for row in rows:
                tree.insert("", "end", values=["" if v is None else str(v) for v in row.values()])
            stripe(tree)
            xs = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
            ys = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
            tree.configure(xscrollcommand=xs.set, yscrollcommand=ys.set)
            tree.grid(row=0, column=0, sticky="nsew")
            ys.grid(row=0, column=1, sticky="ns")
            xs.grid(row=1, column=0, sticky="ew")
            frame.rowconfigure(0, weight=1)
            frame.columnconfigure(0, weight=1)
            self.rows.add(frame, text=f"{table} ({len(rows)})")
        self.app.set_status("Preview ready" if not errors else "Preview found errors")

    def can_leave(self) -> bool:
        if self.app.worker.busy:
            return False
        if not self.app_state.preview_ok:
            messagebox.showinfo("Preview", "The preview must be valid before running.", parent=self)
            return False
        return True
