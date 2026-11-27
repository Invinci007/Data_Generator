"""Where config/, dictionaries/, examples/ and logs/ live.
From source: the project folder. In a PyInstaller build: the folder that holds the .exe, so the CSV and JSON
files stay editable next to it (they are not packed inside the executable)."""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def base_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent
