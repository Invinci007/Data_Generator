"""Policy parameter forms as plain data (no tkinter), so they can be tested headless.
A form is built from the policy's parameter schema plus the common parameters; new policies need no UI code."""
from __future__ import annotations

import json
from typing import Any

from ..engine.errors import ConfigError
from ..engine.policies import COMMON_PARAMS, REGISTRY, Param

# Common parameters shown in the form; "entity" is edited in the grid column.
FORM_COMMON = tuple(p for p in COMMON_PARAMS if p.name != "entity")


def form_params(policy_id: str) -> list[Param]:
    cls = REGISTRY.get(policy_id)
    if cls is None:
        raise ConfigError(f"Unknown policy {policy_id!r}")
    return list(cls.params) + list(FORM_COMMON)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        if isinstance(value, dict) and all(isinstance(v, (int, float)) for v in value.values()):
            return ",".join(f"{k}:{v:g}" if isinstance(v, float) else f"{k}:{v}" for k, v in value.items())
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return ",".join(value)
        return json.dumps(value)
    return str(value)


def values_from_config(policy_id: str, config: dict) -> dict[str, Any]:
    """Widget values: bool for checkboxes, text for everything else ('' = default)."""
    config = REGISTRY[policy_id].upgrade_config(config) if policy_id in REGISTRY else config
    values: dict[str, Any] = {}
    for p in form_params(policy_id):
        current = config.get(p.name, p.default)
        values[p.name] = bool(current) if p.type == "bool" else _text(current if p.name in config else None)
    return values


_EXPRESSION_HINT = ("\n\nThis field takes a plain number. To calculate a value from other columns (e.g. "
                    "POSTAL_CODE * 2), choose the policy 'expression - Expression' and type it there; wrap it in "
                    "decimal(..., 2) for 2 decimal places.")


def _looks_like_expression(text: str) -> bool:
    return any(ch.isalpha() for ch in text.replace("e", "").replace("E", "")) or any(op in text[1:] for op in "*/+")


def _parse(p: Param, text: str) -> Any:
    text = text.strip()
    if p.type == "int":
        try:
            return int(text)
        except ValueError as exc:
            hint = _EXPRESSION_HINT if _looks_like_expression(text) else ""
            raise ConfigError(f"{p.label}: {text!r} is not a whole number{hint}") from exc
    if p.type == "float":
        try:
            return float(text)
        except ValueError as exc:
            hint = _EXPRESSION_HINT if _looks_like_expression(text) else ""
            raise ConfigError(f"{p.label}: {text!r} is not a number{hint}") from exc
    if p.type in ("dict", "list") and text[:1] in "[{":
        try:
            return json.loads(text)
        except ValueError as exc:
            raise ConfigError(f"{p.label}: invalid JSON ({exc})") from exc
    if p.type == "str" and p.name == "value" and text.lower() == "null":
        return None
    return text


def config_from_values(policy_id: str, values: dict[str, Any], entity: str | None = None) -> dict:
    """Column config for the template. Only non-default values are stored."""
    config: dict[str, Any] = {"policy": policy_id}
    for p in form_params(policy_id):
        raw = values.get(p.name)
        if p.type == "bool":
            flag = bool(raw)
            if flag != bool(p.default):
                config[p.name] = flag
            continue
        if raw is None or str(raw).strip() == "":
            continue
        value = _parse(p, str(raw))
        if value != p.default:
            config[p.name] = value
    if entity and entity != "default":
        config["entity"] = entity
    return config
