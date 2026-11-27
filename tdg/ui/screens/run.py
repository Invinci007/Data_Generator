"""Step 7: start the job. It runs in the background as one of the running jobs (Jobs panel), so the other steps stay
free to set up the next one. This screen follows the job it started last: progress per table, a live log, Pause and
Cancel."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from ...engine.planner import estimated_rows
from ..job_manager import RunningJob
from ..profile_ui import ProfileWindow, run_profile_note
from ..run_jobs import confirm_with_dialogs, database_work, files_work, run_inputs
from ..widgets import ERROR_FG, OK_FG, StatRow, show_error
from .base import Screen
from .preview import build_job_env

log = logging.getLogger("tdg")
POLL_MS = 400


def job_name(state, job) -> str:
    if state.repo_job:
        return state.repo_job[0]
    if state.template_path:
        return Path(state.template_path).stem
    return job.tables[0].name if job.tables else "job"


class RunScreen(Screen):
    def build(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.start_btn = ttk.Button(bar, text="▶  Start", command=self.start, style="Accent.TButton")
        self.start_btn.pack(side="left")
        self.pause_btn = ttk.Button(bar, text="Pause", command=self.toggle_pause, state="disabled")
        self.pause_btn.pack(side="left", padx=(6, 0))
        self.cancel_btn = ttk.Button(bar, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=6)
        self.profile_btn = ttk.Button(bar, text="Data profile...", command=self.show_profile, state="disabled")
        self.profile_btn.pack(side="left")
        ttk.Button(bar, text="Jobs...", command=self.app.show_jobs).pack(side="left", padx=6)
        self.status = ttk.Label(bar, text="")
        self.status.pack(side="left", padx=12)
        self.note = ttk.Label(self, foreground="#57606a", wraplength=900, justify="left", text=(
            "Start puts the job in the background. You can then go back to any step and set up another job; the Jobs "
            "panel shows every job."))
        self.note.pack(anchor="w", pady=(6, 0))
        self.tiles = StatRow(self, {"rows": "Rows written", "rejected": "Rejected", "rate": "Rows per second",
                                    "elapsed": "Elapsed"})
        self.tiles.pack(fill="x", pady=(10, 0))
        self.overall = ttk.Progressbar(self, mode="determinate")
        self.overall.pack(fill="x", pady=8)
        self.tree = ttk.Treeview(self, columns=("inserted", "rejected", "rate", "elapsed"), show="tree headings",
                                 height=7)
        for c, title, width in (("#0", "Table", 320), ("inserted", "Inserted", 110), ("rejected", "Rejected", 90),
                                ("rate", "Rows/s", 90), ("elapsed", "Elapsed", 90)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width, anchor="w" if c == "#0" else "e")
        self.tree.pack(fill="x")
        ttk.Label(self, text="Log").pack(anchor="w", pady=(8, 0))
        self.log = ScrolledText(self, height=12, font=("Consolas", 9), state="disabled")
        self.log.pack(fill="both", expand=True)
        self.job: RunningJob | None = None
        self.shown_lines = 0
        self.after(POLL_MS, self._poll)

    def on_show(self) -> None:
        if self.job is None or not self.job.active:
            mode = self.app_state.template.get("load_mode")
            load = self.app_state.load_adapter()
            target = "files" if mode == "file" else (load.profile.name if load is not None else "?")
            if mode == "file" and self.app_state.template.get("load_after") and load is not None:
                target = f"files, then {load.profile.name}"
            seed = self.app_state.template.get("seed")
            running = len(self.app.jobs.active())
            extra = f" {running} job(s) running." if running else ""
            self.status.configure(text=f"Ready to run into {target} with seed {seed}.{extra}", foreground="")

    # --- starting ----------------------------------------------------------------------------------------------

    def start(self) -> None:
        state = self.app_state
        if not state.preview_ok:
            messagebox.showinfo("Run", "Generate a valid preview first.", parent=self)
            return
        try:
            job, _env = build_job_env(state)
        except Exception as exc:
            show_error(self, "Run", exc)
            return
        file_only = job.load_mode == "file"
        repository = None
        if not file_only or job.load_after:
            if state.adapter is None:
                show_error(self, "Run", "Loading a database needs a connection: connect on the Connect step first.")
                return
            try:
                repository = self.app.repo_session.prepare(prompt=True)  # may ask for the repository password
            except Exception as exc:  # the repository is optional
                log.warning("Repository not used: %s", exc)
        if file_only and job.load_after:
            job, kind = job.for_load_after(), "Files, then load"
        else:
            kind = "Generate files" if file_only else "Database load"
        inputs = run_inputs(state, job_name(state, job), job, repository, confirm_with_dialogs(self))
        work = files_work(inputs) if file_only and not job.load_after else database_work(inputs, kind != "Database load")
        running = RunningJob(inputs.name, kind, work)
        running.total_rows = sum(estimated_rows(job).values())
        running.on_finished.append(self._finished)
        self.app.submit_job(running)
        self._watch(running)
        waiting = running.status == "waiting"
        self.status.configure(text=f"Job #{running.number} {'is waiting for a free place' if waiting else 'started'}. "
                                   f"You can set up the next job now.", foreground="")

    def _watch(self, job: RunningJob) -> None:
        self.job = job
        self.shown_lines = 0
        self.tree.delete(*self.tree.get_children())
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.tiles.clear()
        self.overall["value"] = 0
        self.profile_btn.state(["disabled"])

    # --- following the job ---------------------------------------------------------------------------------------

    def _poll(self) -> None:
        if not self.winfo_exists():
            return
        try:
            if self.job is not None:
                self._render(self.job)
        finally:
            self.after(POLL_MS, self._poll)

    def _render(self, job: RunningJob) -> None:
        tables, written, rejected = job.figures()
        spent = max(job.elapsed, 0.001)
        for table, (inserted, bad) in tables.items():
            if not self.tree.exists(table):
                self.tree.insert("", "end", iid=table, text=table)
            self.tree.set(table, "inserted", f"{inserted:,}")
            self.tree.set(table, "rejected", f"{bad:,}")
            self.tree.set(table, "rate", f"{inserted / spent:,.0f}")
            self.tree.set(table, "elapsed", f"{spent:,.1f}s")
        if job.started is not None:
            self.tiles.display("rows", f"{written:,}", "good")
            self.tiles.display("rejected", f"{rejected:,}", "bad" if rejected else "")
            self.tiles.display("rate", f"{written / spent:,.0f}")
            self.tiles.display("elapsed", f"{spent:,.1f}s")
        fraction = job.fraction()
        if fraction is not None:
            self.overall["value"] = 100.0 * fraction
        lines, self.shown_lines = self.app.jobs._handler.new_lines(job, self.shown_lines)
        if lines:
            self.log.configure(state="normal")
            self.log.insert("end", "\n".join(lines) + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        active = job.active
        self.pause_btn.state(["!disabled" if active else "disabled"])
        self.cancel_btn.state(["!disabled" if active else "disabled"])
        self.pause_btn.configure(text="Resume" if job.pause.is_set() else "Pause")
        if active:
            self.status.configure(text=f"Job #{job.number} {job.name}: {job.status_text()}", foreground="")

    def cancel(self) -> None:
        if self.job is not None and self.job.active:
            self.app.jobs.cancel(self.job)
            self.status.configure(text="Cancelling after the current batch...")

    def toggle_pause(self) -> None:
        job = self.job
        if job is None or not job.active:
            return
        if job.pause.is_set():
            job.pause.clear()
            log.info("job #%d: resume requested", job.number)
        else:
            job.pause.set()
            self.status.configure(text="Pausing after the current batch; committed rows stay in place.", foreground="")
            log.info("job #%d: pause requested", job.number)

    def _finished(self, job: RunningJob) -> None:
        """UI thread, for every job started from this screen."""
        if not self.winfo_exists():
            return
        report = job.report
        if job is self.job:
            self._render(job)
            good = job.status == "done"
            elapsed = f" in {report.elapsed:.1f}s" if report is not None else ""
            self.status.configure(text=f"Job #{job.number} {job.status}{elapsed}. " +
                                  (job.message or "Open the Report step for details."),
                                  foreground=OK_FG if good else ERROR_FG)
            has_rows = report is not None and any(p.rows for p in report.profiles)
            self.profile_btn.state(["!disabled" if has_rows else "disabled"])
            if has_rows:
                self.show_profile()
        if job.error is not None:
            show_error(self, f"Job #{job.number} {job.name} failed", job.error, job.details, record=False)
        elif report is not None and report.status == "failed":
            show_error(self, f"Job #{job.number} {job.name} failed",
                       report.message or "The run did not finish; see the job's log.")

    def show_profile(self) -> None:
        report = self.job.report if self.job is not None else None
        if report is not None and report.profiles:
            ProfileWindow(self, report.profiles, run_profile_note(report)).lift()

    def can_leave(self) -> bool:
        if self.job is None:
            messagebox.showinfo("Run", "Start the run first.", parent=self)
            return False
        if self.job.active:
            messagebox.showinfo("Run", f"Job #{self.job.number} is still running. The Report step shows it when it "
                                       f"finishes. Meanwhile you can go back to any step and set up another job.",
                                parent=self)
            return False
        return True
