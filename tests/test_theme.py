"""The theme applies cleanly and the shared widgets work. Skipped on a machine without a display."""
import pytest

tk = pytest.importorskip("tkinter")


@pytest.fixture
def root():
    try:
        window = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    window.withdraw()
    yield window
    window.destroy()


def test_theme_and_custom_styles(root):
    from tkinter import ttk

    from tdg.ui import theme
    style = theme.apply_theme(root)
    assert style.theme_use() == "clam"
    assert style.lookup("Accent.TButton", "background") == theme.ACCENT
    assert style.lookup("Nav.Treeview", "background") == theme.SIDEBAR
    for name in ("Accent.TButton", "Danger.TButton", "Side.TButton"):
        ttk.Button(root, text="x", style=name)
    for name in ("Header.TLabel", "Subhead.TLabel", "Step.TLabel", "Brand.TLabel", "Chip.TLabel", "ChipOn.TLabel"):
        ttk.Label(root, text="x", style=name)
    for name in ("App.TFrame", "Card.TFrame", "Sidebar.TFrame", "Status.TFrame", "Tile.TFrame"):
        ttk.Frame(root, style=name)
    assert tk.Text(root).cget("background") == theme.CARD
    assert tk.Listbox(root).cget("background") == theme.CARD


def test_stripe_keeps_tags(root):
    from tkinter import ttk

    from tdg.ui.theme import apply_theme, stripe
    apply_theme(root)
    tree = ttk.Treeview(root)
    for i in range(4):
        tree.insert("", "end", iid=str(i), tags=("bad",) if i == 1 else ())
    stripe(tree)
    stripe(tree)  # safe to repeat after a refill
    assert "stripe" in tree.item("1", "tags") and "bad" in tree.item("1", "tags")
    assert "stripe" not in tree.item("0", "tags") and "stripe" in tree.item("3", "tags")


def test_run_profile_says_what_it_covers():
    from tdg.loader import RunReport
    from tdg.ui.profile_ui import run_profile_note
    assert "inserted into the database" in run_profile_note(RunReport("20261104-a", status="done"))
    assert "inserted into the database (cancelled)" in run_profile_note(RunReport("20261104-a", status="cancelled"))
    assert "written to files" in run_profile_note(RunReport("files-20261104", status="done"))
    bulk = RunReport("20261104-b", status="done", message="Nothing is loaded yet: run load_all.bat")
    assert "not in the database yet" in run_profile_note(bulk)


def test_window_size_fits_the_screen():
    from tdg.ui.main_window import window_size
    assert window_size(None, 1920, 1080) == "1320x840"
    assert window_size(None, 1366, 768) == "1320x678"
    assert window_size("1000x700+5+5", 1366, 768) == "1000x700+5+5"
    assert window_size("1900x1000+0+0", 1366, 768) == "1320x678"  # remembered from a bigger screen


def test_tall_content_scrolls_and_short_content_fills(root):
    from tkinter import ttk

    from tdg.ui.theme import apply_theme
    from tdg.ui.widgets import ScrollHost, fit_window, scrolling_body
    apply_theme(root)
    root.deiconify()
    root.geometry("500x300")
    host = ScrollHost(root)
    host.pack(fill="both", expand=True)
    tall, short = ttk.Frame(host.canvas, height=900), ttk.Frame(host.canvas, height=50)
    host.add_child(tall)
    host.add_child(short)
    host.show_child(tall)
    root.update()
    host._fit()
    assert host._bar_shown and tall.winfo_height() == 900  # nothing is cut off
    host.show_child(short)
    root.update()
    host._fit()
    root.update()
    assert not host._bar_shown and short.winfo_height() >= 250  # it fills the area
    window = tk.Toplevel(root)
    fit_window(window, 99999, 99999)
    assert ttk.Frame is type(scrolling_body(window))
    window.update()
    assert window.winfo_width() <= window.winfo_screenwidth()


def test_stat_tiles(root):
    from tdg.ui.theme import apply_theme
    from tdg.ui.widgets import StatRow
    apply_theme(root)
    row = StatRow(root, {"rows": "Rows", "bad": "Rejected"})
    row.display("rows", "1,000", "good")
    row.display("bad", "3", "bad")
    assert row.tiles["rows"].value_label.cget("text") == "1,000"
    assert str(row.tiles["bad"].value_label.cget("style")) == "TileBad.TLabel"
    row.clear()
    assert row.tiles["bad"].value_label.cget("text") == "-"
