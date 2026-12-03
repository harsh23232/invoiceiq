"""Exact decimal storage for money, rates and quantities.

Values are stored as scaled integers (BIGINT) and surfaced in Python as Decimal:
  Money     -> integer paise          (scale 2)  73400.00 -> 7340000
  Percent   -> integer hundredths     (scale 2)  18.00    -> 1800
  Quantity  -> integer ten-thousandths (scale 4) 41.5     -> 415000

Binary floats are rejected at bind time, and values with more decimal places than the
column scale raise instead of being silently rounded. SQL SUM() over these columns stays
exact because it adds integers.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import BigInteger
from sqlalchemy.types import TypeDecorator

MONEY_SCALE = 2
QUANTITY_SCALE = 4


class ScaledDecimal(TypeDecorator):
    impl = BigInteger
    cache_ok = True

    def __init__(self, scale: int):
        super().__init__()
        self.scale = scale
        self._factor = Decimal(10) ** scale
        self._quantum = Decimal(1).scaleb(-scale)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return to_scaled_int(value, self.scale)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return (Decimal(int(value)) / self._factor).quantize(self._quantum)


def to_scaled_int(value, scale: int) -> int:
    if isinstance(value, (float, bool)):
        raise TypeError(f"Refusing {type(value).__name__} {value!r}: use Decimal or str for exact amounts")
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Not a decimal value: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite decimal: {value!r}")
    scaled = d.scaleb(scale)
    if scaled != scaled.to_integral_value():
        raise ValueError(f"{value!r} has more than {scale} decimal places")
    return int(scaled)


def Money() -> ScaledDecimal:  # noqa: N802 - reads like a type
    return ScaledDecimal(MONEY_SCALE)


def Percent() -> ScaledDecimal:  # noqa: N802
    return ScaledDecimal(2)


def Quantity() -> ScaledDecimal:  # noqa: N802
    return ScaledDecimal(QUANTITY_SCALE)


def parse_decimal(text: str, max_places: int, *, field: str = "value") -> Decimal:
    """Strict parser for seed/API strings: no floats, no excess precision, no blanks."""
    if text is None or str(text).strip() == "":
        raise ValueError(f"{field} is required")
    try:
        d = Decimal(str(text).strip())
    except InvalidOperation as exc:
        raise ValueError(f"{field} is not a decimal: {text!r}") from exc
    if not d.is_finite():
        raise ValueError(f"{field} is not finite: {text!r}")
    if -d.as_tuple().exponent > max_places:
        raise ValueError(f"{field} {text!r} has more than {max_places} decimal places")
    return d


def format_money(d: Decimal) -> str:
    return f"{d.quantize(Decimal('0.01')):.2f}"


def format_quantity(d: Decimal) -> str:
    """41.5000 -> '41.5', 200.0000 -> '200'."""
    s = format(d.normalize(), "f")
    return s
