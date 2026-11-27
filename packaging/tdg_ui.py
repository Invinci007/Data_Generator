"""PyInstaller entry point for the windowed build (tdg-ui.exe): starts the desktop UI."""
import multiprocessing
import sys
import traceback
from pathlib import Path


def _startup_failed(exc: BaseException) -> None:
    """A windowed .exe has no console: write the error next to the .exe and show it in a message box."""
    details = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log = Path(sys.executable).resolve().parent / "logs" / "startup_error.txt"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(details, encoding="utf-8")
        where = f"\n\nDetails were saved in {log}"
    except OSError:  # e.g. a read-only folder such as Program Files
        where = "\n\nCopy the tdg folder to a folder you can write to (e.g. Documents) and start it again."
    message = f"The Test Data Generator could not start:\n\n{exc}{where}"
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "Test Data Generator", 0x10)
    except Exception:  # noqa: BLE001 - not Windows: stderr is all there is
        print(message, file=sys.stderr)


if __name__ == "__main__":
    multiprocessing.freeze_support()  # in an .exe, a worker process of parallel generation stops here and does its work
    if "--oracle-probe" in sys.argv:  # fallback when tdg.exe is not next to tdg-ui.exe
        from tdg.adapters.oracle import run_probe
        raise SystemExit(run_probe())
    try:
        from tdg.ui.main_window import launch
        code = launch()
    except Exception as exc:  # noqa: BLE001
        _startup_failed(exc)
        code = 1
    raise SystemExit(code)
