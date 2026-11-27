"""The Jobs panel: every job of this window, running, waiting or finished, with Pause, Cancel, Log and Report."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from .job_manager import RunningJob
from .profile_ui import ProfileWindow, run_profile_note
from .theme import stripe
from .widgets import ERROR_FG, OK_FG, fit_window, show_error

REFRESH_MS = 500
COLUMNS = (("number", "#", 40), ("name", "Job", 220), ("kind", "Type", 130), ("status", "Status", 110),
           ("progress", "Done", 70), ("rows", "Rows", 110), ("rejected", "Rejected", 80), ("rate", "Rows/s", 80),
           ("elapsed", "Elapsed", 80))


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m {secs:02d}s"


class JobsWindow(tk.Toplevel):
    def __init__(self, parent, app) -> None:
        super().__init__(parent)
        self.app = app
        self.title("Jobs")
        fit_window(self, 1040, 460)
        self.minsize(560, 260)
        body = ttk.Frame(self, padding=10)
        body.pack(fill="both", expand=True)
        self.summary = ttk.Label(body, text="")
        self.summary.pack(anchor="w")
        frame = ttk.Frame(body)
        frame.pack(fill="both", expand=True, pady=6)
        self.tree = ttk.Treeview(frame, columns=[c for c, _, _ in COLUMNS], show="headings", selectmode="browse")
        for c, text, width in COLUMNS:
            self.tree.heading(c, text=text)
            self.tree.column(c, width=width, anchor="e" if c in ("number", "progress", "rows", "rejected", "rate",
                                                                   "elapsed") else "w")
        self.tree.tag_configure("failed", foreground=ERROR_FG)
        self.tree.tag_configure("done", foreground=OK_FG)
        scroll = ttk.Scrollbar(frame, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._buttons())
        self.tree.bind("<Double-1>", lambda e: self._log())
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        self.pause_btn = ttk.Button(bar, text="Pause", command=self._pause)
        self.pause_btn.pack(side="left")
        self.cancel_btn = ttk.Button(bar, text="Cancel", command=self._cancel)
        self.cancel_btn.pack(side="left", padx=6)
        self.log_btn = ttk.Button(bar, text="Log...", command=self._log)
        self.log_btn.pack(side="left")
        self.report_btn = ttk.Button(bar, text="Report", command=self._report)
        self.report_btn.pack(side="left", padx=6)
        self.profile_btn = ttk.Button(bar, text="Data profile...", command=self._profile)
        self.profile_btn.pack(side="left")
        ttk.Button(bar, text="Remove finished", command=self._remove).pack(side="right")
        ttk.Label(body, foreground="#57606a", wraplength=1000, justify="left", text=(
            "Each job has its own database connection and its own log. Jobs over the 'Most jobs at once' setting "
            "(Tools > Configuration) wait their turn. A job that writes to a table another running job is writing to "
            "is refused.")).pack(anchor="w", pady=(6, 0))
        self._refresh()

    def _selected(self) -> RunningJob | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return next((j for j in self.app.jobs.jobs if str(j.number) == selection[0]), None)

    def _refresh(self) -> None:
        if not self.winfo_exists():
            return
        jobs = self.app.jobs.jobs
        known = set(self.tree.get_children())
        for job in jobs:
            iid = str(job.number)
            _, rows, rejected = job.figures()
            fraction = job.fraction()
            spent = max(job.elapsed, 0.001)
            values = (job.number, job.name, job.kind, job.status_text(),
                      f"{100 * fraction:.0f}%" if fraction is not None and job.active else "",
                      f"{rows:,}", f"{rejected:,}", f"{rows / spent:,.0f}" if job.started else "",
                      _clock(job.elapsed) if job.started else "")
            tags = (job.status,) if job.status in ("failed", "done") else ()
            if iid in known:
                self.tree.item(iid, values=values, tags=tags)
                known.discard(iid)
            else:
                self.tree.insert("", "end", iid=iid, values=values, tags=tags)
        for iid in known:
            self.tree.delete(iid)
        running = len(self.app.jobs.running())
        waiting = sum(1 for j in jobs if j.status == "waiting")
        self.summary.configure(text=f"{running} running, {waiting} waiting, {len(jobs) - running - waiting} finished")
        self._buttons()
        self.after(REFRESH_MS, self._refresh)

    def _buttons(self) -> None:
        job = self._selected()
        active = job is not None and job.active
        self.pause_btn.state(["!disabled" if active and job.status == "running" else "disabled"])
        self.pause_btn.configure(text="Resume" if job is not None and job.pause.is_set() else "Pause")
        self.cancel_btn.state(["!disabled" if active else "disabled"])
        self.log_btn.state(["!disabled" if job is not None else "disabled"])
        done = job is not None and not active and job.report is not None
        self.report_btn.state(["!disabled" if done else "disabled"])
        self.profile_btn.state(["!disabled" if done and job.report.profiles else "disabled"])

    def _pause(self) -> None:
        job = self._selected()
        if job is not None and job.active:
            if job.pause.is_set():
                job.pause.clear()
            else:
                job.pause.set()

    def _cancel(self) -> None:
        job = self._selected()
        if job is not None:
            self.app.jobs.cancel(job)

    def _log(self) -> None:
        job = self._selected()
        if job is not None:
            JobLogWindow(self, self.app, job)

    def _report(self) -> None:
        job = self._selected()
        if job is None:
            return
        if job.error is not None:
            show_error(self, f"Job #{job.number} {job.name} failed", job.error, job.details, record=False)
        self.app.show_report(job)

    def _profile(self) -> None:
        job = self._selected()
        if job is not None and job.report is not None and job.report.profiles:
            ProfileWindow(self, job.report.profiles, run_profile_note(job.report))

    def _remove(self) -> None:
        self.app.jobs.remove_finished()


class JobLogWindow(tk.Toplevel):
    def __init__(self, parent, app, job: RunningJob) -> None:
        super().__init__(parent)
        self.app, self.job = app, job
        self.title(f"Job #{job.number} {job.name}: log")
        fit_window(self, 900, 500)
        self.text = ScrolledText(self, font=("Consolas", 9), state="disabled")
        self.text.pack(fill="both", expand=True)
        self.shown = 0
        self._refresh()

    def _refresh(self) -> None:
        if not self.winfo_exists():
            return
        lines, self.shown = self.app.jobs._handler.new_lines(self.job, self.shown)
        if lines:
            self.text.configure(state="normal")
            self.text.insert("end", "\n".join(lines) + "\n")
            self.text.see("end")
            self.text.configure(state="disabled")
        if self.job.active:
            self.after(REFRESH_MS, self._refresh)
