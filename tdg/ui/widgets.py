"""Reusable Tkinter widgets: in-cell Treeview editing and the dynamic policy parameter form."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from ..engine.errors import TdgError
from ..explain import guidance, log_error, scrub
from .forms import form_params, values_from_config
from .theme import ERROR_FG, OK_FG, WARN_FG  # noqa: F401 - the screens take these from here

TILE_STYLES = {"": "TileValue.TLabel", "good": "TileGood.TLabel", "warn": "TileWarn.TLabel", "bad": "TileBad.TLabel"}


class StatTile(ttk.Frame):
    """A big number with a caption, for summaries."""

    def __init__(self, parent, caption: str, value: str = "-") -> None:
        super().__init__(parent, style="Tile.TFrame", padding=(14, 8))
        self.value_label = ttk.Label(self, text=value, style=TILE_STYLES[""])
        self.value_label.pack(anchor="w")
        ttk.Label(self, text=caption, style="TileCaption.TLabel").pack(anchor="w")

    def display(self, value: str, tone: str = "") -> None:
        self.value_label.configure(text=value, style=TILE_STYLES.get(tone, TILE_STYLES[""]))


class StatRow(ttk.Frame):
    """A row of equally wide tiles. captions: {key: caption}."""

    def __init__(self, parent, captions: dict[str, str]) -> None:
        super().__init__(parent)
        self.tiles: dict[str, StatTile] = {}
        for i, (key, caption) in enumerate(captions.items()):
            tile = StatTile(self, caption)
            tile.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            self.columnconfigure(i, weight=1, uniform="tile")
            self.tiles[key] = tile

    def display(self, key: str, value: str, tone: str = "") -> None:
        self.tiles[key].display(value, tone)

    def clear(self) -> None:
        for tile in self.tiles.values():
            tile.display("-")


class ErrorDialog(tk.Toplevel):
    """Error popup whose text can be selected, with a Copy button (messagebox text cannot be copied)."""

    def __init__(self, parent, title: str, message: str, details: str = "", advice: str = "") -> None:
        super().__init__(parent)
        self.title(title)
        self.transient(parent.winfo_toplevel() if parent is not None else None)
        self.geometry("820x460")
        self.minsize(480, 240)
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=message, foreground=ERROR_FG, wraplength=780, justify="left",
                  font=("Segoe UI", 10, "bold")).pack(anchor="w")
        frame = ttk.Frame(body)
        frame.pack(fill="both", expand=True, pady=8)
        self.text = tk.Text(frame, wrap="word", font=("Consolas", 9), height=14)
        scroll = ttk.Scrollbar(frame, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        sections = [message, advice, f"Technical details:\n{details}" if details else ""]
        self.full = "\n\n".join(s for s in sections if s)
        self.text.insert("1.0", self.full)
        # read-only but still selectable / copyable with the mouse and Ctrl+C
        self.text.bind("<Key>", lambda e: None if (e.state & 0x4 and e.keysym.lower() in ("c", "a")) else "break")
        self.text.bind("<Control-a>", lambda e: (self.text.tag_add("sel", "1.0", "end"), "break")[1])
        buttons = ttk.Frame(body)
        buttons.pack(fill="x")
        self.copied = ttk.Label(buttons, text="")
        self.copied.pack(side="left")
        ok = ttk.Button(buttons, text="OK", command=self.destroy)
        ok.pack(side="right")
        ttk.Button(buttons, text="Copy", command=self.copy).pack(side="right", padx=6)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.destroy())
        ok.focus_set()
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.full)
        self.update()  # keep the clipboard content after the dialog closes (Windows)
        self.copied.configure(text="Copied to clipboard")


def show_error(parent, title: str, error: BaseException | str, details: str = "", record: bool = True) -> None:
    """The message, why it happened and what to do, with technical details below. record=False: seen again, not new."""
    if record:
        log_error(title, error, details)
    text = scrub(str(error))
    if len(text) > 20000:
        text = text[:20000] + "\n..."
    advice = guidance(error)
    details = scrub(details)
    try:
        dialog = ErrorDialog(parent, title, text, details, advice)
        dialog.wait_window()
    except tk.TclError:  # e.g. parent already destroyed
        messagebox.showerror(title, f"{text}\n\n{advice}" if advice else text)


def edit_cell(tree: ttk.Treeview, item: str, column: str, on_commit: Callable[[str], None],
              choices: list[str] | None = None) -> None:
    """Float a Combobox (choices) or Entry over a Treeview cell; Enter/selection commits, Escape cancels."""
    bbox = tree.bbox(item, column)
    if not bbox:
        return
    x, y, w, h = bbox
    current = tree.set(item, column)
    var = tk.StringVar(value=current)
    if choices is not None:
        widget = ttk.Combobox(tree, textvariable=var, values=choices, state="readonly")
    else:
        widget = ttk.Entry(tree, textvariable=var)
    widget.place(x=x, y=y, width=max(w, 140), height=h)
    widget.focus_set()
    done = {"flag": False}

    def commit(_event=None):
        if done["flag"]:
            return
        done["flag"] = True
        value = var.get()
        widget.destroy()
        if value != current:
            on_commit(value)

    def cancel(_event=None):
        done["flag"] = True
        widget.destroy()

    widget.bind("<Return>", commit)
    widget.bind("<Escape>", cancel)
    widget.bind("<FocusOut>", commit)
    if choices is not None:
        widget.bind("<<ComboboxSelected>>", commit)
        def open_list() -> None:
            if not done["flag"] and widget.winfo_exists():
                widget.event_generate("<Down>")
        widget.after(10, open_list)


class ParamForm(ttk.Frame):
    """Form for one policy's parameters, rebuilt whenever the policy changes."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.policy_id: str | None = None
        self.vars: dict[str, tk.Variable] = {}
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)

    def clear(self) -> None:
        for child in self.winfo_children():
            child.destroy()
        self.vars = {}
        self.policy_id = None

    def set_policy(self, policy_id: str, config: dict) -> None:
        self.clear()
        self.policy_id = policy_id
        try:
            params = form_params(policy_id)
            values = values_from_config(policy_id, config)
        except TdgError as exc:
            ttk.Label(self, text=str(exc), foreground=ERROR_FG).grid(row=0, column=0, columnspan=2, sticky="w")
            return
        row = 0
        for p in params:  # label above a full-width field, so long patterns stay readable
            hint = "" if p.default in (None, "", False) or p.type == "bool" else f"  (default {p.default})"
            if p.type == "bool":
                var = tk.BooleanVar(value=bool(values[p.name]))
                ttk.Checkbutton(self, text=p.label, variable=var).grid(row=row, column=0, columnspan=2, sticky="w",
                                                                       pady=(4, 0))
                row += 1
            else:
                ttk.Label(self, text=p.label + hint).grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
                if p.type == "choice":
                    var = tk.StringVar(value=str(config.get(p.name, p.default)))
                    widget = ttk.Combobox(self, textvariable=var, values=list(p.choices), state="readonly")
                else:
                    var = tk.StringVar(value=values[p.name])
                    widget = ttk.Entry(self, textvariable=var, font=("Consolas", 10) if p.name == "pattern" else None)
                widget.grid(row=row + 1, column=0, columnspan=2, sticky="ew")
                row += 2
            self.vars[p.name] = var

    def values(self) -> dict:
        return {name: var.get() for name, var in self.vars.items()}


