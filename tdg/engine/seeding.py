"""Stable seeds. Never use the built-in hash(): it is randomised per process."""
from __future__ import annotations

import hashlib
import random


def derive_seed(*parts: object) -> int:
    text = "\x1f".join(str(p) for p in parts)
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


def rng_for(*parts: object) -> random.Random:
    """An independent, reproducible random stream for e.g. (seed, table, column)."""
    return random.Random(derive_seed(*parts))
