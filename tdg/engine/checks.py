"""Turn simple SQL check constraints into safe expressions so generated rows can be verified before loading.

Handled: comparisons, IN (...), BETWEEN, AND / OR / NOT, IS [NOT] NULL, quoted identifiers ("COL", [COL]).
Anything else (functions, dates, LIKE, ...) is reported as unparsed and must be accepted by the user.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import ExpressionError
from .expr import SafeExpression

_QUOTED_ID = re.compile(r'"([^"]+)"|\[([^\]]+)\]')
_BETWEEN = re.compile(r"([A-Za-z_][\w$#]*)\s+(NOT\s+)?BETWEEN\s+(\S+)\s+AND\s+(\S+)", re.IGNORECASE)
_IN_LIST = re.compile(r"\bIN\s*\(([^()]*)\)", re.IGNORECASE)
_IS_NULL = re.compile(r"([A-Za-z_][\w$#]*)\s+IS\s+(NOT\s+)?NULL\b", re.IGNORECASE)


@dataclass
class ParsedCheck:
    name: str
    text: str
    expression: SafeExpression | None
    reason: str = ""

    @property
    def parsed(self) -> bool:
        return self.expression is not None

    def violated_by(self, row: dict) -> bool:
        """SQL semantics: a check is satisfied unless it is FALSE (NULL/unknown passes)."""
        if self.expression is None:
            return False
        values = {k.upper(): v for k, v in row.items()}
        if any(values.get(n) is None for n in self.expression.names):
            return False
        try:
            return self.expression.evaluate(values) is False
        except ExpressionError:
            return False


def _unquote_identifiers(text: str) -> str:
    def repl(m):
        name = m.group(1) or m.group(2)
        return name if re.fullmatch(r"[A-Za-z_][\w$#]*", name) else m.group(0)
    return _QUOTED_ID.sub(repl, text)


_SQL_STRING = re.compile(r"'(?:[^']|'')*'")


def translate(text: str) -> str:
    """SQL check text -> Python-ish expression accepted by SafeExpression.
    String literals are set aside first so keywords inside them ('IN', 'AND') are not rewritten."""
    literals: list[str] = []

    def stash(m):
        literals.append(repr(m.group(0)[1:-1].replace("''", "'")))
        return f"\x01{len(literals) - 1}\x01"

    s = _SQL_STRING.sub(stash, text.strip())
    s = _rewrite(s)
    return re.sub(r"\x01(\d+)\x01", lambda m: literals[int(m.group(1))], s)


def _rewrite(text: str) -> str:
    s = _unquote_identifiers(text)
    s = _BETWEEN.sub(lambda m: (f"{'not ' if m.group(2) else ''}({m.group(3)} <= {m.group(1)} "
                                f"and {m.group(1)} <= {m.group(4)})"), s)
    s = _IS_NULL.sub(lambda m: f"({m.group(1)} {'!=' if m.group(2) else '=='} None)", s)
    s = _IN_LIST.sub(lambda m: f"IN ({m.group(1)},)", s)
    s = re.sub(r"\bNOT\s+IN\b", " not in ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bIN\b", " in ", s, flags=re.IGNORECASE)
    s = s.replace("<>", "!=")
    s = re.sub(r"(?<![<>!=])=(?!=)", "==", s)
    s = re.sub(r"\bAND\b", " and ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bOR\b", " or ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bNOT\b", " not ", s, flags=re.IGNORECASE)
    return " ".join(s.split())


def parse_check(name: str, text: str, columns: set[str]) -> ParsedCheck:
    try:
        expr = SafeExpression(translate(text))
    except ExpressionError as exc:
        return ParsedCheck(name, text, None, f"not a simple condition ({exc})")
    if expr.names - {c.upper() for c in columns}:
        unknown = ", ".join(sorted(expr.names - {c.upper() for c in columns}))
        return ParsedCheck(name, text, None, f"refers to {unknown}, which is not a column")
    return ParsedCheck(name, text, expr)
