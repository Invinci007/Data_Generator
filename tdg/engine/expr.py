"""Safe expressions for the expression policy and conditional rules.

Expressions are parsed with `ast` and evaluated by a whitelist walker - never eval(). Allowed:
literals, column names, arithmetic, comparisons, and/or/not, `x if c else y`, tuples/lists for `in`,
and calls to the functions in FUNCTIONS. Attribute access, subscripts, lambdas, comprehensions and
names starting with "_" are rejected. SQL-style `=`, AND/OR/NOT and NULL/TRUE/FALSE are accepted.
Arithmetic follows SQL: number-like text (e.g. a VARCHAR postal code) is converted to a number, and NULL in
arithmetic gives NULL; text + text joins the texts.
"""
from __future__ import annotations

import ast
import io
import operator
import tokenize
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from .errors import ExpressionError

MAX_POWER = 100
MAX_REPEAT_LEN = 10_000


def _add_years(d, n):
    if d is None:
        return None
    try:
        return d.replace(year=d.year + int(n))
    except ValueError:  # 29 Feb
        return d.replace(year=d.year + int(n), day=28)


def _age(dob, ref):
    if dob is None or ref is None:
        return None
    if isinstance(dob, datetime):
        dob = dob.date()
    if isinstance(ref, datetime):
        ref = ref.date()
    return ref.year - dob.year - ((ref.month, ref.day) < (dob.month, dob.day))


def _to_decimal(value, scale=2):
    if value is None:
        return None
    try:
        return Decimal(str(value)).quantize(Decimal(1).scaleb(-int(scale)))
    except InvalidOperation as exc:
        raise ExpressionError(f"decimal(): cannot convert {value!r}") from exc


FUNCTIONS = {
    "round": round,
    "min": min,
    "max": max,
    "abs": abs,
    "int": int,
    "float": float,
    "str": str,
    "len": len,
    "decimal": _to_decimal,
    "upper": lambda s: None if s is None else str(s).upper(),
    "lower": lambda s: None if s is None else str(s).lower(),
    "coalesce": lambda *a: next((x for x in a if x is not None), None),
    "add_days": lambda d, n: None if d is None else d + timedelta(days=int(n)),
    "add_years": _add_years,
    "year": lambda d: None if d is None else d.year,
    "days_between": lambda a, b: None if a is None or b is None else (b - a).days,
    "age": _age,
}


def _safe_pow(a, b):
    if isinstance(b, (int, float, Decimal)) and abs(b) > MAX_POWER:
        raise ExpressionError(f"Exponent {b} is larger than {MAX_POWER}")
    return operator.pow(a, b)


def _safe_mul(a, b):
    for seq, n in ((a, b), (b, a)):
        if isinstance(seq, (str, list, tuple)) and isinstance(n, int) and n * len(seq) > MAX_REPEAT_LEN:
            raise ExpressionError("Result would be too long")
    return operator.mul(a, b)


_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: _safe_mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: _safe_pow,
}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Not: operator.not_}
_COMPARE = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}
_ALLOWED = (
    ast.Expression, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare, ast.IfExp, ast.Call, ast.Name,
    ast.Load, ast.Constant, ast.Tuple, ast.List, ast.And, ast.Or,
) + tuple(_BINOPS) + tuple(_UNARY) + tuple(_COMPARE)
_SQL_WORDS = {"AND": "and", "OR": "or", "NOT": "not", "NULL": "None", "TRUE": "True", "FALSE": "False"}


def _normalise(text: str) -> str:
    """Turn SQL-ish syntax (=, AND, NULL) into Python syntax, respecting string literals."""
    try:
        raw = list(tokenize.generate_tokens(io.StringIO(text).readline))
        tokens = []
        skip = False
        for i, tok in enumerate(raw):
            ttype, tstr = tok.type, tok.string
            if skip:
                skip = False
                continue
            if ttype == tokenize.NAME and tstr.upper() == "IS":  # X IS [NOT] NULL -> X == / != None
                following = raw[i + 1] if i + 1 < len(raw) else None
                negate = following is not None and following.type == tokenize.NAME and following.string.upper() == "NOT"
                tokens.append((tokenize.OP, "!=" if negate else "=="))
                skip = negate
                continue
            if ttype == tokenize.OP and tstr == "=":
                tstr = "=="
            elif ttype == tokenize.OP and tstr == "<>":
                tstr = "!="
            elif (ttype == tokenize.OP and tstr == "<" and i + 1 < len(raw) and raw[i + 1].string == ">"
                  and raw[i + 1].start == tok.end):  # Python before 3.12 splits <> into two tokens
                tstr = "!="
                skip = True
            elif ttype == tokenize.NAME and tstr in _SQL_WORDS:
                tstr = _SQL_WORDS[tstr]
            tokens.append((ttype, tstr))
        return tokenize.untokenize(tokens).strip()
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        raise ExpressionError(f"Cannot parse expression {text!r}: {exc}") from exc


_ARITHMETIC = (ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)


def _number(value, text: str):
    """Text used in arithmetic becomes a number, as in SQL ('560038' * 2 = 1120076, not '560038560038')."""
    if not isinstance(value, str):
        return value
    s = value.strip()
    try:
        number = int(s) if s.lstrip("+-").isdigit() else Decimal(s)
    except (InvalidOperation, ValueError):
        number = None
    if number is None or (isinstance(number, Decimal) and not number.is_finite()):
        raise ExpressionError(f"{text!r}: {value!r} is text, not a number, so it cannot be used in arithmetic "
                              f"(join texts with +, or convert with str())")
    return number


