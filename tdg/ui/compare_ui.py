"""File > Compare data: two tables, two files, or a file and a table, in a window of its own."""
from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from ..adapters import create_adapter
from ..compare import CompareResult, FileSide, TableSide, compare, write_report
from ..connections import resolve_password
from ..engine.errors import ConfigError, TdgError
from ..engine.flatfile import FlatFileFormat
from .flatfile_ui import FILE_TYPES, FormatDialog
from .theme import stripe
from .widgets import ERROR_FG, OK_FG, StatRow, show_error
from .widgets import fit_window, scrolling_body

DEFAULT_MAX_ROWS = "100000"


class SidePanel(ttk.LabelFrame):
    """One side of the comparison: a table on a saved connection, or a flat file."""

    def __init__(self, parent, window, title: str) -> None:
        super().__init__(parent, text=title, padding=8)
        self.window = window
        self.app = window.app
        self.adapter = None
        self.fmt = FlatFileFormat()
        self.kind = tk.StringVar(value="table")
        self.v = {k: tk.StringVar() for k in ("profile", "password", "schema", "table", "path", "where")}
        self.columnconfigure(1, weight=1)

        kinds = ttk.Frame(self)
        kinds.grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(kinds, text="Database table", value="table", variable=self.kind,
                        command=self._kind_changed).pack(side="left")
        ttk.Radiobutton(kinds, text="Flat file", value="file", variable=self.kind,
                        command=self._kind_changed).pack(side="left", padx=10)

        self.table_box = ttk.Frame(self)
        self.table_box.grid(row=1, column=0, columnspan=3, sticky="ew", pady=4)
        self.table_box.columnconfigure(1, weight=1)
        names = sorted(n for n, p in self.app.state.profiles.items() if p.db_type != "flatfile")
        current = self.app.state.profile
        if current is not None and current.db_type != "flatfile" and current.name not in names:
            names.insert(0, current.name)
        ttk.Label(self.table_box, text="Connection").grid(row=0, column=0, sticky="w")
        ttk.Combobox(self.table_box, textvariable=self.v["profile"], values=names, state="readonly"
                     ).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(self.table_box, text="Connect", command=self.connect).grid(row=0, column=2)
        ttk.Label(self.table_box, text="Password").grid(row=1, column=0, sticky="w")
        ttk.Entry(self.table_box, textvariable=self.v["password"], show="*").grid(row=1, column=1, sticky="ew", padx=4,
                                                                                  pady=2)
        ttk.Label(self.table_box, text="Schema").grid(row=2, column=0, sticky="w")
        self.schema_box = ttk.Combobox(self.table_box, textvariable=self.v["schema"], state="readonly")
        self.schema_box.grid(row=2, column=1, sticky="ew", padx=4, pady=2)
        self.schema_box.bind("<<ComboboxSelected>>", lambda e: self.load_tables())
        ttk.Label(self.table_box, text="Table").grid(row=3, column=0, sticky="w")
        self.tables_box = ttk.Combobox(self.table_box, textvariable=self.v["table"])
        self.tables_box.grid(row=3, column=1, sticky="ew", padx=4, pady=2)
        if current is not None and current.name in names:
            self.v["profile"].set(current.name)

        self.file_box = ttk.Frame(self)
        self.file_box.grid(row=1, column=0, columnspan=3, sticky="ew", pady=4)
        self.file_box.columnconfigure(1, weight=1)
        ttk.Label(self.file_box, text="File").grid(row=0, column=0, sticky="w")
        ttk.Entry(self.file_box, textvariable=self.v["path"]).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(self.file_box, text="Browse...", command=self._browse).grid(row=0, column=2)
        ttk.Button(self.file_box, text="File format...", command=self._edit_format).grid(row=1, column=1, sticky="w",
                                                                                         padx=4, pady=2)

        self.where_label = ttk.Label(self, text="")
        self.where_label.grid(row=2, column=0, columnspan=3, sticky="w")
        ttk.Entry(self, textvariable=self.v["where"]).grid(row=3, column=0, columnspan=3, sticky="ew")
        self._kind_changed()

    def _kind_changed(self) -> None:
        if self.kind.get() == "table":
            self.file_box.grid_remove()
            self.table_box.grid()
            self.where_label.configure(text="Filter (SQL WHERE condition, optional), e.g. COUNTRY_CODE = 'IN'")
        else:
            self.table_box.grid_remove()
            self.file_box.grid()
            self.where_label.configure(text="Filter (optional), e.g. CITY = 'Chennai' AND AMOUNT > 100")
        self.window.columns_stale()

    def _browse(self) -> None:
        path = filedialog.askopenfilename(parent=self, filetypes=FILE_TYPES)
        if path:
            self.v["path"].set(path)
            self.window.columns_stale()

    def _edit_format(self) -> None:
        def chosen(fmt: FlatFileFormat) -> None:
            self.fmt = fmt
            self.window.columns_stale()

        FormatDialog(self, self.fmt, chosen, sample=self.v["path"].get().strip())

    # --- database ------------------------------------------------------------------------------------

    def connect(self) -> None:
        state = self.app.state
        name = self.v["profile"].get()
        profile = state.profile if state.profile is not None and state.profile.name == name else state.profiles.get(name)
        if profile is None:
            self.window.say("Choose a connection (saved profiles come from the Connect step).", error=True)
            return
        password = self.v["password"].get()
        if not password and state.profile is not None and state.profile.name == name:
            password = state.profile.password
        if not password:
            try:
                password = resolve_password(profile, prompt=False)
            except ConfigError as exc:
                self.window.say(f"{exc}. Or type it in the Password field.", error=True)
                return
        copy = type(profile).from_dict(profile.name, profile.to_dict())
        copy.password = password
        old = self.adapter

        def work():
            if old is not None:
                old.close()
            adapter = create_adapter(copy)
            adapter.connect()
            return adapter, adapter.list_schemas(), adapter.current_schema()

        def done(result):
            if not self.winfo_exists():
                result[0].close()
                return
            self.adapter, schemas, current = result
            self.schema_box.configure(values=schemas)
            self.v["schema"].set(current if current in schemas else (schemas[0] if schemas else ""))
            self.window.say(f"Connected to {name}.")
            self.load_tables()

        self.window.run(f"Connecting to {name}", work, done)

    def load_tables(self) -> None:
        adapter, schema = self.adapter, self.v["schema"].get()
        if adapter is None:
            return

        def done(rows):
            if self.winfo_exists():
                self.tables_box.configure(values=[t for _, t, _ in rows])

        self.window.run("Listing tables", lambda: adapter.list_tables(schema), done)
        self.window.columns_stale()

    # --- the side to compare -------------------------------------------------------------------------

    def side(self):
        """UI thread: a TableSide or FileSide. Raises TdgError when the side is not filled in."""
        where = self.v["where"].get()
        if self.kind.get() == "file":
            path = self.v["path"].get().strip()
            if not path:
                raise ConfigError(f"{self.cget('text')}: choose a file")
            return lambda: FileSide(Path(path), self.fmt, where)
        adapter, schema, table = self.adapter, self.v["schema"].get(), self.v["table"].get().strip()
        if adapter is None:
            raise ConfigError(f"{self.cget('text')}: choose a connection and press Connect")
        if not table:
            raise ConfigError(f"{self.cget('text')}: choose a table")
        return lambda: TableSide(adapter, f"{schema}.{table}" if schema else table, where)

    def close_adapter(self) -> None:
        adapter, self.adapter = self.adapter, None
        if adapter is not None:
            threading.Thread(target=adapter.close, daemon=True).start()