class ScrollFrame(ttk.Frame):
    """A vertically scrollable area; put children in .inner. The inner frame follows the visible width."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self._inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._inner_id, width=e.width))
        for widget in (self.canvas, self.inner):
            widget.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
            widget.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _wheel(self, event) -> None:
        self.canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")

    def to_top(self) -> None:
        self.canvas.yview_moveto(0)


OWN_SCROLLING = {"Treeview", "Text", "Listbox", "TCombobox", "TSpinbox"}  # the mouse wheel stays with these widgets
FILL_CHECK_MS = 400


class ScrollHost(ttk.Frame):
    """Shows one child at a time. A child fills the area when it fits, and scrolls vertically when it is taller,
    so a screen never loses its lower part on a small display. Children are created with .canvas as their parent."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._items: dict = {}
        self._current = None
        self._height = 0
        self._bar_shown = False
        self.canvas.bind("<Configure>", lambda e: self._fit())
        top = self.winfo_toplevel()
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):  # Windows; Linux
            top.bind(sequence, self._wheel, add="+")
        self._check_id = self.after(FILL_CHECK_MS, self._check_size)
        self.bind("<Destroy>", self._stop_checking)

    def add_child(self, child) -> None:
        self._items[child] = self.canvas.create_window(0, 0, anchor="nw", window=child, state="hidden")

    def show_child(self, child) -> None:
        for other, item in self._items.items():
            self.canvas.itemconfigure(item, state="normal" if other is child else "hidden")
        self._current = child
        self._fit()
        self.canvas.yview_moveto(0)

    def _fit(self) -> None:
        child = self._current
        width, visible = self.canvas.winfo_width(), self.canvas.winfo_height()
        if child is None or width <= 1:
            return
        needed = child.winfo_reqheight()
        self._height = needed
        height = max(visible, needed)
        self.canvas.itemconfigure(self._items[child], width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))
        overflow = needed > visible
        if overflow != self._bar_shown:
            self._bar_shown = overflow
            if overflow:
                self.bar.pack(side="right", fill="y")
            else:
                self.bar.pack_forget()
        if not overflow:
            self.canvas.yview_moveto(0)

    def _check_size(self) -> None:
        """A child's wanted height changes without any event reaching the canvas, e.g. when a table or note grows."""
        if self._current is not None and self._current.winfo_reqheight() != self._height:
            self._fit()
        self._check_id = self.after(FILL_CHECK_MS, self._check_size)

    def _stop_checking(self, event) -> None:
        if event.widget is self:
            self.after_cancel(self._check_id)

    def _wheel(self, event) -> None:
        if not self._bar_shown:
            return
        widget = event.widget
        while widget is not self:  # leave widgets that scroll themselves alone, and ignore anything outside this host
            if not isinstance(widget, tk.Misc) or widget is None:
                return
            if isinstance(widget, ScrollFrame) or widget.winfo_class() in OWN_SCROLLING:
                return
            widget = widget.master
        if event.num == 4:
            units = -1
        elif event.num == 5:
            units = 1
        else:
            units = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
        self.canvas.yview_scroll(units * 2, "units")


