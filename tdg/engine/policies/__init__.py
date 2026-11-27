"""Importing this package registers every built-in policy."""
from . import address, cards, dates, identifiers, lists, names, numbers  # noqa: F401  (registration side effects)
from .base import COMMON_PARAMS, REGISTRY, Param, Policy, create_policy, register

__all__ = ["COMMON_PARAMS", "REGISTRY", "Param", "Policy", "create_policy", "register"]
