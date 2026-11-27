"""Organisation patterns: regex segments plus {{TOKEN}} segments (SEQ, DATE, YEAR, COL, LIST, CHECK).

A pattern is split into segments before any regex parsing: "{{" always opens a token and the next "}}"
closes it; text between tokens is a regex segment, compiled and verified on its own. A literal brace in
a regex segment is written \\{ or \\}.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Mapping

from . import checksums
from .errors import PatternError, ValueSpaceExhausted
from .regex_gen import DEFAULT_MAX_ATTEMPTS, DEFAULT_MAX_REPEAT, RegexGenerator


@dataclass
class TokenContext:
    rng: random.Random
    row: Mapping[str, Any] = field(default_factory=dict)
    next_sequence: Callable[[], int] | None = None
    date_min: date | None = None
    date_max: date | None = None
    reference_date: date | None = None
    list_loader: Callable[[str], list[str]] | None = None


class _Redraw(Exception):
    """Internal: the value must be drawn again (e.g. mod11 gave 10 with no substitute)."""


class _Segment:
    min_len: int = 0
    max_len: int | None = 0
    dependencies: frozenset = frozenset()

    def space(self) -> int:
        return 1

    def generate(self, ctx: TokenContext, before: str) -> str:
        raise NotImplementedError


class _RegexSegment(_Segment):
    def __init__(self, text: str, max_repeat: int, max_attempts: int) -> None:
        self.gen = RegexGenerator(text, max_repeat, max_attempts)
        self.min_len, self.max_len = self.gen.length_range()

    def space(self) -> int:
        return self.gen.value_space()

    def generate(self, ctx, before):
        return self.gen.generate(ctx.rng)


class _SeqToken(_Segment):
    def __init__(self, width: int) -> None:
        self.width = self.min_len = self.max_len = width

    def space(self) -> int:
        return 10 ** self.width

    def generate(self, ctx, before):
        if ctx.next_sequence is None:
            raise PatternError("{{SEQ}} needs a sequence counter")
        text = str(ctx.next_sequence()).zfill(self.width)
        if len(text) > self.width:
            raise ValueSpaceExhausted(f"{{{{SEQ:{self.width}}}}} overflowed {self.width} digits")
        return text


_DATE_CODES = (("YYYY", "%Y"), ("YY", "%y"), ("MM", "%m"), ("DD", "%d"))


def _date_format(fmt: str) -> str:
    out = fmt.replace("%", "%%")
    for code, directive in _DATE_CODES:
        out = out.replace(code, directive)
    return out


def _date_range(ctx: TokenContext) -> tuple[date, date]:
    if ctx.date_min is None or ctx.date_max is None:
        raise PatternError("Date tokens need a configured date range")
    return ctx.date_min, ctx.date_max


class _DateToken(_Segment):
    def __init__(self, fmt: str, date_range: tuple[date, date] | None) -> None:
        self.fmt = _date_format(fmt)
        self.min_len = self.max_len = len(date(2000, 12, 31).strftime(self.fmt))
        self._days = (date_range[1] - date_range[0]).days + 1 if date_range else None

    def generate(self, ctx, before):
        lo, hi = _date_range(ctx)
        return (lo + timedelta(days=ctx.rng.randint(0, (hi - lo).days))).strftime(self.fmt)

    def space(self) -> int:
        return self._days or 1


class _YearToken(_Segment):
    min_len = max_len = 4

    def __init__(self, mode: str, date_range: tuple[date, date] | None) -> None:
        if mode not in ("random", "current"):
            raise PatternError("{{YEAR}} mode must be 'random' or 'current'")
        self.mode = mode
        self._years = date_range[1].year - date_range[0].year + 1 if date_range else None

    def space(self) -> int:
        return (self._years or 1) if self.mode == "random" else 1

    def generate(self, ctx, before):
        if self.mode == "current":
            if ctx.reference_date is None:
                raise PatternError("{{YEAR:current}} needs the template's reference date")
            return f"{ctx.reference_date.year:04d}"
        lo, hi = _date_range(ctx)
        return f"{ctx.rng.randint(lo.year, hi.year):04d}"


class _ColToken(_Segment):
    max_len = None

    def __init__(self, name: str) -> None:
        self.name = name.upper()
        self.dependencies = frozenset({self.name})

    def generate(self, ctx, before):
        value = ctx.row.get(self.name)
        return "" if value is None else str(value)


class _ListToken(_Segment):
    def __init__(self, path: str, loader: Callable[[str], list[str]] | None) -> None:
        self.path = path
        self.values: list[str] | None = None
        self.max_len = None
        if loader is not None:
            self._bind(loader)

    def _bind(self, loader) -> None:
        self.values = loader(self.path)
        if not self.values:
            raise PatternError(f"{{{{LIST:{self.path}}}}} is empty")
        self.min_len = min(len(v) for v in self.values)
        self.max_len = max(len(v) for v in self.values)

    def space(self) -> int:
        return len(set(self.values)) if self.values else 1

    def generate(self, ctx, before):
        if self.values is None:
            if ctx.list_loader is None:
                raise PatternError(f"{{{{LIST:{self.path}}}}} needs a list loader")
            self._bind(ctx.list_loader)
        return ctx.rng.choice(self.values)


class _CheckToken(_Segment):
    def __init__(self, algorithm: str, ten: str | None) -> None:
        algorithm = algorithm.lower()
        if algorithm not in ("luhn", "verhoeff", "mod97", "mod11"):
            raise PatternError(f"Unknown check algorithm {algorithm!r}")
        self.algorithm = algorithm
        self.ten = ten
        self.min_len = self.max_len = 2 if algorithm == "mod97" else 1

    def generate(self, ctx, before):
        if self.algorithm == "mod97":
            if not any(c.isalnum() for c in before):
                raise PatternError("{{CHECK:mod97}} has nothing to check")
            return checksums.mod97_check_digits(before)
        if not any(c.isdigit() for c in before):
            raise PatternError(f"{{{{CHECK:{self.algorithm}}}}} needs digits before it")
        if self.algorithm == "luhn":
            return checksums.luhn_check_digit(before)
        if self.algorithm == "verhoeff":
            return checksums.verhoeff_check_digit(before)
        value = checksums.mod11_check_value(before)
        if value == 10:
            if self.ten:
                return self.ten
            raise _Redraw()
        return str(value)


def split_pattern(text: str) -> list[tuple[str, str]]:
    """[('regex', '...'), ('token', 'SEQ:6'), ...]"""
    parts: list[tuple[str, str]] = []
    i = 0
    while True:
        j = text.find("{{", i)
        if j < 0:
            break
        k = text.find("}}", j + 2)
        if k < 0:
            raise PatternError(f"Unclosed '{{{{' in pattern {text!r}")
        if j > i:
            parts.append(("regex", text[i:j]))
        parts.append(("token", text[j + 2:k].strip()))
        i = k + 2
    if i < len(text):
        parts.append(("regex", text[i:]))
    return parts


def _make_token(inner: str, list_loader, date_range) -> _Segment:
    name, _, arg = inner.partition(":")
    name = name.strip().upper()
    arg = arg.strip()
    if name == "SEQ":
        if not arg.isdigit() or int(arg) < 1:
            raise PatternError("{{SEQ:n}} needs a positive width, e.g. {{SEQ:6}}")
        return _SeqToken(int(arg))
    if name == "DATE":
        if not arg:
            raise PatternError("{{DATE:fmt}} needs a format, e.g. {{DATE:YYYYMMDD}}")
        return _DateToken(arg, date_range)
    if name == "YEAR":
        return _YearToken(arg.lower() or "random", date_range)
    if name == "COL":
        if not arg:
            raise PatternError("{{COL:name}} needs a column name")
        return _ColToken(arg)
    if name == "LIST":
        if not arg:
            raise PatternError("{{LIST:file.csv}} needs a file name")
        return _ListToken(arg, list_loader)
    if name == "CHECK":
        algorithm, _, ten = arg.partition(":")
        return _CheckToken(algorithm.strip(), ten.strip() or None)
    raise PatternError(f"Unknown token {{{{{inner}}}}}")


class TokenPattern:
    def __init__(self, text: str, max_repeat: int = DEFAULT_MAX_REPEAT,
                 max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                 list_loader: Callable[[str], list[str]] | None = None,
                 date_range: tuple[date, date] | None = None) -> None:
        if not text:
            raise PatternError("Pattern is empty")
        self.text = text
        self.max_attempts = max_attempts
        self.segments: list[_Segment] = []
        for kind, part in split_pattern(text):
            if kind == "regex":
                try:
                    self.segments.append(_RegexSegment(part, max_repeat, max_attempts))
                except PatternError as exc:
                    raise PatternError(f"In pattern {text!r}, regex segment {part!r}: {exc}") from exc
            else:
                self.segments.append(_make_token(part, list_loader, date_range))

    def dependencies(self) -> set[str]:
        deps: set[str] = set()
        for seg in self.segments:
            deps |= seg.dependencies
        return deps

    def length_range(self) -> tuple[int, int | None]:
        lo = sum(s.min_len for s in self.segments)
        his = [s.max_len for s in self.segments]
        return lo, (None if any(h is None for h in his) else sum(his))

    def value_space(self) -> int:
        total = 1
        for seg in self.segments:
            total = min(total * max(seg.space(), 1), 10 ** 30)
        return total

    def sequence_limit(self) -> int | None:
        """The first number the narrowest {{SEQ}} cannot hold, or None without one."""
        widths = [s.width for s in self.segments if isinstance(s, _SeqToken)]
        return 10 ** min(widths) if widths else None

    def sequence_tokens(self) -> int:
        """How many sequence numbers one value uses."""
        return sum(1 for s in self.segments if isinstance(s, _SeqToken))

    def may_redraw(self) -> bool:
        """Can one value use up more sequence numbers than it shows? {{CHECK:mod11}} draws again when it gives 10."""
        return any(isinstance(s, _CheckToken) and s.algorithm == "mod11" for s in self.segments)

    def sequence_cut(self, length: int) -> bool:
        """Would cutting values to length remove the end of every {{SEQ}}, so that values repeat?"""
        end = 0
        found = False
        for seg in self.segments:
            if seg.max_len is None:
                return False  # the position cannot be known before generating
            end += seg.max_len
            if isinstance(seg, _SeqToken):
                if end <= length:
                    return False
                found = True
        return found

    @property
    def has_sequence(self) -> bool:
        return any(isinstance(s, _SeqToken) for s in self.segments)

    def generate(self, ctx: TokenContext) -> str:
        for _ in range(self.max_attempts):
            out: list[str] = []
            try:
                for seg in self.segments:
                    out.append(seg.generate(ctx, "".join(out)))
            except _Redraw:
                continue
            return "".join(out)
        raise PatternError(f"Pattern {self.text!r} could not be satisfied in {self.max_attempts} attempts")


_TOKEN_RE = re.compile(r"\{\{.*?\}\}")


def has_tokens(text: str) -> bool:
    return bool(_TOKEN_RE.search(text))
