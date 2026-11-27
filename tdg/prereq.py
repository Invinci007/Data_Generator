"""Prerequisite check: Python and the database driver libraries, plus any database client/server already installed.

Driver strategy (the "normal way" first, local installations when needed):
- Oracle:     python-oracledb thin mode needs no client. If an Oracle Home or Instant Client is found it is
              reported as the thick-mode fallback (needed only for e.g. very old databases or native network
              encryption). If neither works, the Instant Client guide is shown.
- Db2:        ibm_db normally ships its own CLI driver. An existing Db2 server/client can be used instead by
              setting IBM_DB_HOME before installing ibm_db. If the driver cannot load, the Db2 guide is shown.
- SQL Server: pyodbc needs a Microsoft ODBC driver; the best installed one is chosen (18 > 17 > Native Client >
              legacy "SQL Server"). A SQL Server installation often provides one. If none, the ODBC guide is shown.

Run:  python -m tdg --check      (the UI's first screen calls run_checks() too)
"""
from __future__ import annotations

import glob
import importlib
import os
import platform
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .paths import is_frozen

MIN_PYTHON = (3, 9)
RECOMMENDED_PYTHON = (3, 11)
IS_WINDOWS = platform.system() == "Windows"

ODBC_PREFERENCE = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "SQL Server Native Client 11.0",
    "SQL Server",
)


@dataclass
class CheckResult:
    name: str
    status: str  # "ok", "warning", "missing"
    detail: str
    mode: str = ""  # how the tool will connect, e.g. "thin", "thick (C:\\oracle\\instantclient_23_5)"
    guide: str = ""  # shown when status is not ok
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


# --- installation guides ----------------------------------------------------------------------

GUIDES = {
    "python": """\
Install Python {min}+ (3.11 or newer recommended):
  Windows: https://www.python.org/downloads/windows/  (tick "Add python.exe to PATH"; tkinter is included)
  RHEL/Oracle Linux: sudo dnf install python3.11 python3.11-pip python3.11-tkinter
  Ubuntu/Debian:     sudo apt install python3 python3-pip python3-venv python3-tk
Then:  python -m pip install -r requirements.txt""",
    "tkinter": """\
The desktop UI needs tkinter (the command line works without it):
  Windows: re-run the Python installer -> Modify -> tick "tcl/tk and IDLE"
  RHEL/Oracle Linux: sudo dnf install python3-tkinter      Ubuntu/Debian: sudo apt install python3-tk""",
    "oracle_driver": """\
Install the Oracle driver:  python -m pip install oracledb
Thin mode connects without any Oracle client software.""",
    "oracle_client": """\
Thin mode could not connect and no Oracle client was found. Install Oracle Instant Client (Basic or Basic Light):
  1. Download: https://www.oracle.com/database/technologies/instant-client/downloads.html
  2. Windows: unzip to e.g. C:\\oracle\\instantclient_23_5, add that folder to PATH, and install the
     Microsoft Visual C++ Redistributable it lists.
     Linux:   unzip to /opt/oracle/instantclient_23_5, then
              sudo sh -c "echo /opt/oracle/instantclient_23_5 > /etc/ld.so.conf.d/oracle-instantclient.conf"
              sudo ldconfig        (or: export LD_LIBRARY_PATH=/opt/oracle/instantclient_23_5)
              RHEL/Oracle Linux can also: sudo dnf install oracle-instantclient-basic
  3. Or point the tool at an existing Oracle Home: set ORACLE_HOME (the database server's home works).
  4. Re-run:  python -m tdg --check""",
    "db2_driver": """\
Install the Db2 driver:  python -m pip install ibm_db
This downloads IBM's CLI driver automatically. To use a Db2 server or client already installed on this
machine instead, set IBM_DB_HOME to its install folder BEFORE installing:
  Windows: set IBM_DB_HOME=C:\\Program Files\\IBM\\SQLLIB   then  python -m pip install ibm_db
  Linux:   export IBM_DB_HOME=/opt/ibm/db2/V11.5            then  python -m pip install ibm_db
If the server has no internet access, download the "IBM Data Server Driver Package" (clidriver) from
IBM Fix Central, unpack it, and set IBM_DB_HOME to that folder before installing ibm_db.
Details: https://github.com/ibmdb/python-ibmdb#installation""",
    "sqlserver_driver": """\
Install the SQL Server driver:  python -m pip install pyodbc
Linux also needs unixODBC:  sudo dnf install unixODBC   |   sudo apt install unixodbc""",
    "sqlserver_odbc": """\
No Microsoft ODBC driver for SQL Server was found. Install "ODBC Driver 18 for SQL Server":
  Windows: https://learn.microsoft.com/sql/connect/odbc/download-odbc-driver-for-sql-server  (msodbcsql.msi)
  Linux:   https://learn.microsoft.com/sql/connect/odbc/linux-mac/installing-the-microsoft-odbc-driver-for-sql-server
           e.g. RHEL: sudo ACCEPT_EULA=Y dnf install -y msodbcsql18
                Ubuntu: sudo ACCEPT_EULA=Y apt-get install -y msodbcsql18
  Then re-run:  python -m tdg --check""",
}


