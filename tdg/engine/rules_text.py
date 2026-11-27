"""Text form of conditional rules (spec 7.4), one rule per line:

    WHEN COUNTRY = 'US' THEN NATIONAL_ID USE policy=national_id country=US
    WHEN COUNTRY = 'IN' THEN NATIONAL_ID USE policy=regex pattern=[A-Z]{5}[0-9]{4}[A-Z]
    WHEN STATUS != 'CLOSED' THEN CLOSED_DATE = NULL
    WHEN TIER = 'GOLD' THEN LIMIT = 500000

The condition is a safe expression (SQL-style =, <>, AND, OR, NOT, IN, NULL accepted). After THEN comes one
column and either `= NULL` / `= value` (a constant) or `USE policy=<id>` followed by key=value parameters.
Quote values that contain spaces: pattern='A B'. Lines starting with # or -- are comments. Lines with the same
WHEN text are merged into one rule. The template stores the parsed form:
    {"when": "...", "then": {"COLUMN": {"policy": ..., ...}}}
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass

from .errors import ConfigError, ExpressionError
from .expr import SafeExpression
from .policies import REGISTRY

_WHEN = re.compile(r"^\s*WHEN\s+", re.IGNORECASE)
_THEN = re.compile(r"\bTHEN\b", re.IGNORECASE)
_TARGET = re.compile(r"^\s*([A-Za-z_][\w$#]*)\s*(=|\bUSE\b)\s*(.*)$", re.IGNORECASE | re.DOTALL)
ALIASES = {"ssn": {"policy": "national_id", "country": "US"}}
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


@dataclass
class RuleError:
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}"


def _split_then(text: str) -> tuple[str, str] | None:
    """Split at the first THEN that is not inside a quoted string."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "Tt" and _THEN.match(text, i) and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            return text[:i], text[i + 4:]
    return None


def _tokens(text: str) -> list[str]:
    lex = shlex.shlex(text, posix=True)
    lex.whitespace_split = True
    lex.escape = ""  # keep regex backslashes such as \d
    lex.commenters = ""
    return list(lex)


def _value(text: str, kind: str | None):
    """Convert by the parameter's declared type, so a pattern like [12] or 123 stays text."""
    low = text.lower()
    if low == "null":
        return None
    if kind == "bool" or (kind is None and low in ("true", "false")):
        if low not in ("true", "false", "yes", "no", "1", "0"):
            raise ConfigError(f"{text!r} is not true/false")
        return low in ("true", "yes", "1")
    if kind in ("int", "float") or (kind is None and _NUMBER.match(text)):
        try:
            return float(text) if kind == "float" or "." in text else int(text)
        except ValueError as exc:
            raise ConfigError(f"{text!r} is not a number") from exc
    if kind in ("dict", "list") and text[:1] in "[{":
        try:
            return json.loads(text)
        except ValueError as exc:
            raise ConfigError(f"invalid JSON {text!r}") from exc
    return text


def _param_types(policy_id: str) -> dict[str, str]:
    from .policies import COMMON_PARAMS
    return {p.name: p.type for p in tuple(REGISTRY[policy_id].params) + tuple(COMMON_PARAMS)}


def _literal(text: str):
    """Right side of `COL = ...`: NULL, a quoted string, or a number/word."""
    text = text.strip()
    if text.upper() == "NULL":
        return None
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1].replace(text[0] * 2, text[0])
    if not text:
        raise ConfigError("missing value after =")
    return text  # numbers stay text; the column type converts them


def _action(rest: str) -> tuple[str, dict]:
    m = _TARGET.match(rest)
    if not m:
        raise ConfigError("after THEN write: COLUMN = value, or COLUMN USE policy=<id> ...")
    column, op, tail = m.group(1).upper(), m.group(2).upper(), m.group(3)
    if op == "=":
        return column, {"policy": "constant", "value": _literal(tail)}
    try:
        tokens = _tokens(tail)
    except ValueError as exc:
        raise ConfigError(f"unbalanced quotes ({exc})") from exc
    raw: dict[str, str] = {}
    for tok in tokens:
        key, sep, value = tok.partition("=")
        if not sep or not key:
            raise ConfigError(f"expected key=value, got {tok!r}")
        raw[key.strip()] = value
    policy = raw.pop("policy", "").strip().lower()
    if not policy:
        raise ConfigError("USE needs policy=<id>")
    base = dict(ALIASES.get(policy, {"policy": policy}))
    if base["policy"] not in REGISTRY:
        raise ConfigError(f"unknown policy {policy!r}")
    types = _param_types(base["policy"])
    for key, value in raw.items():
        base[key] = _value(value, types.get(key))
    return column, base


def parse_rules(text: str, columns: set[str] | None = None) -> tuple[list[dict], list[RuleError]]:
    """Parse the editor text. Returns (rules, errors); rules are only meaningful when errors is empty."""
    text = text.strip()
    if text.startswith("["):  # JSON from older templates
        try:
            data = json.loads(text)
            if not isinstance(data, list):
                raise ValueError("not a list")
            return data, []
        except ValueError as exc:
            return [], [RuleError(1, f"invalid JSON ({exc})")]
    known = {c.upper() for c in columns} if columns else None
    rules: list[dict] = []
    errors: list[RuleError] = []
    by_condition: dict[str, dict] = {}
    for n, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("--"):
            continue
        try:
            m = _WHEN.match(stripped)
            if not m:
                raise ConfigError("a rule starts with WHEN")
            parts = _split_then(stripped[m.end():])
            if parts is None:
                raise ConfigError("missing THEN")
            condition = " ".join(parts[0].split())
            if not condition:
                raise ConfigError("empty condition")
            try:
                expr = SafeExpression(condition)
            except ExpressionError as exc:
                raise ConfigError(str(exc)) from exc
            column, config = _action(parts[1])
            if known is not None:
                unknown = sorted((expr.names | {column}) - known)
                if unknown:
                    raise ConfigError(f"unknown column(s): {', '.join(unknown)}")
        except ConfigError as exc:
            errors.append(RuleError(n, str(exc)))
            continue
        rule = by_condition.get(condition)
        if rule is None:
            rule = by_condition[condition] = {"when": condition, "then": {}}
            rules.append(rule)
        if column in rule["then"]:
            errors.append(RuleError(n, f"{column} already has an action for this condition"))
            continue
        rule["then"][column] = config
    return rules, errors


def _quote(value) -> str:
    if value is True or value is False:
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        text = json.dumps(value)
    else:
        text = str(value)
    if text == "" or any(c in text for c in " \t'\"") or text.lower() in ("true", "false", "null"):
        if "'" not in text:
            return f"'{text}'"
        return '"' + text + '"'
    return text


def _sql_literal(value) -> str:
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def format_rules(rules: list[dict]) -> str:
    """Template rules -> editor text (inverse of parse_rules)."""
    lines = []
    for rule in rules or []:
        for column, cfg in (rule.get("then") or {}).items():
            cfg = dict(cfg)
            if cfg.get("policy") == "constant" and set(cfg) <= {"policy", "value"}:
                action = f"{column} = {_sql_literal(cfg.get('value'))}"
            else:
                policy = cfg.pop("policy", "")
                params = " ".join(f"{k}={_quote(v)}" for k, v in cfg.items())
                action = f"{column} USE policy={policy}" + (f" {params}" if params else "")
            lines.append(f"WHEN {rule.get('when', '')} THEN {action}")
    return "\n".join(lines)
