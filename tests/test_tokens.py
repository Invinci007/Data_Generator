import random
from datetime import date

import pytest

from tdg.engine import checksums
from tdg.engine.errors import PatternError
from tdg.engine.tokens import TokenContext, TokenPattern, split_pattern


def ctx(seed=1, **kw):
    counter = iter(range(127, 10_000))
    defaults = dict(rng=random.Random(seed), next_sequence=lambda: next(counter),
                    date_min=date(2025, 1, 1), date_max=date(2025, 12, 31), reference_date=date(2026, 10, 27))
    defaults.update(kw)
    return TokenContext(**defaults)


def test_split_keeps_quantifier_next_to_token():
    assert split_pattern("EST-[0-9]{2}{{SEQ:5}}") == [("regex", "EST-[0-9]{2}"), ("token", "SEQ:5")]


def test_employee_id_example():
    value = TokenPattern("EST-[0-9]{2}{{SEQ:5}}").generate(ctx())
    assert value.startswith("EST-") and value.endswith("00127") and len(value) == 11


def test_year_current_and_date():
    c = ctx()
    assert TokenPattern("POL/{{YEAR:current}}/[A-Z]{3}").generate(c).startswith("POL/2026/")
    value = TokenPattern("{{DATE:YYYYMMDD}}").generate(c)
    assert value.startswith("2025") and len(value) == 8


def test_col_and_check_digit():
    c = ctx(row={"BRANCH_CODE": "BLR01"})
    value = TokenPattern(r"{{COL:BRANCH_CODE}}\d{9}{{CHECK:luhn}}").generate(c)
    assert value.startswith("BLR01") and len(value) == 15
    assert checksums.luhn_valid(value[5:]) or checksums.luhn_check_digit(value[:-1]) == value[-1]


def test_mod11_never_emits_ten_without_substitute():
    pattern = TokenPattern(r"\d{8}{{CHECK:mod11}}")
    c = ctx(seed=3)
    for _ in range(300):
        value = pattern.generate(c)
        assert len(value) == 9 and value[-1].isdigit()
        assert checksums.mod11_valid(value)


def test_list_token_uses_loader():
    pattern = TokenPattern("{{LIST:x.csv}}-[0-9]", list_loader=lambda name: ["AA", "BB"])
    assert pattern.generate(ctx())[:2] in ("AA", "BB")
    assert pattern.length_range() == (4, 4)


def test_dependencies_and_lengths():
    pattern = TokenPattern("CIF[0-9]{3}{{SEQ:7}}")
    assert pattern.dependencies() == set()
    assert pattern.length_range() == (13, 13)
    assert TokenPattern("{{COL:A}}x").dependencies() == {"A"}


def test_value_space_uses_date_range():
    pattern = TokenPattern("{{DATE:YYYYMMDD}}[0-9]{2}", date_range=(date(2025, 1, 1), date(2025, 1, 10)))
    assert pattern.value_space() == 10 * 100


@pytest.mark.parametrize("bad", ["{{SEQ:x}}", "{{NOPE}}", "abc{{SEQ:3", "(a{{SEQ:3}})", "{{CHECK:md5}}"])
def test_bad_patterns(bad):
    with pytest.raises(PatternError):
        TokenPattern(bad)
