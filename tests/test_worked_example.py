"""The worked clinic-day and worked month must reproduce to the cent."""

from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import fees

DAY = date(2026, 3, 10)


@pytest.mark.parametrize(
    "name, estimate, actual, true_up, due",
    [
        ("mso_fee", "10410.00", "10200.00", "-210.00", date(2026, 3, 10)),
        ("royalty", "1041.00", "1020.00", "-21.00", date(2026, 3, 13)),
        ("brand_fund", "173.50", "170.00", "-3.50", date(2026, 3, 13)),
        ("state_program_fee", "86.75", "85.00", "-1.75", date(2026, 4, 5)),
    ],
)
def test_clinic_day_fee_math(cfg, name, estimate, actual, true_up, due):
    fee = next(f for f in cfg.clinic("tx-dallas").fees if f.name == name)
    gross, net = D("17350.00"), D("17000.00")
    assert fees.estimate(fee, gross) == D(estimate)
    assert fees.actual(fee, net) == D(actual)
    assert fees.true_up(fee, net, fees.estimate(fee, gross)) == D(true_up)
    assert fees.due_date(fee, DAY, cfg.calendar) == due


@pytest.mark.parametrize(
    "name, estimated, actual, true_up",
    [
        ("mso_fee", "247200.00", "243000.00", "-4200.00"),
        ("royalty", "24720.00", "24300.00", "-420.00"),
        ("brand_fund", "4120.00", "4050.00", "-70.00"),
        ("state_program_fee", "2060.00", "2025.00", "-35.00"),
        ("state_compliance_fee", "0.00", "250.00", "0.00"),
        ("technology_fee", "0.00", "1500.00", "0.00"),
    ],
)
def test_month_fee_math(cfg, name, estimated, actual, true_up):
    fee = next(f for f in cfg.clinic("tx-dallas").fees if f.name == name)
    assert fees.estimate(fee, D("412000.00")) == D(estimated)
    assert fees.actual(fee, D("405000.00")) == D(actual)
    assert fees.true_up(fee, D("405000.00"), D(estimated)) == D(true_up)