# --- checks --------------------------------------------------------------------------------------

def check_python() -> list[CheckResult]:
    ver = sys.version_info[:3]
    text = ".".join(map(str, ver))
    results = []
    if is_frozen():  # tdg.exe / tdg-ui.exe carry their own Python: nothing to install
        results.append(CheckResult("Python", "ok", f"built into {Path(sys.executable).name} (Python {text}); "
                                                   f"no Python installation needed"))
    elif ver[:2] < MIN_PYTHON:
        results.append(CheckResult("Python", "missing", f"Python {text} is too old", guide=GUIDES["python"].format(
            min=".".join(map(str, MIN_PYTHON)))))
    elif ver[:2] < RECOMMENDED_PYTHON:
        results.append(CheckResult("Python", "warning", f"Python {text} works; 3.11+ is recommended",
                                   extra={"executable": sys.executable}))
    else:
        results.append(CheckResult("Python", "ok", f"Python {text} ({sys.executable})"))
    try:
        import tkinter  # noqa: F401
        results.append(CheckResult("tkinter (UI)", "ok", f"Tk {tkinter.TkVersion}"))
    except ImportError:
        results.append(CheckResult("tkinter (UI)", "warning", "not available; the command line still works",
                                   guide=GUIDES["tkinter"]))
    crypto, _ = _import("cryptography.fernet")
    results.append(CheckResult("cryptography (repository passwords)", "ok" if crypto else "warning",
                               "available" if crypto else "not installed: the repository password cannot be saved "
                               "encrypted (the tool asks for it instead). Install: pip install cryptography"
                               + (" on the build machine and rebuild" if is_frozen() else "")))
    return results


def _import(name: str):
    """(module, error message)."""
    try:
        return importlib.import_module(name), ""
    except ImportError as exc:
        return None, str(exc)
    except OSError as exc:  # e.g. a native library failed to load
        return None, f"native library failed to load: {exc}"


def _lib_name_oracle() -> tuple[str, ...]:
    return ("oci.dll",) if IS_WINDOWS else ("libclntsh.so", "libclntsh.so.*", "libclntsh.dylib")


def _has_oracle_lib(folder: Path) -> bool:
    return any(glob.glob(str(folder / pattern)) for pattern in _lib_name_oracle())