def scrolling_body(window, padding=10) -> ttk.Frame:
    """The content frame of a window, which scrolls when the window is shorter than its content."""
    host = ScrollHost(window)
    host.pack(fill="both", expand=True)
    body = ttk.Frame(host.canvas, padding=padding)
    host.add_child(body)
    host.show_child(body)
    return body


def fit_window(window, width: int, height: int) -> None:
    """Open a window at this size, or smaller when the screen is, placed so its buttons are above the taskbar."""
    screen_width, screen_height = window.winfo_screenwidth(), window.winfo_screenheight()
    width, height = min(width, screen_width - 40), min(height, screen_height - 100)
    x, y = max(0, (screen_width - width) // 2), max(0, (screen_height - height - 60) // 2)
    window.geometry(f"{width}x{height}+{x}+{y}")


class LabeledEntries(ttk.Frame):
    """Simple two-column grid of label + entry/combobox rows, bound to StringVars."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.columnconfigure(1, weight=1)
        self.row = 0

    def add(self, label: str, var: tk.Variable, choices: list[str] | None = None, show: str | None = None,
            readonly: bool = True, width: int = 40):
        ttk.Label(self, text=label).grid(row=self.row, column=0, sticky="w", padx=(0, 8), pady=2)
        if choices is not None:
            widget = ttk.Combobox(self, textvariable=var, values=choices, width=width,
                                  state="readonly" if readonly else "normal")
        else:
            widget = ttk.Entry(self, textvariable=var, width=width, show=show or "")
        widget.grid(row=self.row, column=1, sticky="w", pady=2)
        self.row += 1
        return widget

    def add_check(self, label: str, var: tk.BooleanVar):
        widget = ttk.Checkbutton(self, text=label, variable=var)
        widget.grid(row=self.row, column=1, sticky="w", pady=2)
        self.row += 1
        return widget
