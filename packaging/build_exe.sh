#!/bin/sh
# Builds dist/tdg/ with tdg (command line, --check) and tdg-ui (desktop UI) for Linux.
# config/, dictionaries/ and examples/ are copied NEXT TO the executables so they stay editable.
set -e
cd "$(dirname "$0")/.."
PY=${PY:-python3}

"$PY" -m pip install --upgrade pyinstaller cryptography

EXTRA="--collect-submodules tdg --hidden-import cryptography.fernet"
"$PY" -c "import oracledb" 2>/dev/null && EXTRA="$EXTRA --collect-submodules oracledb"
"$PY" -c "import ibm_db" 2>/dev/null && EXTRA="$EXTRA --collect-all ibm_db --hidden-import ibm_db_dbi"
"$PY" -c "import pyodbc" 2>/dev/null && EXTRA="$EXTRA --hidden-import pyodbc"
"$PY" -c "import keyring" 2>/dev/null && EXTRA="$EXTRA --collect-submodules keyring"
echo "Extra PyInstaller options: $EXTRA"

# shellcheck disable=SC2086
"$PY" -m PyInstaller --noconfirm --clean --onefile --console --name tdg --paths . $EXTRA packaging/tdg_cli.py
# shellcheck disable=SC2086
"$PY" -m PyInstaller --noconfirm --clean --onefile --windowed --name tdg-ui --paths . $EXTRA packaging/tdg_ui.py

OUT=dist/tdg
rm -rf "$OUT"
mkdir -p "$OUT/logs" "$OUT/output" "$OUT/jobs"
cp dist/tdg dist/tdg-ui "$OUT/"
cp -r config dictionaries examples README.md "$OUT/"
rm -f "$OUT/config/connections.json"  # never ship this machine's connection profiles
rm -f "$OUT/config/repository.json" "$OUT/config/repositories.json" "$OUT/config/repository.key"  # nor the repository login and its key

echo
echo "Built $OUT: tdg (command line) and tdg-ui (desktop UI)"
echo "First run on the target machine: ./tdg --check"