def _arithmetic_operands(op, a, b, text: str):
    """SQL-style operands: numbers stay, number-like text is converted; text + text still joins the texts."""
    if isinstance(op, ast.Add) and isinstance(a, str) and isinstance(b, str):
        return a, b
    if isinstance(op, _ARITHMETIC) or (isinstance(op, ast.Add) and (isinstance(a, str) or isinstance(b, str))):
        return _number(a, text), _number(b, text)
    return a, b


def _comparison_operands(a, b):
    """Text compared with a number becomes a number when it looks like one, as in SQL ('12' > 5)."""
    for text, number, swap in ((a, b, False), (b, a, True)):
        if isinstance(text, str) and isinstance(number, (int, float, Decimal)) and not isinstance(number, bool):
            try:
                converted = _number(text, "")
            except ExpressionError:
                return a, b  # really text: equal never, and ordering reports the mismatch
            return (number, converted) if swap else (converted, number)
    return a, b


def _coerce_pair(a, b):
    """Decimal and float do not mix in Python; promote the float."""
    if isinstance(a, Decimal) and isinstance(b, float):
        return a, Decimal(str(b))
    if isinstance(a, float) and isinstance(b, Decimal):
        return Decimal(str(a)), b
    return a, b


class SafeExpression:
    def __init__(self, text: str) -> None:
        if not isinstance(text, str) or not text.strip():
            raise ExpressionError("Expression is empty")
        self.text = text
        source = _normalise(text)
        try:
            self._tree = ast.parse(source, mode="eval")
        except SyntaxError as exc:
            raise ExpressionError(f"Invalid expression {text!r}: {exc.msg}") from exc
        self.names = self._validate()

    def _validate(self) -> set[str]:
        func_nodes = set()
        names: set[str] = set()
        for node in ast.walk(self._tree):
            if not isinstance(node, _ALLOWED):
                raise ExpressionError(f"{type(node).__name__} is not allowed in expression {self.text!r}")
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
                    raise ExpressionError(f"Only these functions are allowed: {', '.join(sorted(FUNCTIONS))}")
                if node.keywords:
                    raise ExpressionError("Keyword arguments are not allowed")
                func_nodes.add(id(node.func))
            if isinstance(node, ast.Name):
                if node.id.startswith("_"):
                    raise ExpressionError(f"Name {node.id!r} is not allowed")
                if id(node) not in func_nodes:
                    names.add(node.id.upper())
        # ast.walk is breadth-first, so a Call is always visited before its func Name
        return names

    def evaluate(self, values: Mapping[str, Any]) -> Any:
        env = {str(k).upper(): v for k, v in values.items()}
        return self._eval(self._tree.body, env)

    def _eval(self, node, env):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            key = node.id.upper()
            if key not in env:
                raise ExpressionError(f"Unknown column {node.id} in {self.text!r}")
            return env[key]
        if isinstance(node, ast.BoolOp):
            result = None
            for value_node in node.values:
                result = self._eval(value_node, env)
                if isinstance(node.op, ast.And) and not result:
                    return result
                if isinstance(node.op, ast.Or) and result:
                    return result
            return result
        if isinstance(node, ast.BinOp):
            left, right = self._eval(node.left, env), self._eval(node.right, env)
            if left is None or right is None:
                return None  # SQL: arithmetic with NULL is NULL
            left, right = _coerce_pair(*_arithmetic_operands(node.op, left, right, self.text))
            try:
                return _BINOPS[type(node.op)](left, right)
            except ExpressionError:
                raise
            except (ArithmeticError, TypeError, ValueError, InvalidOperation) as exc:
                raise ExpressionError(f"{self.text!r}: {exc}") from exc
        if isinstance(node, ast.UnaryOp):
            operand = self._eval(node.operand, env)
            try:
                return _UNARY[type(node.op)](operand)
            except TypeError as exc:
                raise ExpressionError(f"{self.text!r}: {exc}") from exc
        if isinstance(node, ast.Compare):
            left = self._eval(node.left, env)
            for op, comp in zip(node.ops, node.comparators):
                right = self._eval(comp, env)
                a, b = _coerce_pair(*_comparison_operands(left, right))
                try:
                    if not _COMPARE[type(op)](a, b):
                        return False
                except TypeError as exc:
                    if a is None or b is None:
                        return False  # SQL-like: comparisons with NULL are not true
                    raise ExpressionError(f"{self.text!r}: {exc}") from exc
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self._eval(node.body, env) if self._eval(node.test, env) else self._eval(node.orelse, env)
        if isinstance(node, ast.Call):
            args = [self._eval(a, env) for a in node.args]
            try:
                return FUNCTIONS[node.func.id](*args)
            except ExpressionError:
                raise
            except Exception as exc:  # any failure inside a whitelisted function
                raise ExpressionError(f"{node.func.id}() failed in {self.text!r}: {exc}") from exc
        if isinstance(node, (ast.Tuple, ast.List)):
            return tuple(self._eval(e, env) for e in node.elts)
        raise ExpressionError(f"{type(node).__name__} is not allowed")


def is_date_like(value) -> bool:
    return isinstance(value, (date, datetime))
