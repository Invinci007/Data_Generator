import random

from tdg.engine import checksums as cs


def test_luhn_known_values():
    assert cs.luhn_check_digit("7992739871") == "3"
    assert cs.luhn_valid("79927398713")
    assert cs.luhn_valid("4111111111111111")
    assert not cs.luhn_valid("4111111111111112")


def test_verhoeff_known_values():
    assert cs.verhoeff_check_digit("236") == "3"
    assert cs.verhoeff_valid("2363")
    assert not cs.verhoeff_valid("2364")


def test_verhoeff_round_trip():
    rng = random.Random(1)
    for _ in range(200):
        payload = "".join(str(rng.randint(0, 9)) for _ in range(11))
        assert cs.verhoeff_valid(payload + cs.verhoeff_check_digit(payload))


def test_iban_known_values():
    assert cs.iban_valid("GB82WEST12345698765432")
    assert cs.iban_valid("DE89 3704 0044 0532 0130 00")
    assert cs.iban_check_digits("GB", "WEST12345698765432") == "82"
    assert not cs.iban_valid("GB83WEST12345698765432")


def test_mod11_round_trip():
    rng = random.Random(2)
    for _ in range(200):
        payload = "".join(str(rng.randint(0, 9)) for _ in range(9))
        value = cs.mod11_check_value(payload)
        assert 0 <= value <= 10
        check = "X" if value == 10 else str(value)
        assert cs.mod11_valid(payload + check)
