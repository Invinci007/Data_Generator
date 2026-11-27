from datetime import date
from decimal import Decimal

import pytest

from tdg.engine.errors import ExpressionError
from tdg.engine.expr import SafeExpression


def test_arithmetic_and_case_insensitive_names():
    assert SafeExpression("amount * 0.18").evaluate({"AMOUNT": 100}) == pytest.approx(18)
    assert SafeExpression("QTY * UNIT_PRICE").names == {"QTY", "UNIT_PRICE"}


def test_decimal_and_float_mix():
    assert SafeExpression("BALANCE * 0.5").evaluate({"BALANCE": Decimal("10.00")}) == Decimal("5.000")
    assert SafeExpression("decimal(BALANCE * 0.035, 2)").evaluate({"BALANCE": Decimal("100")}) == Decimal("3.50")


def test_sql_style_syntax():
    expr = SafeExpression("COUNTRY = 'US' AND STATUS <> 'X'".replace("<>", "!="))
    assert expr.evaluate({"COUNTRY": "US", "STATUS": "A"}) is True
    assert SafeExpression("STATUS != 'CLOSED'").evaluate({"STATUS": "CLOSED"}) is False
    assert SafeExpression("X = NULL").evaluate({"X": None}) is True


def test_comparison_with_null_is_false():
    assert SafeExpression("AMOUNT > 5").evaluate({"AMOUNT": None}) is False


def test_dates_and_functions():
    assert SafeExpression("age(DOB, REF)").evaluate({"DOB": date(2000, 10, 28), "REF": date(2026, 10, 27)}) == 25
    assert SafeExpression("add_days(D, 10)").evaluate({"D": date(2026, 1, 1)}) == date(2026, 1, 11)


@pytest.mark.parametrize("bad", [
    "__import__('os')", "x.__class__", "().__class__", "open('f')", "[i for i in X]",
    "lambda: 1", "X[0]", "eval('1')", "min(a=1)",
])
def test_rejected(bad):
    with pytest.raises(ExpressionError):
        SafeExpression(bad)


def test_runtime_errors_are_expression_errors():
    with pytest.raises(ExpressionError):
        SafeExpression("1 / X").evaluate({"X": 0})
    with pytest.raises(ExpressionError):
        SafeExpression("2 ** 1000").evaluate({})
    with pytest.raises(ExpressionError):
        SafeExpression("UNKNOWN + 1").evaluate({})


def test_text_columns_in_arithmetic_behave_like_sql():
    """A VARCHAR postal code times 2 is a number, not the text repeated."""
    assert SafeExpression("POSTAL_CODE*2").evaluate({"POSTAL_CODE": "560038"}) == 1120076
    assert SafeExpression("POSTAL_CODE + 1").evaluate({"POSTAL_CODE": " 560038 "}) == 560039
    assert SafeExpression("PRICE * QTY").evaluate({"PRICE": "12.50", "QTY": 3}) == Decimal("37.50")
    assert SafeExpression("CODE / 2").evaluate({"CODE": "7"}) == 3.5
    assert SafeExpression("FIRST + ' ' + LAST").evaluate({"FIRST": "Kavya", "LAST": "Nair"}) == "Kavya Nair"
    assert SafeExpression("AMOUNT * 2").evaluate({"AMOUNT": None}) is None  # NULL in, NULL out
    with pytest.raises(ExpressionError, match="not a number"):
        SafeExpression("POSTAL_CODE * 2").evaluate({"POSTAL_CODE": "SW1A 1AA"})
    with pytest.raises(ExpressionError, match="not a number"):
        SafeExpression("CODE * 2").evaluate({"CODE": "NaN"})
