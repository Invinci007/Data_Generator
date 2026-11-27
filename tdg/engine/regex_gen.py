"""Generate random strings that match a regular expression (one regex segment; tokens live in tokens.py)."""
from __future__ import annotations

import math
import re
import string
from functools import lru_cache

try:  # Python 3.11+
    import re._constants as _C
    import re._parser as _sre_parse
except ImportError:  # pragma: no cover - Python 3.9/3.10
    import sre_constants as _C  # type: ignore[no-redef]
    import sre_parse as _sre_parse  # type: ignore[no-redef]

from .errors import PatternError

PRINTABLE = "".join(chr(c) for c in range(32, 127))
_PRINTABLE_SET = frozenset(PRINTABLE)
_WORD = string.ascii_letters + string.digits + "_"
_CATEGORIES = {
    _C.CATEGORY_DIGIT: string.digits,
    _C.CATEGORY_NOT_DIGIT: "".join(c for c in PRINTABLE if c not in string.digits),
    _C.CATEGORY_WORD: _WORD,
    _C.CATEGORY_NOT_WORD: "".join(c for c in PRINTABLE if c not in _WORD),
    _C.CATEGORY_SPACE: " ",
    _C.CATEGORY_NOT_SPACE: PRINTABLE.replace(" ", ""),
}
_POSSESSIVE = getattr(_C, "POSSESSIVE_REPEAT", None)
_ATOMIC = getattr(_C, "ATOMIC_GROUP", None)
_REPEATS = tuple(op for op in (_C.MAX_REPEAT, _C.MIN_REPEAT, _POSSESSIVE) if op is not None)
_SINGLE_CHAR = (_C.LITERAL, _C.NOT_LITERAL, _C.IN, _C.ANY)
_EDGE_ANCHORS = (_C.AT_BEGINNING, _C.AT_BEGINNING_STRING, _C.AT_END, _C.AT_END_STRING)
SPACE_CAP = 10 ** 30

DEFAULT_MAX_REPEAT = 8
DEFAULT_MAX_ATTEMPTS = 100


@lru_cache(maxsize=None)
def _expand_class(items: tuple) -> str:
    """Characters allowed by a parsed [...] class, limited to printable ASCII, sorted for reproducibility."""
    negate = False
    chars: set[str] = set()
    for op, av in items:
        if op is _C.NEGATE:
            negate = True
        elif op is _C.LITERAL:
            chars.add(chr(av))
        elif op is _C.RANGE:
            chars.update(chr(c) for c in range(av[0], av[1] + 1))
        elif op is _C.CATEGORY:
            if av not in _CATEGORIES:
                raise PatternError(f"Unsupported character category: {av}")
            chars.update(_CATEGORIES[av])
        else:
            raise PatternError(f"Unsupported item in character class: {op}")
    if negate:
        chars = set(PRINTABLE) - chars
    result = "".join(sorted(c for c in chars if c in _PRINTABLE_SET))
    if not result:
        raise PatternError("Character class allows no printable ASCII characters")
    return result


@lru_cache(maxsize=None)
def _not_literal(code: int) -> str:
    return "".join(c for c in PRINTABLE if ord(c) != code)


def _capped_pow(base: int, exp: int) -> int:
    if base <= 1 or exp == 0:
        return base if exp else 1
    if exp * math.log10(base) >= 30:
        return SPACE_CAP
    return base ** exp


