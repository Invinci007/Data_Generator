"""Encrypt a saved password with a key kept in a separate file (Fernet: AES-128-CBC + HMAC-SHA256).

Copying the settings file together with its key file to another machine lets that machine use the saved
password at once. Whoever has both files can decrypt it, so the key file must be protected like a password;
copy only the settings file and the password is asked for on that machine.
"""
from __future__ import annotations

import os
from pathlib import Path

from .engine.errors import ConfigError

_INSTALL = "Password encryption needs the 'cryptography' package: python -m pip install cryptography"


def _fernet(key: bytes):
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise ConfigError(_INSTALL) from exc
    return Fernet(key)


def load_or_create_key(key_path: Path) -> bytes:
    key_path = Path(key_path)
    if key_path.exists():
        return key_path.read_bytes().strip()
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise ConfigError(_INSTALL) from exc
    key = Fernet.generate_key()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(key + b"\n")
    try:
        os.chmod(key_path, 0o600)  # owner only, where the file system supports it
    except OSError:
        pass
    return key


def encrypt(text: str, key_path: Path) -> str:
    return _fernet(load_or_create_key(key_path)).encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(token: str, key_path: Path) -> str:
    key_path = Path(key_path)
    if not key_path.exists():
        raise ConfigError(f"The saved password cannot be read: key file {key_path} is missing. Copy it from the "
                          f"machine where the password was saved, or enter the password again.")
    try:
        from cryptography.fernet import InvalidToken
    except ImportError as exc:
        raise ConfigError(_INSTALL) from exc
    try:
        return _fernet(key_path.read_bytes().strip()).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise ConfigError(f"The saved password does not match key file {key_path} (it was saved with another "
                          f"key). Enter the password again.") from exc
