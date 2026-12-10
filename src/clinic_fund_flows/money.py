"""Money helpers. The only place Decimal and integer cents are converted."""

from decimal import ROUND_HALF_UP, Decimal

Money = Decimal
CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def q(x: Decimal | int | str) -> Money:
    """Round to cents, half up."""
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def to_cents(x: Decimal) -> int:
    """Convert an amount to integer cents. Refuses amounts that are not whole cents."""
    cents = x * 100
    if cents != cents.to_integral_value():
        raise ValueError(f"{x} is not a whole number of cents; round it with q() first")
    return int(cents)


def from_cents(cents: int | None) -> Money:
    return (Decimal(cents or 0) / 100).quantize(CENT)


def fmt(x: Decimal) -> str:
    """12,345.67, with negatives as (12,345.67)."""
    value = q(x)
    return f"({-value:,.2f})" if value < 0 else f"{abs(value):,.2f}"


def fmt_rate(rate: Decimal) -> str:
    """0.005 -> 0.5%."""
    text = f"{rate * 100:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text}%"
