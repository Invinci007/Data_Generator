#!/bin/sh
# Checks that Python is installed, then runs the tool's prerequisite check (drivers, clients, files).
cd "$(dirname "$0")" || exit 1

PY=""
for candidate in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
done

if [ -z "$PY" ]; then
  echo "[FAIL] Python was not found."
  echo "       RHEL/Oracle Linux: sudo dnf install python3.11 python3.11-pip python3.11-tkinter"
  echo "       Ubuntu/Debian:     sudo apt install python3 python3-pip python3-venv python3-tk"
  exit 1
fi

if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  "$PY" --version
  echo "[FAIL] Python 3.9 or newer is required (3.11+ recommended)."
  exit 1
fi

exec "$PY" -m tdg --check
