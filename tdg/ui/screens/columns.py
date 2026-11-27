"""Step 4: per table, choose columns, their generation policy and parameters, plus table options and rules."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from ...engine.errors import ConfigError
from ...engine.hints import ColumnHints
from ...engine.job import parse_size
from ...engine.model import TableSpec
from ...engine.policies import REGISTRY
from ...engine.presets import PresetLibrary, apply_preset
from ...engine.rules_text import format_rules, parse_rules
from ..presets_ui import PresetChooser, presets_path
from ..autoconfig import _fallback, suggest_column
from ..forms import config_from_values
from ..regex_editor import RegexEditor
from ..widgets import ParamForm, ScrollFrame, edit_cell, show_error
from .base import Screen

YES, NO, LOCKED = "☑", "☐", "—"
ENTITY_POLICIES = {pid for pid, cls in REGISTRY.items() if cls.entity_kind}


class TableTab(ttk.Frame):
    def __init__(self, parent, screen: "ColumnsScreen", entry: dict, spec: TableSpec, others: list[str]) -> None:
        super().__init__(parent, padding=6)
        self.screen = screen
        self.entry = entry
        self.spec = spec
        self.configs: dict[str, dict] = {k: dict(v) for k, v in entry.get("columns", {}).items()}
        self.current: str | None = None
        self.hints = screen.hints
        self._build_options(others)
        self._build_grid()
        self._build_rules()
        self.refresh_all()

    # --- table options -----------------------------------------------------------------------------

    def _build_options(self, others: list[str]) -> None:
        box = ttk.Frame(self)
        box.pack(fill="x")
        e = self.entry
        cpp = e.get("children_per_parent") or [1, 3]
        cpp = cpp if isinstance(cpp, list) else [cpp, cpp]
        clear = e.get("clear") or {}
        self.rows = tk.StringVar(value=str(e.get("rows") or 1000))
        self.parent = tk.StringVar(value=e.get("driving_parent") or "")
        self.cmin, self.cmax = tk.StringVar(value=str(cpp[0])), tk.StringVar(value=str(cpp[1]))
        self.entity_source = tk.StringVar(value=", ".join(f"{g}={c}" for g, c in (e.get("entity_source") or {}).items()))
        self.accepted = tk.StringVar(value=", ".join(e.get("accepted_checks") or []))
        self.reseed = tk.BooleanVar(value=bool(e.get("reseed_identity")))
        self.table_seed = tk.StringVar(value="" if e.get("seed") is None else str(e.get("seed")))
        self.file_size = tk.StringVar(value=e.get("file_size") or "")
        self.scope = tk.StringVar(value=clear.get("scope", "all"))
        self.method = tk.StringVar(value=clear.get("method", "auto"))

        r1 = ttk.Frame(box)
        r1.pack(fill="x", pady=2)
        ttk.Label(r1, text="Rows").pack(side="left")
        ttk.Spinbox(r1, from_=0, to=100_000_000, increment=100, textvariable=self.rows, width=10).pack(side="left",
                                                                                                    padx=(4, 16))
        ttk.Label(r1, text="or per parent row of").pack(side="left")
        ttk.Combobox(r1, textvariable=self.parent, values=[""] + others, state="readonly", width=28).pack(
            side="left", padx=4)
        ttk.Label(r1, text="children min").pack(side="left")
        ttk.Spinbox(r1, from_=0, to=1000, textvariable=self.cmin, width=5).pack(side="left", padx=4)
        ttk.Label(r1, text="max").pack(side="left")
        ttk.Spinbox(r1, from_=0, to=1000, textvariable=self.cmax, width=5).pack(side="left", padx=4)
        ttk.Label(r1, text="Table seed (empty = job seed)").pack(side="left", padx=(16, 0))
        ttk.Entry(r1, textvariable=self.table_seed, width=12).pack(side="left", padx=4)

        size_row = ttk.Frame(box)
        size_row.pack(fill="x", pady=2)
        ttk.Label(size_row, text="File size").pack(side="left")
        ttk.Entry(size_row, textvariable=self.file_size, width=12).pack(side="left", padx=4)
        ttk.Label(size_row, foreground="#57606a", text="e.g. 500 MB or 2 GB. File only mode: replaces Rows, and the file "
                                                       "ends just over this size. Leave empty to use Rows.").pack(side="left")

        r2 = ttk.Frame(box)
        r2.pack(fill="x", pady=2)
        ttk.Label(r2, text="Entity from parent (group=FK column)").pack(side="left")
        ttk.Entry(r2, textvariable=self.entity_source, width=24).pack(side="left", padx=(4, 16))
        ttk.Label(r2, text="Accepted checks").pack(side="left")
        ttk.Entry(r2, textvariable=self.accepted, width=20).pack(side="left", padx=(4, 16))
        if clear.get("enabled"):
            ttk.Label(r2, text="Clear scope").pack(side="left")
            ttk.Combobox(r2, textvariable=self.scope, values=["all", "tdg_rows"], state="readonly", width=9).pack(
                side="left", padx=4)
            ttk.Label(r2, text="method").pack(side="left")
            ttk.Combobox(r2, textvariable=self.method, values=["auto", "truncate", "delete"], state="readonly",
                         width=9).pack(side="left", padx=4)
            ttk.Checkbutton(r2, text="Reset identity", variable=self.reseed).pack(side="left", padx=8)

    # --- column grid and parameter panel -----------------------------------------------------------

    def _build_grid(self) -> None:
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, pady=6)
        left = ttk.Frame(paned)
        cols = ("inc", "type", "len", "null", "key", "policy", "entity")
        self.tree = ttk.Treeview(left, columns=cols, show="tree headings", selectmode="browse")
        for c, title, width in (("#0", "Column", 180), ("inc", "Include", 60), ("type", "Type", 110),
                                ("len", "Length", 60), ("null", "Null", 45), ("key", "Key", 60),
                                ("policy", "Policy", 140), ("entity", "Entity", 90)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width, anchor="w" if c in ("#0", "policy", "entity", "type") else "center")
        self.tree.tag_configure("locked", foreground="#8c959f")
        self.tree.tag_configure("off", foreground="#57606a")
        scroll = ttk.Scrollbar(left, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<Double-1>", self._double)
        self.tree.bind("<<TreeviewSelect>>", self._selected)
        paned.add(left, weight=3)

        right = ttk.Frame(paned, padding=(8, 0))
        self.panel_title = ttk.Label(right, text="Select a column", font=("Segoe UI", 10, "bold"))
        self.panel_title.pack(anchor="w")
        pick = ttk.Frame(right)
        pick.pack(fill="x", pady=(6, 0))
        pick.columnconfigure(1, weight=1)
        ttk.Label(pick, text="Policy").grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.policy_var = tk.StringVar()
        self.policy_box = ttk.Combobox(pick, textvariable=self.policy_var, state="disabled",
                                       values=[f"{pid} - {REGISTRY[pid].label}" for pid in sorted(REGISTRY)])
        self.policy_box.grid(row=0, column=1, sticky="ew")
        self.policy_box.bind("<<ComboboxSelected>>", lambda e: self._policy_chosen())
        ttk.Label(pick, text="Entity group").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=(4, 0))
        self.entity_var = tk.StringVar()
        self.entity_box = ttk.Combobox(pick, textvariable=self.entity_var, state="disabled")
        self.entity_box.grid(row=1, column=1, sticky="ew", pady=(4, 0))
        self.entity_box.bind("<<ComboboxSelected>>", lambda e: self.apply_current())
        self.entity_box.bind("<Return>", lambda e: self.apply_current())
        actions = ttk.Frame(right)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="Apply", command=self.apply_current).pack(side="right")
        ttk.Button(actions, text="Regex editor...", command=self.open_regex_editor).pack(side="left")
        presets = ttk.Frame(right)
        presets.pack(fill="x", pady=(4, 0))
        ttk.Button(presets, text="Apply preset...", command=self.choose_preset).pack(side="left")
        ttk.Button(presets, text="Save as preset...", command=self.save_preset).pack(side="left", padx=4)
        ttk.Separator(right).pack(fill="x", pady=6)
        self.form_area = ScrollFrame(right)
        self.form_area.pack(fill="both", expand=True)
        self.form = ParamForm(self.form_area.inner)
        self.form.pack(fill="x", padx=(0, 6))
        paned.add(right, weight=2)

        pk = {c.upper() for c in self.spec.primary_key}
        uk = {c.upper() for k in self.spec.unique_keys for c in k}
        fk = {c.upper() for f in self.spec.foreign_keys for c in f.columns}
        for col in self.spec.columns:
            keys = "/".join(k for k, s in (("PK", pk), ("UK", uk), ("FK", fk)) if col.key in s)
            length = col.length if col.length else (f"{col.precision},{col.scale or 0}" if col.precision else "")
            self.tree.insert("", "end", iid=col.name, text=col.name, values=(
                "", col.type, length, "Y" if col.nullable else "N", keys, "", ""))

    def refresh_row(self, name: str) -> None:
        col = self.spec.find(name)
        cfg = self.configs.get(name)
        if not col.insertable or not col.supported:
            reason = col.generated or ("identity" if not col.insertable else "unsupported type")
            self.tree.item(name, tags=("locked",))
            self.tree.set(name, "inc", LOCKED)
            self.tree.set(name, "policy", f"({reason})")
            return
        self.tree.item(name, tags=() if cfg else ("off",))
        self.tree.set(name, "inc", YES if cfg else NO)
        self.tree.set(name, "policy", cfg["policy"] if cfg else ("required!" if col.needs_value else ""))
        entity = cfg.get("entity", "default") if cfg and cfg["policy"] in ENTITY_POLICIES else ""
        self.tree.set(name, "entity", entity)

    def refresh_all(self) -> None:
        for col in self.spec.columns:
            self.refresh_row(col.name)

    def _include(self, name: str, on: bool) -> None:
        col = self.spec.find(name)
        if on:
            fks = {f.columns[0].upper(): f for f in self.spec.foreign_keys if len(f.columns) == 1}
            single_pk = len(self.spec.primary_key) == 1 and col.key == self.spec.primary_key[0].upper()
            self.configs[name] = (suggest_column(col, self.hints, fks.get(col.key), single_pk) or _fallback(col))
        else:
            if col.needs_value and not messagebox.askyesno(
                    "Required column", f"{name} is NOT NULL without a default; the run will be blocked unless it is "
                    "included. Exclude it anyway?", parent=self):
                return
            self.configs.pop(name, None)
        self.refresh_row(name)
        if self.current == name:
            self._load_panel(name)
        self.screen.app.invalidate_from(4)

    def _click(self, event) -> None:
        if self.tree.identify_region(event.x, event.y) != "cell" or self.tree.identify_column(event.x) != "#1":
            return
        name = self.tree.identify_row(event.y)
        col = self.spec.find(name) if name else None
        if col is None or not col.insertable or not col.supported:
            return
        self.apply_current(quiet=True)
        self._include(name, name not in self.configs)

    def _double(self, event) -> None:
        name, column = self.tree.identify_row(event.y), self.tree.identify_column(event.x)
        if not name or name not in self.configs:
            return
        if column == "#6":
            edit_cell(self.tree, name, "policy", lambda value: self.set_policy(name, value), sorted(REGISTRY))
        elif column == "#7" and self.configs[name]["policy"] in ENTITY_POLICIES:
            def commit_entity(value: str) -> None:
                value = value.strip()
                if value and value != "default":
                    self.configs[name]["entity"] = value
                else:
                    self.configs[name].pop("entity", None)
                self.refresh_row(name)
                self.screen.app.invalidate_from(4)
            edit_cell(self.tree, name, "entity", commit_entity)

    def _selected(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel or sel[0] == self.current:
            return
        if not self.apply_current(quiet=False):
            return
        self._load_panel(sel[0])

    def _groups(self) -> list[str]:
        groups = {"default"} | {c.get("entity", "default") for c in self.configs.values()
                                if c.get("policy") in ENTITY_POLICIES}
        groups |= set((self.entry.get("entity_source") or {}).keys())
        return sorted(groups)

    def _load_panel(self, name: str) -> None:
        self.current = name
        cfg = self.configs.get(name)
        if cfg is None:
            self.form.clear()
            self.policy_var.set("")
            self.entity_var.set("")
            self.policy_box.configure(state="disabled")
            self.entity_box.configure(state="disabled")
            col = self.spec.find(name)
            hint = "click the Include box to generate it" if col and col.insertable and col.supported else \
                "filled by the database or unsupported type"
            self.panel_title.configure(text=f"{name}: not generated ({hint})")
            return
        pid = cfg["policy"]
        self.panel_title.configure(text=f"{name}: {REGISTRY[pid].label}")
        self.policy_box.configure(state="readonly")
        self.policy_var.set(f"{pid} - {REGISTRY[pid].label}")
        if pid in ENTITY_POLICIES:
            self.entity_box.configure(state="normal", values=self._groups())
            self.entity_var.set(cfg.get("entity", "default"))
        else:
            self.entity_box.configure(state="disabled")
            self.entity_var.set("")
        self.form.set_policy(pid, cfg)
        self.form_area.to_top()

    def _policy_chosen(self) -> None:
        if self.current:
            self.set_policy(self.current, self.policy_var.get().split(" - ", 1)[0].strip())

    def set_policy(self, name: str, pid: str) -> None:
        """Switch a column to another policy (parameters start from that policy's defaults)."""
        if name not in self.configs or pid not in REGISTRY or self.configs[name].get("policy") == pid:
            return
        entity = self.configs[name].get("entity")
        self.configs[name] = {"policy": pid, **({"entity": entity} if entity and pid in ENTITY_POLICIES else {})}
        self.refresh_row(name)
        self._load_panel(name)
        self.screen.app.invalidate_from(4)

    # --- presets ---------------------------------------------------------------------------------------

    def choose_preset(self) -> None:
        name = self.current
        col = self.spec.find(name) if name else None
        if col is None or not col.insertable or not col.supported:
            messagebox.showinfo("Apply preset", "Select a column that can be generated first.", parent=self)
            return
        if not self.apply_current():
            return

        def picked(preset) -> None:
            self.configs[name] = apply_preset(preset, self.configs.get(name))
            self.refresh_row(name)
            self._load_panel(name)
            self.screen.app.invalidate_from(4)
            self.screen.app.set_status(f"Applied preset {preset.name!r} to {name}; Preview checks it fits the column")

        PresetChooser(self, self.screen.app_state.base_dir, name, picked)

    def save_preset(self) -> None:
        name = self.current
        if not name or name not in self.configs:
            messagebox.showinfo("Save as preset", "Select an included column first.", parent=self)
            return
        if not self.apply_current():
            return
        cfg = self.configs[name]
        preset_name = simpledialog.askstring("Save as preset", f"Name for this {REGISTRY[cfg['policy']].label} "
                                             f"configuration (e.g. 'Indian full name'):", parent=self)
        if not preset_name or not preset_name.strip():
            return
        description = simpledialog.askstring("Save as preset", "Description (optional):", parent=self) or ""
        try:
            library = PresetLibrary(presets_path(self.screen.app_state.base_dir))
            if library.get(preset_name.strip()) and not messagebox.askyesno(
                    "Save as preset", f"Replace the existing preset {preset_name.strip()!r}?", parent=self):
                return
            library.put(preset_name, cfg, description)
            library.save()
        except (OSError, ConfigError) as exc:
            show_error(self, "Save as preset", exc)
            return
        self.screen.app.set_status(f"Saved preset {preset_name.strip()!r} to config/presets.json")

    def open_regex_editor(self) -> None:
        """Edit the current column's pattern; switches the column to the regex policy on 'Use'."""
        name = self.current
        if not name or name not in self.configs:
            messagebox.showinfo("Regex editor", "Select an included column first.", parent=self)
            return
        col = self.spec.find(name)
        current = self.form.vars.get("pattern").get() if "pattern" in self.form.vars else ""

        def use(pattern: str) -> None:
            self.set_policy(name, "regex")
            self.form.vars["pattern"].set(pattern)
            self.apply_current()

        rows = self.rows.get().strip()
        unique = bool(self.configs[name].get("unique")) or col.key in {c.upper() for c in self.spec.primary_key}
        RegexEditor(self, self.screen.app_state.base_dir, pattern=current, column_length=col.length,
                    rows=int(rows) if unique and rows.isdigit() else None, on_use=use)

    def apply_current(self, quiet: bool = False) -> bool:
        name = self.current
        if not name or name not in self.configs or self.form.policy_id is None:
            return True
        entity = self.configs[name].get("entity")
        if self.form.policy_id in ENTITY_POLICIES and str(self.entity_box.cget("state")) != "disabled":
            entity = self.entity_var.get().strip() or "default"
        try:
            cfg = config_from_values(self.form.policy_id, self.form.values(), entity)
        except ConfigError as exc:
            if not quiet:
                show_error(self, f"{self.entry['name']}.{name}", exc)
            return False
        if cfg != self.configs[name]:
            self.configs[name] = cfg
            self.screen.app.invalidate_from(4)
        self.refresh_row(name)
        return True

    # --- rules ---------------------------------------------------------------------------------------

    def _build_rules(self) -> None:
        box = ttk.LabelFrame(self, text="Conditional rules (first matching rule per column wins)", padding=4)
        box.pack(fill="x")
        bar = ttk.Frame(box)
        bar.pack(fill="x")
        ttk.Label(bar, foreground="#57606a", text=(
            "WHEN STATUS != 'CLOSED' THEN CLOSED_ON = NULL      "
            "WHEN COUNTRY = 'IN' THEN NATIONAL_ID USE policy=regex pattern=[A-Z]{5}[0-9]{4}[A-Z]")).pack(side="left")
        ttk.Button(bar, text="Check", command=lambda: self.check_rules(show=True)).pack(side="right")
        ttk.Button(bar, text="Add example", command=self._rule_example).pack(side="right", padx=4)
        self.rules = tk.Text(box, height=5, font=("Consolas", 10), undo=True, wrap="none")
        self.rules.pack(fill="x")
        self.rules.tag_configure("bad", background="#ffebe9")
        self.rules_status = ttk.Label(box, text="")
        self.rules_status.pack(anchor="w")
        self.rules.insert("1.0", format_rules(self.entry.get("rules") or []))
        self.rules.bind("<KeyRelease>", lambda e: self.rules.tag_remove("bad", "1.0", "end"))

    def _rule_example(self) -> None:
        names = [c.name for c in self.spec.columns if c.name in self.configs]
        target = names[-1] if names else "COLUMN"
        cond = names[0] if names else "OTHER_COLUMN"
        text = self.rules.get("1.0", "end").rstrip()
        self.rules.delete("1.0", "end")
        self.rules.insert("1.0", (text + "\n" if text else "") + f"WHEN {cond} IS NULL THEN {target} = NULL")

    def check_rules(self, show: bool = False):
        """Parse the editor text; mark bad lines. Returns the rules, or None when there are errors."""
        self.rules.tag_remove("bad", "1.0", "end")
        rules, errors = parse_rules(self.rules.get("1.0", "end"), {c.name for c in self.spec.columns})
        for err in errors:
            self.rules.tag_add("bad", f"{err.line}.0", f"{err.line}.end")
        if errors:
            self.rules_status.configure(text="; ".join(str(e) for e in errors[:3]), foreground="#cf222e")
            if show:
                show_error(self, f"{self.entry['name']}: rules", "\n".join(str(e) for e in errors))
            return None
        count = sum(len(r["then"]) for r in rules)
        self.rules_status.configure(text=f"{count} rule(s) OK" if count else "", foreground="#1a7f37")
        return rules

    # --- write back ------------------------------------------------------------------------------------

    def save(self, strict: bool = False) -> bool:
        """Write the tab into the template entry. strict=True reports problems and returns False."""
        ok = self.apply_current(quiet=not strict)
        e = self.entry
        e["columns"] = {c.name: self.configs[c.name] for c in self.spec.columns if c.name in self.configs}
        try:
            if self.parent.get():
                e["driving_parent"] = self.parent.get()
                lo, hi = int(self.cmin.get()), int(self.cmax.get())
                if not 0 <= lo <= hi:
                    raise ConfigError("children per parent: need 0 <= min <= max")
                e["children_per_parent"] = [lo, hi]
                e.pop("rows", None)
            else:
                e.pop("driving_parent", None)
                e.pop("children_per_parent", None)
                e["rows"] = int(self.rows.get())
            size_text = self.file_size.get().strip()
            if size_text:
                if self.parent.get():
                    raise ConfigError("File size is for a table with its own row count; set it on the parent table")
                parse_size(size_text)
                e["file_size"] = size_text
            else:
                e.pop("file_size", None)
            source = {}
            for part in self.entity_source.get().split(","):
                if part.strip():
                    group, sep, col = part.partition("=")
                    if not sep:
                        raise ConfigError("Entity from parent: use group=FK_COLUMN, e.g. customer=CUST_ID")
                    source[group.strip()] = col.strip().upper()
            e["entity_source"] = source
            e["accepted_checks"] = [c.strip().upper() for c in self.accepted.get().split(",") if c.strip()]
            e["reseed_identity"] = self.reseed.get()
            seed_text = self.table_seed.get().strip()
            if seed_text:
                if not seed_text.lstrip("-").isdigit():
                    raise ConfigError("Table seed must be a whole number (or empty to use the job seed)")
                e["seed"] = int(seed_text)
            else:
                e.pop("seed", None)
            e.setdefault("clear", {"enabled": False})
            e["clear"]["scope"], e["clear"]["method"] = self.scope.get(), self.method.get()
            rules = self.check_rules(show=False)
            if rules is None:
                raise ConfigError("Fix the conditional rules: " + self.rules_status.cget("text"))
            e["rules"] = rules
        except (ValueError, ConfigError) as exc:
            if strict:
                show_error(self, f"{e['name']}: table options", exc)
            return False
        return ok


class ColumnsScreen(Screen):
    def build(self) -> None:
        self.hints = None
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True)
        ttk.Label(self, foreground="#57606a", text=(
            "Click Include to toggle a column; double-click Policy or Entity to change them; edit parameters on the "
            "right and press Apply. Columns in the same entity group share one person/address per row.")).pack(
            anchor="w", pady=(4, 0))
        self.tabs: list[TableTab] = []

    def on_show(self) -> None:
        self.hints = ColumnHints(self.app_state.base_dir / "config" / "column_hints.csv")
        for child in self.notebook.winfo_children():
            child.destroy()
        self.tabs = []
        specs = self.app_state.all_specs()
        names = [t["name"] for t in self.app_state.template.get("tables", [])]
        if not names:
            frame = ttk.Frame(self.notebook, padding=16)
            ttk.Label(frame, font=("Segoe UI", 11), text=(
                "No tables in the job yet. Go back to Tables, tick 'Generate' for the tables you want, "
                "and press Next.")).pack(anchor="w")
            self.notebook.add(frame, text="No tables")
            return
        for entry in self.app_state.template.get("tables", []):
            spec = specs.get(entry["name"].upper())
            if spec is None:
                frame = ttk.Frame(self.notebook, padding=12)
                ttk.Label(frame, text="No metadata for this table; go back to Tables.").pack(anchor="w")
                self.notebook.add(frame, text=entry["name"])
                continue
            tab = TableTab(self.notebook, self, entry, spec, [n for n in names if n != entry["name"]])
            self.notebook.add(tab, text=entry["name"])
            self.tabs.append(tab)

    def save(self) -> None:
        for tab in self.tabs:
            tab.save(strict=False)

    def can_leave(self) -> bool:
        for tab in self.tabs:
            if not tab.save(strict=True):
                self.notebook.select(tab)
                return False
        return True
