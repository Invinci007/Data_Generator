import random
import re

import pytest

from tdg.engine.errors import PatternError
from tdg.engine.regex_gen import RegexGenerator

PATTERNS = [
    r"[A-Z]{3}[0-9]{4}",
    r"\d{6}",
    r"\w{4,8}",
    r"(KA|MH|TN|DL)[0-9]{2}[A-Z]{2}[0-9]{4}",
    r"(ab|cd)-\1",
    r"[^aeiou]{5}",
    r"x[^y]z",
    r"a+b*c?",
    r"^EMP\d{3}$",
    r"(?i)abc[0-9]",
    r"(?:ab)+",
    r"[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z][0-9]{6}[A-D]",
    r".{3}",
    r"\S\s\S",
]


@pytest.mark.parametrize("pattern", PATTERNS)
def test_every_sample_fullmatches(pattern):
    gen = RegexGenerator(pattern)
    rng = random.Random(5)
    compiled = re.compile(pattern, re.ASCII)
    for _ in range(200):
        value = gen.generate(rng)
        assert compiled.fullmatch(value), (pattern, value)


def test_unbounded_repeat_is_capped():
    gen = RegexGenerator("a+", max_repeat=3)
    rng = random.Random(1)
    assert all(1 <= len(gen.generate(rng)) <= 4 for _ in range(100))
    assert gen.length_range() == (1, 4)


def test_length_range_and_space():
    gen = RegexGenerator(r"[A-Z]{3}\d{2}")
    assert gen.length_range() == (5, 5)
    assert gen.value_space() == 26 ** 3 * 100
    assert RegexGenerator("(a|bb)").length_range() == (1, 2)


def test_reproducible():
    gen = RegexGenerator(r"[A-Z0-9]{10}")
    a = [gen.generate(random.Random(42)) for _ in range(3)]
    b = [gen.generate(random.Random(42)) for _ in range(3)]
    assert a == b


@pytest.mark.parametrize("pattern", [r"(?=a)b", r"(?<=a)b", r"a\bb", r"a^b", r"(a)?(?(1)b|c)", r"[é-ü]"])
def test_unsupported_constructs_rejected(pattern):
    with pytest.raises(PatternError):
        RegexGenerator(pattern)


def test_invalid_regex_rejected():
    with pytest.raises(PatternError):
        RegexGenerator("[A-Z")
