"""Check-digit algorithms: Luhn, Verhoeff, ISO 7064 mod 97-10 (IBAN) and weighted mod 11."""
from __future__ import annotations


def _digits(text: str) -> list[int]:
    return [int(c) for c in text if c.isdigit()]


# --- Luhn -------------------------------------------------------------------

def luhn_check_digit(payload: str) -> str:
    """Check digit to append to payload. Non-digit characters are ignored."""
    total = 0
    for i, d in enumerate(reversed(_digits(payload))):
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def luhn_valid(number: str) -> bool:
    digits = "".join(c for c in number if c.isdigit())
    return len(digits) >= 2 and luhn_check_digit(digits[:-1]) == digits[-1]


# --- Verhoeff ---------------------------------------------------------------

_V_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_V_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_V_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_check_digit(payload: str) -> str:
    c = 0
    for i, d in enumerate(reversed(_digits(payload))):
        c = _V_D[c][_V_P[(i + 1) % 8][d]]
    return str(_V_INV[c])


def verhoeff_valid(number: str) -> bool:
    c = 0
    for i, d in enumerate(reversed(_digits(number))):
        c = _V_D[c][_V_P[i % 8][d]]
    return c == 0


# --- ISO 7064 mod 97-10 (IBAN) ------------------------------------------------

def _alnum_to_digits(text: str) -> str:
    """A-Z become 10-35, digits stay; anything else is dropped."""
    return "".join(str(int(c, 36)) for c in text.upper() if c.isalnum() and c.isascii())


def mod97_check_digits(payload: str) -> str:
    """Two check digits for payload (letters converted as in IBAN)."""
    n = int(_alnum_to_digits(payload) + "00")
    return f"{98 - n % 97:02d}"


def iban_check_digits(country: str, bban: str) -> str:
    return mod97_check_digits(bban + country.upper())


def iban_valid(iban: str) -> bool:
    s = "".join(iban.split()).upper()
    if len(s) < 5:
        return False
    return int(_alnum_to_digits(s[4:] + s[:4])) % 97 == 1


# --- weighted mod 11 ----------------------------------------------------------

def mod11_check_value(payload: str) -> int:
    """Weights 2..7 repeating from the right. Returns 0..10; 10 has no single-digit form."""
    total = sum(d * (2 + i % 6) for i, d in enumerate(reversed(_digits(payload))))
    r = 11 - total % 11
    return 0 if r == 11 else r


def mod11_valid(number: str, ten: str = "X") -> bool:
    s = number.strip()
    if len(s) < 2:
        return False
    last = s[-1].upper()
    expected = mod11_check_value(s[:-1])
    if expected == 10:
        return last == ten.upper()
    return last == str(expected)


ALGORITHMS = ("luhn", "verhoeff", "mod97", "mod11", "none")
