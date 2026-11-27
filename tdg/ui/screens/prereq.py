"""Step 1: prerequisite check (Python, database drivers, installed clients, project files)."""
from __future__ import annotations

from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from ...prereq import run_checks
from ..theme import stripe
from ..widgets import ERROR_FG, OK_FG, WARN_FG, StatRow, show_error
from .base import Screen

STATUS_TEXT = {"ok": "✓ OK", "warning": "! Warning", "missing": "✗ Missing"}
DRIVER_NAMES = ("Oracle driver", "Db2 driver", "SQL Server driver")


class PrereqScreen(Screen):
    def build(self) -> None:
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, wraplength=760, justify="left", text=(
            "Checks Python, the database driver for each database type, and any Oracle / Db2 client or server "
            "already installed on this machine. You only need the driver for the database you use; the others "
            "can stay red. Select an item to see how to fix it.")).pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Re-check", command=self.recheck).pack(side="right")
        self.tiles = StatRow(self, {"ok": "Ready", "warning": "Warnings", "missing": "Missing"})
        self.tiles.pack(fill="x", pady=(10, 0))

        paned = ttk.PanedWindow(self, orient="vertical")
        paned.pack(fill="both", expand=True, pady=(8, 0))
        table = ttk.Frame(paned)
        self.tree = ttk.Treeview(table, columns=("status", "detail", "mode"), show="tree headings", height=11)
        self.tree.heading("#0", text="Item")
        self.tree.heading("status", text="Status")
        self.tree.heading("detail", text="Detail")
        self.tree.heading("mode", text="Connects via")
        self.tree.column("#0", width=220, stretch=False)
        self.tree.column("status", width=80, stretch=False)
        self.tree.column("detail", width=420)
        self.tree.column("mode", width=320)
        self.tree.tag_configure("ok", foreground=OK_FG)
        self.tree.tag_configure("warning", foreground=WARN_FG)
        self.tree.tag_configure("missing", foreground=ERROR_FG)
        scroll = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(xscrollcommand=scroll.set)
        self.tree.pack(fill="both", expand=True)
        scroll.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>", self._select)
        paned.add(table, weight=3)

        guide = ttk.Frame(paned)
        bar = ttk.Frame(guide)
        bar.pack(fill="x")
        ttk.Label(bar, text="How to fix").pack(side="left")
        ttk.Button(bar, text="Copy", command=self._copy).pack(side="right")
        self.guide = ScrolledText(guide, height=10, wrap="word", font=("Consolas", 10))
        self.guide.pack(fill="both", expand=True)
        paned.add(guide, weight=2)
        self._results = []

    def on_show(self) -> None:
        if self.app_state.prereq_results is None:
            self.recheck()

    def recheck(self) -> None:
        self.app.worker.run("Checking prerequisites", lambda: run_checks(self.app_state.base_dir), self._show,
                            lambda exc, tb: show_error(self, "Prerequisite check failed", exc))

    def _show(self, results) -> None:
        self.app_state.prereq_results = results
        self._results = results
        self.tree.delete(*self.tree.get_children())
        first_problem = None
        for i, r in enumerate(results):
            iid = str(i)
            self.tree.insert("", "end", iid=iid, text=r.name, values=(STATUS_TEXT[r.status], r.detail, r.mode),
                             tags=(r.status,))
            if first_problem is None and not r.ok and r.guide:
                first_problem = iid
        stripe(self.tree)
        counts = {s: sum(1 for r in results if r.status == s) for s in STATUS_TEXT}
        self.tiles.display("ok", str(counts["ok"]), "good")
        self.tiles.display("warning", str(counts["warning"]), "warn" if counts["warning"] else "")
        self.tiles.display("missing", str(counts["missing"]), "bad" if counts["missing"] else "")
        if first_problem is not None:
            self.tree.selection_set(first_problem)
        else:
            self._set_guide("Everything needed is installed.")
        self.app.set_status("Prerequisite check finished")

    def _select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        r = self._results[int(sel[0])]
        self._set_guide(r.guide if r.guide else f"{r.name}: {r.detail}")

    def _set_guide(self, text: str) -> None:
        self.guide.configure(state="normal")
        self.guide.delete("1.0", "end")
        self.guide.insert("1.0", text)
        self.guide.configure(state="disabled")

    def _copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.guide.get("1.0", "end").strip())
        self.app.set_status("Copied to clipboard")

    def can_leave(self) -> bool:
        results = self.app_state.prereq_results
        if not results:
            messagebox.showinfo("Prerequisites", "Wait for the check to finish.", parent=self)
            return False
        python = [r for r in results if r.name == "Python"]
        if python and python[0].status == "missing":
            messagebox.showerror("Prerequisites", "This Python version is too old for the tool.", parent=self)
            return False
        drivers_ok = any(r.ok or r.status == "warning" for r in results if r.name.startswith(DRIVER_NAMES))
        if not drivers_ok:
            return messagebox.askyesno(
                "No database driver",
                "No database driver is ready, so you can only work offline (templates with a 'schema' block, "
                "CSV output). Continue anyway?", parent=self)
        return True