class CompareWindow(tk.Toplevel):
    def __init__(self, parent, app) -> None:
        super().__init__(parent)
        self.app = app
        self.title("Compare data")
        fit_window(self, 1180, 860)
        self.minsize(480, 320)
        self.cancel_event = threading.Event()
        self.result_data: CompareResult | None = None
        self.protocol("WM_DELETE_WINDOW", self.close)

        body = scrolling_body(self, padding=10)
        self.status = ttk.Label(body, text="1. Choose both sides.  2. Load columns.  3. Check the key.  4. Compare.",
                                wraplength=1120, justify="left")
        self.columns_note = None  # created below; the panels call columns_stale() while they are built
        sides = ttk.Frame(body)
        sides.pack(fill="x")
        sides.columnconfigure(0, weight=1, uniform="side")
        sides.columnconfigure(1, weight=1, uniform="side")
        self.left = SidePanel(sides, self, "Left")
        self.left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.right = SidePanel(sides, self, "Right")
        self.right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        choose = ttk.LabelFrame(body, text="Key and columns", padding=8)
        choose.pack(fill="x", pady=8)
        top = ttk.Frame(choose)
        top.pack(fill="x")
        ttk.Button(top, text="Load columns", command=self.load_columns).pack(side="left")
        self.columns_note = ttk.Label(top, text="Press Load columns to read the columns of both sides.")
        self.columns_note.pack(side="left", padx=10)
        lists = ttk.Frame(choose)
        lists.pack(fill="x", pady=(6, 0))
        self.key_list = self._listbox(lists, "Key columns (select one or more)", 0)
        self.column_list = self._listbox(lists, "Columns to compare (all are selected at first)", 1)
        lists.columnconfigure(0, weight=1, uniform="list")
        lists.columnconfigure(1, weight=1, uniform="list")

        options = ttk.Frame(body)
        options.pack(fill="x")
        ttk.Label(options, text="Rows to compare per side (0 = all)").pack(side="left")
        self.max_rows = tk.StringVar(value=DEFAULT_MAX_ROWS)
        ttk.Entry(options, textvariable=self.max_rows, width=10).pack(side="left", padx=4)
        self.trim = tk.BooleanVar(value=True)
        self.ignore_case = tk.BooleanVar(value=False)
        self.empty_is_null = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Ignore spaces around values", variable=self.trim).pack(side="left", padx=8)
        ttk.Checkbutton(options, text="Ignore upper / lower case", variable=self.ignore_case).pack(side="left")
        ttk.Checkbutton(options, text="Empty = NULL", variable=self.empty_is_null).pack(side="left", padx=8)
        self.compare_btn = ttk.Button(options, text="Compare", command=self.start, style="Accent.TButton")
        self.compare_btn.pack(side="left", padx=(16, 4))
        self.cancel_btn = ttk.Button(options, text="Cancel", command=self.cancel_event.set, state="disabled")
        self.cancel_btn.pack(side="left")
        self.save_btn = ttk.Button(options, text="Save report...", command=self.save_report, state="disabled")
        self.save_btn.pack(side="left", padx=4)

        self.status.pack(anchor="w", pady=(8, 4))
        self.tiles = StatRow(body, {"same": "Same", "different": "Different", "only_left": "Only left",
                                    "only_right": "Only right", "duplicates": "Duplicate keys"})
        self.tiles.pack(fill="x", pady=(0, 6))
        self.summary = tk.Text(body, height=5, wrap="word", font=("Segoe UI", 9), state="disabled")
        self.summary.pack(fill="x")
        tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True, pady=(6, 0))
        self.diff_tree = self._tree(tabs, "Differences", (("kind", "Kind", 120), ("key", "Key", 240),
                                                          ("column", "Column", 180), ("left", "Left", 280),
                                                          ("right", "Right", 280)))
        self.column_tree = self._tree(tabs, "Per column", (("column", "Column", 320), ("rows", "Rows that differ", 140)))

    def _listbox(self, parent, title: str, column: int) -> tk.Listbox:
        frame = ttk.Frame(parent)
        frame.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 6, 0))
        ttk.Label(frame, text=title).pack(anchor="w")
        inner = ttk.Frame(frame)
        inner.pack(fill="both", expand=True)
        box = tk.Listbox(inner, selectmode="multiple", height=6, exportselection=False)
        scroll = ttk.Scrollbar(inner, command=box.yview)
        box.configure(yscrollcommand=scroll.set)
        box.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        return box

    def _tree(self, tabs, title: str, columns) -> ttk.Treeview:
        frame = ttk.Frame(tabs)
        tabs.add(frame, text=title)
        tree = ttk.Treeview(frame, columns=[c for c, _, _ in columns], show="headings")
        for c, text, width in columns:
            tree.heading(c, text=text)
            tree.column(c, width=width)
        ys = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        xs = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree

    # --- helpers ---------------------------------------------------------------------------------------

    def say(self, text: str, error: bool = False) -> None:
        self.status.configure(text=text, foreground=ERROR_FG if error else "")

    def run(self, label: str, work, done, failed=None) -> None:
        def on_error(exc, tb):
            if not self.winfo_exists():
                return
            self.say(str(exc), error=True)
            if failed:
                failed()
            show_error(self, "Compare data", exc, tb)

        def on_done(result):
            done(result)

        if not self.app.worker.run(label, work, on_done, on_error):
            self.say("Another task is running; try again in a moment.", error=True)
            if failed:
                failed()
            return
        self.say(f"{label}...")

    def columns_stale(self) -> None:
        if self.columns_note is not None:
            self.columns_note.configure(text="Press Load columns to read the columns of both sides.", foreground="")

    def close(self) -> None:
        self.cancel_event.set()
        self.left.close_adapter()
        self.right.close_adapter()
        self.destroy()

    # --- columns and key -------------------------------------------------------------------------------

    def load_columns(self) -> None:
        try:
            make_left, make_right = self.left.side(), self.right.side()
        except TdgError as exc:
            self.say(str(exc), error=True)
            show_error(self, "Compare data", exc)
            return

        def work():
            left, right = make_left(), make_right()
            return left.columns(), right.columns(), left.primary_key(), right.primary_key()

        def done(result):
            if not self.winfo_exists():
                return
            left_cols, right_cols, left_pk, right_pk = result
            right_upper = {c.upper() for c in right_cols}
            common = [c for c in left_cols if c.upper() in right_upper]
            self.key_list.delete(0, "end")
            self.column_list.delete(0, "end")
            for c in common:
                self.key_list.insert("end", c)
                self.column_list.insert("end", c)
            self.column_list.selection_set(0, "end")
            if not common:
                self.columns_note.configure(text="The two sides have no column names in common.", foreground=ERROR_FG)
                self.say("Nothing to compare.", error=True)
                return
            upper = [c.upper() for c in common]
            key = next((pk for pk in (left_pk, right_pk) if pk and all(k.upper() in upper for k in pk)), None)
            if key:
                for k in key:
                    self.key_list.selection_set(upper.index(k.upper()))
                self.columns_note.configure(text=f"Primary key found and selected: {', '.join(key)}.", foreground=OK_FG)
                self.say(f"{len(common)} columns in common. Press Compare.")
            else:
                self.columns_note.configure(text="No primary key found: select the key columns below.",
                                            foreground=ERROR_FG)
                self.say(f"{len(common)} columns in common. Select the key columns, then press Compare.")

        self.run("Reading columns", work, done)

    # --- compare -----------------------------------------------------------------------------------------

    def start(self) -> None:
        key = [self.key_list.get(i) for i in self.key_list.curselection()]
        columns = [self.column_list.get(i) for i in self.column_list.curselection()]
        if not key:
            self.say("Press Load columns, then select at least one key column.", error=True)
            return
        text = self.max_rows.get().strip().replace(",", "")
        if not text.isdigit():
            self.say("Rows to compare must be a whole number (0 = all).", error=True)
            return
        try:
            make_left, make_right = self.left.side(), self.right.side()
        except TdgError as exc:
            self.say(str(exc), error=True)
            show_error(self, "Compare data", exc)
            return
        max_rows = int(text) or None
        trim, ignore_case, empty_is_null = self.trim.get(), self.ignore_case.get(), self.empty_is_null.get()
        self.cancel_event.clear()
        cancel = self.cancel_event
        post = self.app.ui.post

        def progress(message: str) -> None:
            post(lambda: self.winfo_exists() and self.say(message))

        def work():
            return compare(make_left(), make_right(), key, columns, max_rows, trim, ignore_case, empty_is_null,
                           cancel, progress)

        def done(result):
            if self.winfo_exists():
                self._running(False)
                self._show(result)

        self._running(True)
        self.run("Comparing", work, done, lambda: self._running(False))

    def _running(self, running: bool) -> None:
        self.compare_btn.state(["disabled" if running else "!disabled"])
        self.cancel_btn.state(["!disabled" if running else "disabled"])

    def _show(self, result: CompareResult) -> None:
        self.result_data = result
        duplicates = result.duplicate_left + result.duplicate_right
        self.tiles.display("same", f"{result.matched:,}", "good" if result.matched else "")
        for key, count in (("different", result.different), ("only_left", result.only_left),
                           ("only_right", result.only_right), ("duplicates", duplicates)):
            self.tiles.display(key, f"{count:,}", "bad" if count else "")
        self.summary.configure(state="normal")
        self.summary.delete("1.0", "end")
        self.summary.insert("1.0", result.summary())
        self.summary.configure(state="disabled")
        self.diff_tree.delete(*self.diff_tree.get_children())
        for d in result.samples:
            self.diff_tree.insert("", "end", values=(d.kind, d.key, d.column, d.left, d.right))
        self.column_tree.delete(*self.column_tree.get_children())
        for column, n in result.column_differences.most_common():
            self.column_tree.insert("", "end", values=(column, f"{n:,}"))
        stripe(self.diff_tree)
        stripe(self.column_tree)
        self.save_btn.state(["!disabled"])
        shown = f"Showing the first {len(result.samples):,} differences." if result.samples else ""
        if result.identical and not result.cancelled:
            self.status.configure(text="The rows read are identical.", foreground=OK_FG)
        else:
            self.status.configure(text=f"Comparison finished. {shown}", foreground="")

    def save_report(self) -> None:
        if self.result_data is None:
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", initialfile="compare_report.csv",
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            write_report(Path(path), self.result_data)
        except OSError as exc:
            show_error(self, "Save report", exc)
            return
        self.say(f"Saved {path}")