def find_oracle_client() -> Path | None:
    """An Oracle client library folder: ORACLE_HOME, Instant Client on PATH, or common locations."""
    candidates: list[Path] = []
    home = os.environ.get("ORACLE_HOME")
    if home:
        candidates += [Path(home) / "bin", Path(home) / "lib", Path(home)]
    for var in ("PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        candidates += [Path(p) for p in os.environ.get(var, "").split(os.pathsep) if p]
    patterns = (["C:\\oracle\\instantclient*", "C:\\app\\*\\product\\*\\*\\bin", "C:\\instantclient*"] if IS_WINDOWS
                else ["/opt/oracle/instantclient*", "/usr/lib/oracle/*/client64/lib", "/u01/app/oracle/product/*/*/lib",
                      "/opt/oracle/product/*/*/lib"])
    for pattern in patterns:
        candidates += [Path(p) for p in sorted(glob.glob(pattern), reverse=True)]
    for folder in candidates:
        try:
            if folder.is_dir() and _has_oracle_lib(folder):
                return folder
        except OSError:
            continue
    return None


def check_oracle() -> CheckResult:
    mod, error = _import("oracledb")
    if mod is None:
        return CheckResult("Oracle driver (oracledb)", "missing", error or "not installed",
                           guide=GUIDES["oracle_driver"])
    client = find_oracle_client()
    if client:
        return CheckResult("Oracle driver (oracledb)", "ok", f"oracledb {mod.__version__}",
                           mode=f"thin (thick fallback available: {client})", extra={"lib_dir": str(client)})
    return CheckResult("Oracle driver (oracledb)", "ok", f"oracledb {mod.__version__}",
                       mode="thin (no Oracle client found; install Instant Client only if thin mode cannot connect)")


def find_db2_install() -> Path | None:
    for var in ("IBM_DB_HOME", "DB2_HOME", "DB2PATH"):
        value = os.environ.get(var)
        if value and Path(value).is_dir():
            return Path(value)
    for exe in ("db2cli", "db2level", "db2"):
        found = shutil.which(exe)
        if found:
            return Path(found).resolve().parent.parent
    patterns = (["C:\\Program Files\\IBM\\SQLLIB", "C:\\Program Files\\IBM\\clidriver"] if IS_WINDOWS
                else ["/opt/ibm/db2/V*", "/opt/IBM/db2/V*", "/home/*/sqllib"])
    for pattern in patterns:
        for p in sorted(glob.glob(pattern), reverse=True):
            if Path(p).is_dir():
                return Path(p)
    return None


def check_db2() -> CheckResult:
    install = find_db2_install()
    mod, error = _import("ibm_db")
    if mod is None:
        detail = error or "not installed"
        if install:
            detail += f" (a Db2 installation was found at {install}; set IBM_DB_HOME to it before pip install)"
        return CheckResult("Db2 driver (ibm_db)", "missing", detail, guide=GUIDES["db2_driver"],
                           extra={"db2_install": str(install) if install else ""})
    version = getattr(mod, "__version__", "") or "installed"
    bundled = Path(mod.__file__).parent / "clidriver"
    if os.environ.get("IBM_DB_HOME"):
        mode = f"Db2 client/server at {os.environ['IBM_DB_HOME']} (IBM_DB_HOME)"
    elif bundled.is_dir():
        mode = "bundled CLI driver"
    elif install:
        mode = f"Db2 installation at {install}"
    else:
        mode = "CLI driver loaded"
    return CheckResult("Db2 driver (ibm_db)", "ok", f"ibm_db {version}", mode=mode)


def best_odbc_driver(drivers: list[str]) -> str | None:
    for wanted in ODBC_PREFERENCE:
        if wanted in drivers:
            return wanted
    sql_like = [d for d in drivers if "SQL Server" in d]
    return sorted(sql_like, reverse=True)[0] if sql_like else None


def check_sqlserver() -> CheckResult:
    mod, error = _import("pyodbc")
    if mod is None:
        guide = GUIDES["sqlserver_driver"]
        if "libodbc" in error:
            guide += "\n(unixODBC is missing: " + error + ")"
        return CheckResult("SQL Server driver (pyodbc)", "missing", error or "not installed", guide=guide)
    drivers = list(mod.drivers())
    best = best_odbc_driver(drivers)
    if best is None:
        return CheckResult("SQL Server driver (pyodbc)", "missing",
                           f"pyodbc {mod.version} installed, but no SQL Server ODBC driver "
                           f"(found: {', '.join(drivers) or 'none'})", guide=GUIDES["sqlserver_odbc"])
    status = "ok" if best.startswith("ODBC Driver") else "warning"
    detail = f"pyodbc {mod.version}"
    if status == "warning":
        detail += f"; using legacy driver '{best}' - ODBC Driver 18 is recommended"
    return CheckResult("SQL Server driver (pyodbc)", status, detail, mode=f"ODBC driver: {best}",
                       guide=GUIDES["sqlserver_odbc"] if status != "ok" else "", extra={"odbc_driver": best})


def check_project(base_dir: Path) -> list[CheckResult]:
    results = []
    rules = base_dir / "config" / "country_rules.csv"
    results.append(CheckResult("Config files", "ok" if rules.exists() else "missing",
                               str(rules) if rules.exists() else f"{rules} not found"))
    dict_root = base_dir / "dictionaries"
    try:
        from .engine.dictionaries import DictionaryRegistry
        registry = DictionaryRegistry(dict_root)
        problems = []
        for pid in registry.ids():
            problems += registry.get(pid).quick_check()  # dictionaries can be large; the manager's Validate reads all
        status = "ok" if not problems else "warning"
        detail = f"{len(registry.ids())} profile(s) in {dict_root}" + ("" if not problems else
                                                                        "; " + "; ".join(problems[:5]))
        results.append(CheckResult("Dictionaries", status, detail))
    except Exception as exc:  # report, never crash the check
        results.append(CheckResult("Dictionaries", "missing", str(exc)))
    for folder in ("logs", "output"):
        path = base_dir / folder
        try:
            path.mkdir(exist_ok=True)
            probe = path / ".write_test"
            probe.write_text("ok")
            probe.unlink()
            results.append(CheckResult(f"Write access: {folder}/", "ok", str(path)))
        except OSError as exc:
            results.append(CheckResult(f"Write access: {folder}/", "missing", str(exc)))
    return results


def run_checks(base_dir: Path | None = None, databases: tuple[str, ...] = ("oracle", "db2", "sqlserver")
               ) -> list[CheckResult]:
    if base_dir is None:
        from .paths import base_dir as default_base_dir
        base_dir = default_base_dir()
    base_dir = Path(base_dir)
    results = check_python()
    checks = {"oracle": check_oracle, "db2": check_db2, "sqlserver": check_sqlserver}
    for db in databases:
        results.append(checks[db]())
    results += check_project(base_dir)
    return results


def format_report(results: list[CheckResult], show_guides: bool = True) -> str:
    marks = {"ok": "OK  ", "warning": "WARN", "missing": "FAIL"}
    lines = ["Prerequisite check", "=" * 60]
    for r in results:
        lines.append(f"[{marks[r.status]}] {r.name}: {r.detail}")
        if r.mode:
            lines.append(f"       connects via: {r.mode}")
    guides = [r for r in results if r.guide and not r.ok]
    if show_guides and guides:
        lines += ["", "How to fix", "=" * 60]
        for r in guides:
            lines += [f"--- {r.name} ---", r.guide, ""]
    lines.append("")
    lines.append("Databases you do not use can stay FAIL; install only the driver for your database.")
    return "\n".join(lines)


def connection_hint(db: str, error: Exception) -> str:
    """Guide text to show when a real connection attempt fails (used by the adapters and the UI)."""
    text = str(error)
    if db == "oracle":
        # old server, native network encryption, old password verifier, NCHAR character set other than AL16UTF16
        thick_only = ("DPY-3010", "DPY-3001", "DPY-3015", "DPY-4011", "DPY-3012")
        if any(code in text for code in thick_only):
            client = find_oracle_client()
            if client:
                return (f"This database needs Oracle thick mode for this operation. An Oracle client was found at "
                        f"{client}: on the Connect screen set Driver options to {{\"mode\": \"thick\"}}, test the "
                        f"connection again, then restart the tool if it was already connected in thin mode.")
            return GUIDES["oracle_client"]
        if "DPI-1047" in text:  # thick mode could not load the client library
            return GUIDES["oracle_client"]
    if db == "db2" and ("SQL1042C" in text or "libdb2" in text or "db2app" in text or "clidriver" in text):
        return GUIDES["db2_driver"]
    if db == "sqlserver" and ("IM002" in text or "Can't open lib" in text or "Data source name not found" in text):
        return GUIDES["sqlserver_odbc"]
    return ""
