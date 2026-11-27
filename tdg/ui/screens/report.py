"""Step 8: run summary, log and reject files, save template, purge the run."""
from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path
from tkinter import messagebox, ttk

from ...adapters import create_adapter
from ...engine.job import format_size
from ...explain import guidance
from ...loader import purge_run
from ...run_registry import RunRegistry
from ..job_manager import copy_profile
from ..profile_ui import ProfileWindow, run_profile_note
from ..theme import stripe
from ..widgets import ERROR_FG, OK_FG, StatRow, show_error
from .base import Screen


def open_path(path: Path) -> None:
    try:
        if platform.system() == "Windows":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError:
        pass


class ReportScreen(Screen):
    def build(self) -> None:
        self.headline = ttk.Label(self, text="", font=("Segoe UI", 11, "bold"))
        self.headline.pack(anchor="w")
        self.tiles = StatRow(self, {"status": "Status", "rows": "Rows written", "rejected": "Rejected",
                                    "tables": "Tables", "time": "Time"})
        self.tiles.pack(fill="x", pady=8)
        self.job_note =ttk.Label(self, text="", foreground="#57606a", wraplength=900, justify="left")
        self.job_note.pack(anchor="w")
        cols = ("target", "cleared", "inserted", "rejected", "seconds", "rejects")
        self.tree = ttk.Treeview(self, columns=cols, show="tree headings", height=10)
        for c, title, width in (("#0", "Table", 200), ("target", "Written to", 280), ("cleared", "Cleared", 140),
                                ("inserted", "Inserted", 90), ("rejected", "Rejected", 80),
                                ("seconds", "Seconds", 70), ("rejects", "Reject file", 300)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width)
        self.tree.pack(fill="both", expand=True, pady=8)
        self.tree.bind("<Double-1>", self._open_rejects)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="Open log folder", command=self._open_logs).pack(side="left")
        ttk.Button(bar, text="Open output folder", command=self._open_output).pack(side="left", padx=6)
        ttk.Button(bar, text="Save job...", command=lambda: self.app.save_template(ask=True)).pack(side="left")
        self.profile_btn = ttk.Button(bar, text="Data profile...", command=self._profile)
        self.profile_btn.pack(side="left", padx=6)
        self.purge_btn = ttk.Button(bar, text="Purge this run", command=self._purge, style="Danger.TButton")
        self.purge_btn.pack(side="right")
        self.issues = ttk.Label(self, text="", wraplength=900, justify="left")
        self.issues.pack(anchor="w", pady=(8, 0))

    def on_show(self) -> None:
        report = self.app_state.last_report
        self.tree.delete(*self.tree.get_children())
        if report is None:
            self.headline.configure(text="No run yet.")
            self.tiles.clear()
            return
        good = report.status == "done"
        total = sum(t.inserted for t in report.tables.values())
        rejected = sum(t.rejected for t in report.tables.values())
        self.tiles.display("status", report.status.capitalize(), "good" if good else "bad")
        self.tiles.display("rows", f"{total:,}")
        self.tiles.display("rejected", f"{rejected:,}", "bad" if rejected else "")
        self.tiles.display("tables", f"{len(report.tables):,}")
        self.tiles.display("time", f"{report.elapsed:,.1f}s")
        seed = f", seed {report.seed}" if getattr(report, "seed", None) is not None else ""
        self.headline.configure(text=f"Run {report.run_id}: {report.status}, {total:,} rows in "
                                     f"{report.elapsed:.1f}s{seed}" + (f" - {report.message}" if report.message else ""),
                                foreground=OK_FG if good else ERROR_FG)
        job_file = getattr(report, "job_file", "")
        notes = []
        if report.status == "failed" and report.message:
            advice = guidance(report.message)
            if advice:
                notes.append(advice + "\n")
        if getattr(report, "run_seq", None) is not None:
            notes.append(f"Recorded in the repository as run #{report.run_seq} (Tools > Run history).")
        if getattr(report, "log_file", ""):
            notes.append(f"Log of this run: {report.log_file}")
        if job_file:
            notes.append(f"The exact job of this run (same seed = same data) is saved in {job_file}; open it with "
                         f"File > Open saved job to run it again.")
        for t in report.tables.values():
            if t.file_bytes:
                notes.append(f"{t.table}: {t.inserted:,} rows, file size {format_size(t.file_bytes)}")
        for path in getattr(report, "extra_files", []):
            notes.append(f"Also written: {path}")
        if getattr(report, "profile_file", ""):
            notes.append(f"Data profile (unique, duplicate and null counts): press Data profile, or see "
                         f"{report.profile_file}")
        self.job_note.configure(text="\n".join(notes))
        self.profile_btn.state(["!disabled"] if getattr(report, "profiles", []) else ["disabled"])
        for name, t in report.tables.items():
            cleared = f"{t.cleared:,} ({t.clear_method})" if t.clear_method and t.cleared is not None else \
                (t.clear_method or "")
            self.tree.insert("", "end", iid=name, text=name, values=(
                t.physical, cleared, f"{t.inserted:,}", f"{t.rejected:,}", f"{t.seconds:.1f}", t.reject_file))
        stripe(self.tree)
        warnings =[str(i) for i in report.issues if not i.is_error]
        self.issues.configure(text="\n".join(warnings[:10]))
        db_run = not report.run_id.startswith("files-") and report.run_id != "-"
        job = self.app_state.last_job
        reachable = job.purge_profile is not None if job is not None else self.app_state.load_adapter() is not None
        self.purge_btn.state(["!disabled"] if db_run and reachable else ["disabled"])

    def _profile(self) -> None:
        report = self.app_state.last_report
        if report is not None and getattr(report, "profiles", []):
            ProfileWindow(self, report.profiles, run_profile_note(report))

    def _open_rejects(self, _event=None) -> None:
        sel = self.tree.selection()
        if sel:
            path = self.tree.set(sel[0], "rejects")
            if path:
                open_path(Path(path))

    def _open_logs(self) -> None:
        open_path(self.app_state.base_dir / "logs")

    def _open_output(self) -> None:
        open_path(Path(self.app_state.output_dir or self.app_state.base_dir / "output"))

    def _purge(self) -> None:
        report = self.app_state.last_report
        job = self.app_state.last_job
        profile = job.purge_profile if job is not None else None
        adapter = None if job is not None else self.app_state.load_adapter()
        if report is None or (profile is None and adapter is None):
            return
        name = profile.name if profile is not None else adapter.profile.name
        if not messagebox.askyesno("Purge run", f"Delete every row run {report.run_id} inserted on {name}?",
                                   icon="warning", parent=self):
            return
        registry_path = self.app_state.base_dir / "logs" / "run_registry.sqlite"

        def work():
            registry = RunRegistry(registry_path)
            # the run's own connection details: the Connect step may point somewhere else by now
            connection = adapter or create_adapter(copy_profile(profile))
            try:
                if connection is not adapter:
                    connection.connect()
                return purge_run(report.run_id, connection, registry)
            finally:
                registry.close()
                if connection is not adapter:
                    connection.close()

        def done(removed):
            text = "\n".join(f"{t}: {n:,} rows deleted" for t, n in removed.items()) or "Nothing recorded for this run."
            messagebox.showinfo("Purge run", text, parent=self)

        self.app.worker.run("Purging run", work, done, lambda e, tb: show_error(self, "Purge failed", e))
