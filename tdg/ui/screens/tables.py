"""Step 3: pick tables (and which ones to clear before load). Metadata is read when you press Next."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from ...engine.dictionaries import DictionaryRegistry
from ...engine.hints import ColumnHints
from .settings import default_profile
from ..autoconfig import suggest_table
from ..defaults import load_defaults
from ..theme import stripe
from ..widgets import show_error
from .base import Screen

YES, NO = "☑", "☐"


class TablesScreen(Screen):
    def build(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="Schema").pack(side="left")
        self.schema = tk.StringVar()
        self.schema_box = ttk.Combobox(bar, textvariable=self.schema, state="readonly", width=28)
        self.schema_box.pack(side="left", padx=(4, 12))
        self.schema_box.bind("<<ComboboxSelected>>", lambda e: self._schema_changed())
        ttk.Label(bar, text="Filter").pack(side="left")
        self.filter = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.filter, width=24)
        entry.pack(side="left", padx=4)
        entry.bind("<Return>", lambda e: self.load_tables())
        ttk.Button(bar, text="Search", command=self.load_tables).pack(side="left")
        ttk.Button(bar, text="Select related tables", command=self.select_related).pack(side="right")

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, pady=8)
        self.tree = ttk.Treeview(frame, columns=("use", "clear", "rows", "parents"), show="tree headings")
        self.tree.heading("#0", text="Table")
        self.tree.heading("use", text="Generate")
        self.tree.heading("clear", text="Clear before load")
        self.tree.heading("rows", text="Rows now")
        self.tree.heading("parents", text="FK parents")
        self.tree.column("#0", width=320)
        for col, width in (("use", 80), ("clear", 120), ("rows", 100), ("parents", 360)):
            self.tree.column(col, width=width, anchor="center" if col in ("use", "clear") else "w")
        scroll = ttk.Scrollbar(frame, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", lambda e: self._toggle_selected("use"))
        ttk.Label(self, foreground="#57606a", text=(
            "Click the boxes to choose tables and whether to clear them first. Clearing only happens in load "
            "mode 'clear and insert' (Settings), after preview validation and a typed confirmation.")).pack(anchor="w")
        self.choice: dict[str, dict] = {}  # SCHEMA.TABLE -> {"use": bool, "clear": bool}
        self._loaded_for = None  # adapter whose schema list is in the combobox

    # --- data ---------------------------------------------------------------------------------

    def on_show(self) -> None:
        for t in self.app_state.template.get("tables", []):
            self.choice.setdefault(t["name"], {"use": True,
                                               "clear": bool(t.get("clear", {}).get("enabled"))})
        if self.app_state.offline or self.app_state.adapter is None:
            self.schema_box.configure(values=[])
            self._fill([(name, None) for name in self.choice])
            return
        adapter = self.app_state.adapter
        if self._loaded_for is not adapter:  # new connection: reload the schema list
            self._loaded_for = None
        wanted = self.app_state.schema
        if self._loaded_for is None and self.app_state.schemas:
            self._loaded_for = adapter
            self.schema_box.configure(values=self.app_state.schemas)
            self.schema.set(wanted or self.app_state.schemas[0])
            self.load_tables()
        elif self._loaded_for is None:
            def work():
                return adapter.list_schemas(), adapter.current_schema()

            def done(result):
                schemas, current = result
                self._loaded_for = adapter
                self.app_state.schemas = schemas
                self.schema_box.configure(values=schemas)
                pick = wanted if wanted in schemas else (current if current in schemas else
                                                         (schemas[0] if schemas else ""))
                self.schema.set(pick)
                self.app_state.schema = pick or None
                self.load_tables()

            self.app.worker.run("Reading schemas", work, done, lambda e, tb: show_error(self, "Schemas", e))
        else:
            if wanted and wanted != self.schema.get():  # changed on the Connect screen
                self.schema.set(wanted)
            self.load_tables()

    def _schema_changed(self) -> None:
        self.app_state.schema = self.schema.get() or None
        self.load_tables()

    def load_tables(self) -> None:
        adapter, schema = self.app_state.adapter, self.schema.get()
        if adapter is None or (not schema and "" not in (self.app_state.schemas or [])):  # "": an ODBC source
            return
        pattern = self.filter.get().strip().upper().replace("*", "%")
        pattern = f"%{pattern}%" if pattern and "%" not in pattern else (pattern or "%")

        def done(rows):
            listed = [(f"{s}.{t}", n) for s, t, n in rows]
            names = {name for name, _ in listed}
            extra = [(name, None) for name, c in self.choice.items() if c["use"] and name not in names]
            self._fill(extra + listed)

        self.app.worker.run(f"Listing tables in {schema}", lambda: adapter.list_tables(schema, pattern), done,
                            lambda e, tb: show_error(self, "Tables", e))

    def _fill(self, rows) -> None:
        self.tree.delete(*self.tree.get_children())
        for name, count in rows:
            c = self.choice.get(name, {"use": False, "clear": False})
            spec = self.app_state.specs.get(name.upper())
            parents = ", ".join(fk.ref_table for fk in spec.foreign_keys) if spec else ""
            self.tree.insert("", "end", iid=name, text=name, values=(
                YES if c["use"] else NO, YES if c["clear"] else NO, "" if count is None else f"{int(count):,}",
                parents))
        stripe(self.tree)

    def _set(self, name: str, key: str, value: bool) -> None:
        c = self.choice.setdefault(name, {"use": False, "clear": False})
        c[key] = value
        if key == "clear" and value:
            c["use"] = True
        if key == "use" and not value:
            c["clear"] = False
        if self.tree.exists(name):
            self.tree.set(name, "use", YES if c["use"] else NO)
            self.tree.set(name, "clear", YES if c["clear"] else NO)
        self.app.invalidate_from(3)

    def _click(self, event) -> None:
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        item, column = self.tree.identify_row(event.y), self.tree.identify_column(event.x)
        key = {"#1": "use", "#2": "clear"}.get(column)
        if item and key:
            self._set(item, key, not self.choice.get(item, {}).get(key, False))

    def _toggle_selected(self, key: str) -> None:
        for item in self.tree.selection():
            self._set(item, key, not self.choice.get(item, {}).get(key, False))

    def select_related(self) -> None:
        adapter = self.app_state.adapter
        chosen = [n for n, c in self.choice.items() if c["use"]]
        if adapter is None or not chosen:
            return

        def work():
            parents = set()
            for name in chosen:
                schema, table = adapter.resolve(self.app_state.mapped_name(name))
                parents |= {fk.ref_table for fk in adapter.get_foreign_keys(schema, table)}
            return sorted(parents - set(chosen))

        def done(parents):
            for p in parents:
                self._set(p, "use", True)
            if parents:
                self._fill([(n, None) for n in parents] + [(i, None) for i in self.tree.get_children()
                                                          if i not in parents])
            self.app.set_status(f"Added {len(parents)} parent table(s)" if parents else "No missing parent tables")

        self.app.worker.run("Finding related tables", work, done, lambda e, tb: show_error(self, "Related", e))

    # --- leaving ---------------------------------------------------------------------------------

    def leave(self, proceed) -> None:
        chosen = [n for n, c in self.choice.items() if c["use"]]
        if not chosen:
            messagebox.showinfo("Tables", "Choose at least one table.", parent=self)
            return
        template = self.app_state.template
        existing = {t["name"].upper(): t for t in template.get("tables", [])}
        missing = [n for n in chosen if n.upper() not in self.app_state.specs and
                   not (self.app_state.offline and existing.get(n.upper(), {}).get("schema") is not None)]
        adapter = self.app_state.adapter
        hints = ColumnHints(self.app_state.base_dir / "config" / "column_hints.csv")
        rows_per_table = load_defaults(self.app_state.base_dir)["rows_per_table"]  # Tools > Configuration

        def work():
            return {n.upper(): adapter.get_table_spec(self.app_state.mapped_name(n)) for n in missing}

        def done(specs):
            self.app_state.specs.update(specs)
            tables = []
            for name in chosen:
                entry = existing.get(name.upper())
                if entry is None:
                    entry = suggest_table(self.app_state.specs[name.upper()], hints, rows_per_table)
                entry.setdefault("clear", {"enabled": False, "scope": "all", "method": "auto"})
                entry["clear"]["enabled"] = self.choice[name]["clear"]
                tables.append(entry)
            template["tables"] = tables
            if not template.get("dictionary_profile"):
                profiles = DictionaryRegistry(self.app_state.base_dir / "dictionaries").ids()
                template["dictionary_profile"] = default_profile(profiles, template.get("country"))
                self.app._refresh_context()
            if any(t["clear"]["enabled"] for t in tables) and template.get("load_mode") == "insert":
                template["load_mode"] = "clear_and_insert"
            proceed()

        if missing and adapter is None:
            show_error(self, "Tables", "Metadata is missing for: " + ", ".join(missing))
            return
        self.app.worker.run("Reading table metadata", work, done, lambda e, tb: show_error(self, "Metadata", e))
