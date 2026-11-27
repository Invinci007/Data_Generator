"""The look of the application: colours, fonts and ttk styles, in one place. Standard library only.
ttk's clam theme is the base because, unlike the native Windows theme, it lets every colour be set."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

FONT_FAMILY = "Segoe UI" if sys.platform.startswith("win") else "DejaVu Sans"

APP_BG = "#eef2f7"  # behind the cards
CARD = "#ffffff"
SUBTLE = "#f8fafc"  # tiles, table headings, every other table row
BORDER = "#d8dfe9"
BUTTON_BORDER = "#aab6c6"
TEXT = "#0f172a"
MUTED = "#64748b"
ACCENT = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
ACCENT_PRESSED = "#1e40af"
ACCENT_SOFT = "#dbeafe"  # selected row
SIDEBAR = "#111c2e"
SIDEBAR_HOVER = "#1c2a41"
SIDEBAR_TEXT = "#cbd5e1"
SIDEBAR_MUTED = "#7c8ca3"
SIDEBAR_DONE = "#6ee7a8"
DANGER = "#b91c1c"
DANGER_HOVER = "#991b1b"
ERROR_FG = "#cf222e"
WARN_FG = "#9a6700"
OK_FG = "#1a7f37"
CHIP_ON_BG = "#dcfce7"
CHIP_ON_FG = "#166534"
DISABLED_FG = "#94a3b8"
DISABLED_BG = "#e8edf3"


def _fonts() -> None:
    sizes = {"TkDefaultFont": 10, "TkTextFont": 10, "TkMenuFont": 10, "TkHeadingFont": 10, "TkCaptionFont": 10}
    for name, size in sizes.items():
        try:
            tkfont.nametofont(name).configure(family=FONT_FAMILY, size=size)
        except tk.TclError:
            pass


def _plain_tk_widgets(root: tk.Misc) -> None:
    """Text, Listbox, Canvas and Menu are not ttk widgets; these defaults reach them when they are created."""
    for pattern, value in (
            ("*Text.background", CARD), ("*Text.foreground", TEXT), ("*Text.relief", "flat"), ("*Text.borderWidth", 0),
            ("*Text.highlightThickness", 1), ("*Text.highlightBackground", BORDER), ("*Text.highlightColor", ACCENT),
            ("*Text.selectBackground", ACCENT_SOFT), ("*Text.selectForeground", TEXT), ("*Text.insertBackground", TEXT),
            ("*Text.padX", 6), ("*Text.padY", 4),
            ("*Listbox.background", CARD), ("*Listbox.foreground", TEXT), ("*Listbox.relief", "flat"),
            ("*Listbox.borderWidth", 0), ("*Listbox.highlightThickness", 1), ("*Listbox.highlightBackground", BORDER),
            ("*Listbox.highlightColor", ACCENT), ("*Listbox.selectBackground", ACCENT_SOFT),
            ("*Listbox.selectForeground", TEXT),
            ("*TCombobox*Listbox.background", CARD), ("*TCombobox*Listbox.foreground", TEXT),
            ("*TCombobox*Listbox.selectBackground", ACCENT_SOFT), ("*TCombobox*Listbox.selectForeground", TEXT),
            ("*TCombobox*Listbox.font", (FONT_FAMILY, 10)),
            ("*Canvas.background", CARD), ("*Canvas.highlightThickness", 0),
            ("*Frame.background", CARD), ("*Toplevel.background", CARD),
            ("*Menu.background", CARD), ("*Menu.foreground", TEXT), ("*Menu.activeBackground", ACCENT_SOFT),
            ("*Menu.activeForeground", TEXT), ("*Menu.relief", "flat"), ("*Menu.borderWidth", 0)):
        root.option_add(pattern, value)


def apply_theme(root: tk.Misc) -> ttk.Style:
    """Call once, before any widget is created."""
    _fonts()
    _plain_tk_widgets(root)
    root.configure(background=APP_BG)
    style = ttk.Style(root)
    style.theme_use("clam")
    base = (FONT_FAMILY, 10)
    bold = (FONT_FAMILY, 10, "bold")

    style.configure(".", background=CARD, foreground=TEXT, font=base, bordercolor=BORDER, lightcolor=CARD,
                    darkcolor=CARD, troughcolor=APP_BG, focuscolor=ACCENT, selectbackground=ACCENT_SOFT,
                    selectforeground=TEXT, fieldbackground=CARD, insertcolor=TEXT)
    style.map(".", foreground=[("disabled", DISABLED_FG)])

    # --- buttons ---------------------------------------------------------------------------------
    style.configure("TButton", padding=(11, 4), background=CARD, relief="raised", borderwidth=1, focuscolor=CARD,
                    bordercolor=BUTTON_BORDER)
    style.map("TButton", background=[("disabled", SUBTLE), ("pressed", ACCENT_SOFT), ("active", SUBTLE)],
              bordercolor=[("active", ACCENT), ("focus", ACCENT)], foreground=[("disabled", DISABLED_FG)])
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT, font=bold,
                    lightcolor=ACCENT, darkcolor=ACCENT, focuscolor=ACCENT)
    style.map("Accent.TButton", background=[("disabled", DISABLED_BG), ("pressed", ACCENT_PRESSED),
                                             ("active", ACCENT_HOVER)],
              bordercolor=[("disabled", DISABLED_BG), ("active", ACCENT_HOVER)],
              lightcolor=[("disabled", DISABLED_BG), ("pressed", ACCENT_PRESSED), ("active", ACCENT_HOVER)],
              darkcolor=[("disabled", DISABLED_BG), ("pressed", ACCENT_PRESSED), ("active", ACCENT_HOVER)],
              foreground=[("disabled", DISABLED_FG)])
    style.configure("Danger.TButton", foreground=DANGER, bordercolor=DANGER)
    style.map("Danger.TButton", background=[("disabled", SUBTLE), ("pressed", DANGER_HOVER), ("active", DANGER)],
              foreground=[("disabled", DISABLED_FG), ("active", "#ffffff")],
              bordercolor=[("disabled", BORDER)])
    style.configure("Side.TButton", background=SIDEBAR, foreground=SIDEBAR_TEXT, bordercolor=SIDEBAR, anchor="w",
                    lightcolor=SIDEBAR, darkcolor=SIDEBAR, focuscolor=SIDEBAR, padding=(18, 7))
    style.map("Side.TButton", background=[("pressed", ACCENT), ("active", SIDEBAR_HOVER)],
              foreground=[("active", "#ffffff")], bordercolor=[("active", SIDEBAR_HOVER)],
              lightcolor=[("active", SIDEBAR_HOVER)], darkcolor=[("active", SIDEBAR_HOVER)])

    # --- input ------------------------------------------------------------------------------------
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(name, padding=3, fieldbackground=CARD, background=CARD, arrowcolor=MUTED)
        style.map(name, bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)],
                  fieldbackground=[("disabled", DISABLED_BG), ("readonly", CARD)],
                  foreground=[("disabled", DISABLED_FG)])
    style.map("TCombobox", selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)],
              bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)],
              fieldbackground=[("disabled", DISABLED_BG), ("readonly", CARD)], foreground=[("disabled", DISABLED_FG)])
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, background=CARD, indicatorbackground=CARD, focuscolor=CARD, upperbordercolor=BORDER,
                        lowerbordercolor=BORDER, padding=2)
        style.map(name, background=[("active", CARD)], indicatorforeground=[("selected", ACCENT)],
                  foreground=[("disabled", DISABLED_FG)])

    # --- containers -----------------------------------------------------------------------------
    style.configure("TLabelframe", background=CARD, bordercolor=BORDER, relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=CARD, foreground=ACCENT, font=bold)
    style.configure("TPanedwindow", background=CARD)
    style.configure("Sash", sashthickness=6, background=APP_BG, bordercolor=APP_BG, lightcolor=APP_BG, darkcolor=APP_BG)
    style.configure("TNotebook", background=CARD, bordercolor=BORDER, tabmargins=(0, 2, 0, 0))
    style.configure("TNotebook.Tab", padding=(14, 6), background=APP_BG, foreground=MUTED, bordercolor=BORDER,
                    lightcolor=APP_BG)
    style.map("TNotebook.Tab", background=[("selected", CARD), ("active", SUBTLE)],
              foreground=[("selected", ACCENT)], lightcolor=[("selected", CARD)])
    style.configure("TSeparator", background=BORDER)

    # --- tables, bars -----------------------------------------------------------------------------
    style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, rowheight=27, borderwidth=1,
                    bordercolor=BORDER, lightcolor=CARD, darkcolor=CARD)
    style.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background=SUBTLE, foreground=MUTED, font=bold, relief="flat", padding=(8, 6),
                    bordercolor=BORDER, lightcolor=SUBTLE, darkcolor=SUBTLE)
    style.map("Treeview.Heading", background=[("active", ACCENT_SOFT)], foreground=[("active", TEXT)])
    style.configure("TProgressbar", background=ACCENT, troughcolor=BORDER, bordercolor=BORDER, lightcolor=ACCENT,
                    darkcolor=ACCENT, thickness=8)
    style.configure("TScrollbar", background=BORDER, troughcolor=SUBTLE, bordercolor=SUBTLE, lightcolor=BORDER,
                    darkcolor=BORDER, arrowcolor=MUTED, arrowsize=12)
    style.map("TScrollbar", background=[("active", DISABLED_FG), ("disabled", SUBTLE)],
              arrowcolor=[("disabled", DISABLED_FG)])

    # --- application shell ---------------------------------------------------------------------------
    style.configure("App.TFrame", background=APP_BG)
    style.configure("Card.TFrame", background=CARD, bordercolor=BORDER, relief="solid", borderwidth=1)
    style.configure("Header.TLabel", background=APP_BG, foreground=TEXT, font=(FONT_FAMILY, 19, "bold"))
    style.configure("Subhead.TLabel", background=APP_BG, foreground=MUTED)
    style.configure("Step.TLabel", background=APP_BG, foreground=MUTED, font=bold)

    style.configure("Sidebar.TFrame", background=SIDEBAR)
    style.configure("Brand.TLabel", background=SIDEBAR, foreground="#ffffff", font=(FONT_FAMILY, 13, "bold"))
    style.configure("BrandSub.TLabel", background=SIDEBAR, foreground=SIDEBAR_MUTED, font=(FONT_FAMILY, 9))
    style.configure("SideHead.TLabel", background=SIDEBAR, foreground=SIDEBAR_MUTED, font=(FONT_FAMILY, 8, "bold"))
    style.layout("Nav.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.configure("Nav.Treeview", background=SIDEBAR, fieldbackground=SIDEBAR, foreground=SIDEBAR_TEXT,
                    rowheight=38 if root.winfo_screenheight() >= 900 else 28,  # small screens: all steps stay visible
                    borderwidth=0, font=(FONT_FAMILY, 10), indent=0)
    style.map("Nav.Treeview", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])

    style.configure("Status.TFrame", background=CARD, bordercolor=BORDER, relief="solid", borderwidth=1)
    style.configure("Status.TLabel", background=CARD, foreground=MUTED)
    style.configure("Chip.TLabel", background=APP_BG, foreground=MUTED, padding=(9, 2), font=(FONT_FAMILY, 9))
    style.configure("ChipOn.TLabel", background=CHIP_ON_BG, foreground=CHIP_ON_FG, padding=(9, 2),
                    font=(FONT_FAMILY, 9, "bold"))

    # --- summary tiles ------------------------------------------------------------------------------
    style.configure("Tile.TFrame", background=SUBTLE, bordercolor=BORDER, relief="solid", borderwidth=1)
    style.configure("TileCaption.TLabel", background=SUBTLE, foreground=MUTED, font=(FONT_FAMILY, 9))
    value = (FONT_FAMILY, 16, "bold")
    style.configure("TileValue.TLabel", background=SUBTLE, foreground=TEXT, font=value)
    style.configure("TileGood.TLabel", background=SUBTLE, foreground=OK_FG, font=value)
    style.configure("TileWarn.TLabel", background=SUBTLE, foreground=WARN_FG, font=value)
    style.configure("TileBad.TLabel", background=SUBTLE, foreground=ERROR_FG, font=value)
    return style


def stripe(tree: ttk.Treeview) -> None:
    """Shade every other top-level row of a table; existing row tags are kept."""
    tree.tag_configure("stripe", background=SUBTLE)
    for i, item in enumerate(tree.get_children()):
        tags = [t for t in tree.item(item, "tags") if t != "stripe"]
        if i % 2:
            tags.append("stripe")
        tree.item(item, tags=tags)
