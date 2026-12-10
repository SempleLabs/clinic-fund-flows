from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import fees
from clinic_fund_flows.config import Fee


def pct(rate, settle="weekly"):
    return Fee(name="x", payer="franchise", payee="franchisor", basis="pct_net_collections", rate=rate,
               settle=settle, expense_account="6100", revenue_account="4200")


FLAT = Fee(name="y", payer="franchise", payee="franchisor", basis="flat_monthly", amount="1500.00",
           settle="monthly", expense_account="6120", revenue_account="4220")


def test_estimate_rounds_half_up():
    assert fees.estimate(pct("0.005"), D("33.33")) == D("0.17")  # 0.16665
    assert fees.estimate(pct("0.005"), D("33.00")) == D("0.17")  # 0.165 exactly


def test_flat_fee_has_no_estimate_and_no_true_up():
    assert fees.estimate(FLAT, D("17350.00")) == 0
    assert fees.actual(FLAT, D("405000.00")) == D("1500.00")
    assert fees.true_up(FLAT, D("405000.00"), D(0)) == 0


def test_true_up_absorbs_daily_rounding():
    fee = pct("0.005")
    days = [D("33.33")] * 3
    estimates = sum(fees.estimate(fee, g) for g in days)
    assert estimates == D("0.51")
    assert fees.true_up(fee, sum(days), estimates) == D("-0.01")


@pytest.mark.parametrize(
    "settle, accrued, due",
    [
        ("daily", date(2026, 3, 10), date(2026, 3, 10)),
        ("weekly", date(2026, 3, 10), date(2026, 3, 13)),
        ("weekly", date(2026, 3, 13), date(2026, 3, 13)),  # a Friday settles the same day
        ("weekly", date(2026, 3, 14), date(2026, 3, 20)),
        ("weekly", date(2026, 3, 28), date(2026, 4, 3)),  # crosses month-end
        ("monthly", date(2026, 3, 1), date(2026, 4, 5)),
        ("monthly", date(2026, 3, 31), date(2026, 4, 5)),
        ("monthly", date(2026, 12, 31), date(2027, 1, 5)),
    ],
)
def test_due_dates(cfg, settle, accrued, due):
    assert fees.due_date(pct("0.06", settle), accrued, cfg.calendar) == due