class RegexGenerator:
    """Random strings matching one regular expression, verified with fullmatch."""

    def __init__(self, pattern: str, max_repeat: int = DEFAULT_MAX_REPEAT,
                 max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> None:
        self.pattern = pattern
        self.max_repeat = max_repeat
        self.max_attempts = max_attempts
        try:
            self._compiled = re.compile(pattern, re.ASCII)
            self._tree = _sre_parse.parse(pattern, self._compiled.flags)
        except re.error as exc:
            raise PatternError(f"Invalid regular expression {pattern!r}: {exc}") from exc
        self._ignorecase = bool(self._compiled.flags & re.IGNORECASE)
        self._check(self._tree, top=True)

    # --- validation -------------------------------------------------------------

    def _check(self, tree, top: bool) -> None:
        last = len(tree) - 1
        for i, (op, av) in enumerate(tree):
            if op is _C.AT:
                if not (top and av in _EDGE_ANCHORS and i in (0, last)):
                    raise PatternError(f"{self.pattern!r}: anchors and word boundaries are only allowed at the ends")
            elif op in (_C.ASSERT, _C.ASSERT_NOT):
                raise PatternError(f"{self.pattern!r}: look-ahead/look-behind is not supported")
            elif op is _C.GROUPREF_EXISTS:
                raise PatternError(f"{self.pattern!r}: conditional groups are not supported")
            elif op in _REPEATS:
                self._check(av[2], top=False)
            elif op is _C.BRANCH:
                for branch in av[1]:
                    self._check(branch, top=False)
            elif op is _C.SUBPATTERN:
                self._check(av[-1], top=False)
            elif _ATOMIC is not None and op is _ATOMIC:
                self._check(av, top=False)
            elif op is _C.IN:
                _expand_class(tuple(av))
            elif op not in _SINGLE_CHAR and op is not _C.GROUPREF:
                raise PatternError(f"{self.pattern!r}: unsupported regex construct {op}")

    # --- generation -------------------------------------------------------------

    def generate(self, rng) -> str:
        for _ in range(self.max_attempts):
            value = self._gen(self._tree, rng, {}, self._ignorecase)
            if self._compiled.fullmatch(value):
                return value
        raise PatternError(f"Pattern {self.pattern!r} could not be satisfied in {self.max_attempts} attempts")

    def matches(self, value: str) -> bool:
        return self._compiled.fullmatch(value) is not None

    def _gen(self, tree, rng, groups: dict, ic: bool) -> str:
        out: list[str] = []
        for op, av in tree:
            if op is _C.LITERAL:
                ch = chr(av)
                if ic and ch.isalpha():
                    ch = rng.choice((ch.lower(), ch.upper()))
                out.append(ch)
            elif op is _C.NOT_LITERAL:
                out.append(rng.choice(_not_literal(av)))
            elif op is _C.IN:
                out.append(rng.choice(_expand_class(tuple(av))))
            elif op is _C.ANY:
                out.append(rng.choice(PRINTABLE))
            elif op in _REPEATS:
                lo, hi, sub = av
                if hi == _C.MAXREPEAT:
                    hi = lo + self.max_repeat
                for _ in range(rng.randint(lo, hi)):
                    out.append(self._gen(sub, rng, groups, ic))
            elif op is _C.BRANCH:
                out.append(self._gen(rng.choice(av[1]), rng, groups, ic))
            elif op is _C.SUBPATTERN:
                gid, add_flags, del_flags, sub = av
                sub_ic = (ic or bool(add_flags & re.IGNORECASE)) and not (del_flags & re.IGNORECASE)
                text = self._gen(sub, rng, groups, sub_ic)
                if gid:
                    groups[gid] = text
                out.append(text)
            elif _ATOMIC is not None and op is _ATOMIC:
                out.append(self._gen(av, rng, groups, ic))
            elif op is _C.GROUPREF:
                out.append(groups.get(av, ""))
            elif op is _C.AT:
                continue  # end anchors only (checked in _check)
            else:
                raise PatternError(f"Unsupported regex construct: {op}")
        return "".join(out)

    # --- analysis -----------------------------------------------------------------

    def length_range(self) -> tuple[int, int]:
        return self._len(self._tree, {})

    def _len(self, tree, groups: dict) -> tuple[int, int]:
        lo_total = hi_total = 0
        for op, av in tree:
            if op in _SINGLE_CHAR:
                lo, hi = 1, 1
            elif op in _REPEATS:
                mn, mx, sub = av
                if mx == _C.MAXREPEAT:
                    mx = mn + self.max_repeat
                slo, shi = self._len(sub, groups)
                lo, hi = mn * slo, mx * shi
            elif op is _C.BRANCH:
                ranges = [self._len(b, groups) for b in av[1]]
                lo, hi = min(r[0] for r in ranges), max(r[1] for r in ranges)
            elif op is _C.SUBPATTERN:
                lo, hi = self._len(av[-1], groups)
                if av[0]:
                    groups[av[0]] = (lo, hi)
            elif _ATOMIC is not None and op is _ATOMIC:
                lo, hi = self._len(av, groups)
            elif op is _C.GROUPREF:
                lo, hi = groups.get(av, (0, 0))
            else:
                lo, hi = 0, 0
            lo_total += lo
            hi_total += hi
        return lo_total, hi_total

    def value_space(self) -> int:
        """Upper-bound estimate of distinct values (capped at 10**30)."""
        return self._space(self._tree)

    def _space(self, tree) -> int:
        total = 1
        for op, av in tree:
            if op is _C.LITERAL:
                n = 1
            elif op is _C.NOT_LITERAL:
                n = len(_not_literal(av))
            elif op is _C.IN:
                n = len(_expand_class(tuple(av)))
            elif op is _C.ANY:
                n = len(PRINTABLE)
            elif op in _REPEATS:
                mn, mx, sub = av
                if mx == _C.MAXREPEAT:
                    mx = mn + self.max_repeat
                s = self._space(sub)
                n = 0
                for k in range(mn, mx + 1):
                    n = min(n + _capped_pow(s, k), SPACE_CAP)
                    if n >= SPACE_CAP:
                        break
            elif op is _C.BRANCH:
                n = min(sum(self._space(b) for b in av[1]), SPACE_CAP)
            elif op is _C.SUBPATTERN:
                n = self._space(av[-1])
            elif _ATOMIC is not None and op is _ATOMIC:
                n = self._space(av)
            else:
                n = 1
            total = min(total * n, SPACE_CAP)
        return total


@lru_cache(maxsize=512)
def cached_generator(pattern: str, max_repeat: int = DEFAULT_MAX_REPEAT,
                     max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> RegexGenerator:
    return RegexGenerator(pattern, max_repeat, max_attempts)
