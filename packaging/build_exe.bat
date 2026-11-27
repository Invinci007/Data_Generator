@echo off
rem One-click build of dist\tdg\ : tdg-ui.exe (desktop UI, double-click) and tdg.exe (command line, --check).
rem Run it ONCE on a Windows machine that has Python 3.9+ and internet access (pip). The result needs NO Python
rem and NO installation: copy the whole dist\tdg folder to any Windows 10/11 PC and double-click tdg-ui.exe.
rem config\, dictionaries\ and examples\ are copied NEXT TO the executables so they stay editable.
setlocal
cd /d "%~dp0\.."

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY set "PY=python"
%PY% --version || (echo Python was not found on this build machine. & goto :failed)

echo.
echo === 1/4  Build tools and drivers (installed on this build machine only; bundled into the .exe) ===
%PY% -m pip install --upgrade pyinstaller cryptography || goto :failed
rem Each driver is optional: a driver that cannot be installed here is simply not bundled.
%PY% -m pip install --upgrade oracledb || echo WARNING: oracledb not installed - the .exe will not reach Oracle
%PY% -m pip install --upgrade pyodbc || echo WARNING: pyodbc not installed - the .exe will not reach SQL Server
%PY% -m pip install --upgrade ibm_db || echo WARNING: ibm_db not installed - the .exe will not reach Db2
%PY% -m pip install --upgrade keyring >nul 2>nul

set "EXTRA=--collect-submodules tdg --hidden-import cryptography.fernet"
%PY% -c "import oracledb" 2>nul && set "EXTRA=%EXTRA% --collect-submodules oracledb"
rem ibm_db carries its own Db2 client (clidriver): --collect-all puts it inside the .exe.
%PY% -c "import ibm_db" 2>nul && set "EXTRA=%EXTRA% --collect-all ibm_db --hidden-import ibm_db_dbi"
%PY% -c "import pyodbc" 2>nul && set "EXTRA=%EXTRA% --hidden-import pyodbc"
%PY% -c "import keyring" 2>nul && set "EXTRA=%EXTRA% --collect-submodules keyring"
echo Extra PyInstaller options: %EXTRA%

echo.
echo === 2/4  Building tdg.exe (command line) ===
%PY% -m PyInstaller --noconfirm --clean --onefile --console --name tdg --paths . %EXTRA% packaging\tdg_cli.py || goto :failed
echo.
echo === 3/4  Building tdg-ui.exe (desktop UI) ===
%PY% -m PyInstaller --noconfirm --clean --onefile --windowed --name tdg-ui --paths . %EXTRA% packaging\tdg_ui.py || goto :failed

set "OUT=dist\tdg"
if exist "%OUT%" rmdir /s /q "%OUT%"
mkdir "%OUT%" "%OUT%\logs" "%OUT%\output" "%OUT%\jobs"
copy /y dist\tdg.exe "%OUT%\" >nul
copy /y dist\tdg-ui.exe "%OUT%\" >nul
xcopy config "%OUT%\config" /e /i /y >nul
xcopy dictionaries "%OUT%\dictionaries" /e /i /y >nul
xcopy examples "%OUT%\examples" /e /i /y >nul
copy /y README.md "%OUT%\" >nul
rem Never ship this machine's connection profiles.
if exist "%OUT%\config\connections.json" del /q "%OUT%\config\connections.json"
rem ...nor the repository connections and their password key.
if exist "%OUT%\config\repository.json" del /q "%OUT%\config\repository.json"
if exist "%OUT%\config\repositories.json" del /q "%OUT%\config\repositories.json"
if exist "%OUT%\config\repository.key" del /q "%OUT%\config\repository.key"
(
echo Synthetic Test Data Generator
echo.
echo Double-click tdg-ui.exe to start. Nothing has to be installed: Python and the Oracle and Db2 drivers
echo are inside the .exe files. Keep this whole folder together and put it somewhere you can write to
echo ^(e.g. Documents or D:\Tools^), not Program Files: logs\, jobs\ and output\ are written here.
echo.
echo The first start takes a few seconds while the program unpacks itself.
echo Oracle 12.1 or newer works without an Oracle client. Db2 needs nothing extra.
echo SQL Server uses the ODBC driver built into Windows; if the server requires modern encryption, install
echo "Microsoft ODBC Driver 18 for SQL Server" on that PC.
echo.
echo To use your saved repositories on this PC, copy config\repositories.json and config\repository.key
echo from your old folder into config\ here.
) > "%OUT%\START HERE.txt"

echo.
echo === 4/4  Checking the result (runs the bundled prerequisite check) ===
"%OUT%\tdg.exe" --check

echo.
echo ============================================================================================
echo Built %CD%\%OUT%
echo Copy that whole folder to any Windows PC and double-click tdg-ui.exe - no installation needed.
echo ============================================================================================
pause
exit /b 0

:failed
echo.
echo BUILD FAILED - see the messages above.
pause
exit /b 1
