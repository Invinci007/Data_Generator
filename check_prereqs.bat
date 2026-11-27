@echo off
rem Checks that Python is installed, then runs the tool's prerequisite check (drivers, clients, files).
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && python -c "import sys" >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [FAIL] Python was not found.
  echo        Install Python 3.11 or newer from https://www.python.org/downloads/windows/
  echo        and tick "Add python.exe to PATH" during setup. Then run this file again.
  exit /b 1
)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"
if errorlevel 1 (
  %PY% --version
  echo [FAIL] Python 3.9 or newer is required ^(3.11+ recommended^).
  exit /b 1
)

%PY% -m tdg --check
exit /b %errorlevel%
