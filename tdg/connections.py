"""Saved connection profiles (config/connections.json, never with passwords), password lookup and admin policy."""
from __future__ import annotations

import getpass
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .adapters.base import ConnectionProfile
from .engine.errors import ConfigError


def load_profiles(path: Path) -> dict[str, ConnectionProfile]:
    if not Path(path).exists():
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    profiles = {}
    for name, d in data.items():
        if "password" in d:
            raise ConfigError(f"{path}: profile {name} contains a password; remove it (passwords are never stored)")
        profiles[name] = ConnectionProfile.from_dict(name, d)
    return profiles


def save_profiles(path: Path, profiles: dict[str, ConnectionProfile]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump({name: p.to_dict() for name, p in profiles.items()}, f, indent=2)
        f.write("\n")


def _env_name(profile_name: str) -> str:
    return "TDG_PASSWORD_" + re.sub(r"[^A-Z0-9]", "_", profile_name.upper())


def resolve_password(profile: ConnectionProfile, prompt: bool = True) -> str:
    """Environment (TDG_PASSWORD_<PROFILE>, then TDG_PASSWORD), OS keyring, then an interactive prompt.
    Flat files need none; an ODBC data source without a user normally holds its own login."""
    if profile.options.get("trusted_connection") or profile.db_type == "flatfile":
        return ""
    for var in (_env_name(profile.name), "TDG_PASSWORD"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        import keyring  # optional
        stored = keyring.get_password("tdg", f"{profile.name}:{profile.user}")
        if stored:
            return stored
    except Exception:
        pass
    if profile.db_type == "odbc" and not profile.user:
        return ""
    if prompt and sys.stdin and sys.stdin.isatty():
        return getpass.getpass(f"Password for {profile.user}@{profile.name}: ")
    raise ConfigError(f"No password for {profile.name}: set {_env_name(profile.name)} or store it in the OS keyring")


@dataclass
class AdminPolicy:
    """config/policy.json - edited outside the UI, ideally write-protected."""
    allow_production: bool = False
    allow_clear_on_production: bool = False
    allow_disable_constraints: bool = False
    max_rows_per_run: int | None = 10_000_000  # None (null or 0 in the file) = no limit

    @classmethod
    def load(cls, path: Path) -> "AdminPolicy":
        if not Path(path).exists():
            return cls()
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Cannot read {path}: {exc}") from exc
        policy = cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        limit = policy.max_rows_per_run
        try:
            policy.max_rows_per_run = int(limit) if limit not in (None, "", 0, "0") else None
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{path}: max_rows_per_run must be a whole number, or null for no limit") from exc
        if policy.max_rows_per_run is not None and policy.max_rows_per_run < 0:
            raise ConfigError(f"{path}: max_rows_per_run cannot be negative")
        return policy

    @staticmethod
    def save_row_limit(path: Path, limit: int | None) -> None:
        """Change only max_rows_per_run in the file and keep every other setting as it is. A read-only file, the way
        an administrator keeps a limit in place, raises ConfigError."""
        path = Path(path)
        data = {}
        if path.exists():
            try:
                with open(path, encoding="utf-8-sig") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError) as exc:
                raise ConfigError(f"Cannot read {path}: {exc}") from exc
        data["max_rows_per_run"] = limit
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"Cannot write {path}: {exc}. If an administrator made it read-only, ask them to change "
                              f"the limit.") from exc
