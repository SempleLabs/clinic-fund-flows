from decimal import Decimal

import pytest

from clinic_fund_flows.money import fmt, fmt_rate, from_cents, q, to_cents


def test_rounds_half_up():
    assert q("0.005") == Decimal("0.01")
    assert q("2.675") == Decimal("2.68")
    assert q("-0.005") == Decimal("-0.01")


def test_cents_round_trip():
    for text in ("0.00", "0.01", "-12.34", "17350.00"):
        assert from_cents(to_cents(Decimal(text))) == Decimal(text)


def test_to_cents_refuses_fractions_of_a_cent():
    with pytest.raises(ValueError):
        to_cents(Decimal("1.005"))


@pytest.mark.parametrize(
    "value, text",
    [("12345.67", "12,345.67"), ("-12345.67", "(12,345.67)"), ("0", "0.00"), ("-0.00", "0.00")],
)
def test_format(value, text):
    assert fmt(Decimal(value)) == text


@pytest.mark.parametrize("rate, text", [("0.60", "60%"), ("0.005", "0.5%"), ("0.0075", "0.75%"), ("0", "0%"), ("1", "100%")])
def test_format_rate(rate, text):
    assert fmt_rate(Decimal(rate)) == text
