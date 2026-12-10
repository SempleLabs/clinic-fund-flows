"""The worked clinic-day and worked month must reproduce to the cent."""

from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import daily, fees, ledger
from clinic_fund_flows.generator import record
from clinic_fund_flows.intercompany import settle
from clinic_fund_flows.monthend import run_month_end
from clinic_fund_flows.periods import days_in
from clinic_fund_flows.statements import build_statement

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


@pytest.fixture
def clinic_day(conn, cfg, preparer, approver, reconciler):
    """The 2.3 activity, run through the real daily cycle with no opening balances."""
    c = cfg.clinic("tx-dallas")
    for entity, kind, account, amount, label in [
        (c.pc, "settlement_card", "4000", "14250.00", "card"),
        (c.pc, "settlement_ach", "4000", "3100.00", "ach"),
        (c.pc, "refund", "4050", "350.00", "refund"),
        (c.pc, "expense", "6210", "1200.00", "supplies"),
        (c.franchise, "expense", "6310", "2400.00", "payroll"),
    ]:
        record(conn, c.clinic_id, entity, DAY, kind, account, D(amount), label)
    daily.run_day(conn, cfg, DAY, preparer, approver, reconciler)
    return conn


PC, FE, FR = "tx-dallas-pc", "tx-dallas-fe", "franchisor"


@pytest.mark.parametrize(
    "entity, account, counterparty, balance",
    [
        (PC, "1000", None, "5390.00"),
        (PC, "4000", None, "-17350.00"),
        (PC, "4050", None, "350.00"),
        (PC, "6210", None, "1200.00"),
        (PC, "6000", None, "10410.00"),
        (PC, "1300", FE, "0.00"),
        (FE, "1000", None, "8010.00"),
        (FE, "4100", None, "-10410.00"),
        (FE, "6310", None, "2400.00"),
        (FE, "6100", None, "1041.00"),
        (FE, "6110", None, "173.50"),
        (FE, "6130", None, "86.75"),
        (FE, "1300", PC, "0.00"),
        (FE, "1300", FR, "-1301.25"),
        (FR, "1000", None, "0.00"),
        (FR, "1300", FE, "1301.25"),
        (FR, "4200", None, "-1041.00"),
        (FR, "4210", None, "-173.50"),
        (FR, "4230", None, "-86.75"),
    ],
)
def test_clinic_day_ties_out(clinic_day, entity, account, counterparty, balance):
    assert ledger.balance(clinic_day, entity, account, DAY, counterparty) == D(balance)


def test_clinic_day_transfer_was_dual_approved(clinic_day):
    (t,) = clinic_day.execute("SELECT * FROM transfers").fetchall()
    assert (t["amount_cents"], t["status"], t["prepared_by"], t["approved_by"]) == (1041000, "EXECUTED", "dlee", "mreyes")


@pytest.fixture
def month(opened, clean_cfg, preparer, approver, reconciler):
    """The 2.4 month totals, spread over 26 clinic days and run through every step."""
    cfg, c = clean_cfg, clean_cfg.clinic("tx-dallas")
    open_days = [d for d in days_in("2026-03") if d.weekday() != 6]
    gross = [D("15700.00")] * 22 + [D("16600.00"), D("16000.00"), D("17000.00"), D("17000.00")]
    assert len(open_days) == 26 and sum(gross) == D("412000.00") and sum(gross[-3:]) == D("50000.00")
    for day, amount in zip(open_days, gross):
        record(opened, c.clinic_id, c.pc, day, "settlement_card", "4000", amount, "card")
    record(opened, c.clinic_id, c.pc, DAY, "refund", "4050", D("7000.00"), "refund")
    daily.run_month(opened, cfg, "2026-03", preparer, approver, reconciler)
    run_month_end(opened, cfg, "2026-03")
    return opened


def test_month_end_statement(month, clean_cfg, preparer, approver):
    s = build_statement(month, clean_cfg, "tx-dallas", "2026-03")
    assert (s.gross, s.refunds, s.net) == (D("412000.00"), D("7000.00"), D("405000.00"))

    got = {f.label.split(",")[0]: (f.estimated, f.actual, f.true_up, f.paid, f.due) for f in s.fees}
    assert got == {
        "MSO fee": (D("247200.00"), D("243000.00"), D("-4200.00"), D("247200.00"), D("-4200.00")),
        "Royalty": (D("24720.00"), D("24300.00"), D("-420.00"), D("21720.00"), D("2580.00")),
        "Brand fund": (D("4120.00"), D("4050.00"), D("-70.00"), D("3620.00"), D("430.00")),
        "Technology fee": (D(0), D("1500.00"), D(0), D(0), D("1500.00")),
        "TX state program fee": (D("2060.00"), D("2025.00"), D("-35.00"), D(0), D("2025.00")),
        "TX state compliance fee": (D(0), D("250.00"), D(0), D(0), D("250.00")),
    }
    to_franchisor = s.fees_between("franchise", "franchisor")
    assert sum(f.actual for f in to_franchisor) == D("32125.00")
    assert sum(f.paid for f in to_franchisor) == D("25340.00")
    assert s.franchisor_fees_due == D("6785.00")
    assert (s.reserve_required, s.reserve_held, s.reserve_adjustment) == (D("20250.00"), D("18000.00"), D("2250.00"))
    assert s.net_settlement == D("9035.00")
    assert s.settlement_date == date(2026, 4, 5)
    (loan,) = s.loans
    assert (loan.opening, loan.payment.interest, loan.payment.principal, loan.closing) == (
        D("142574.43"), D("950.50"), D("3749.95"), D("138824.48"))

    # The ledger agrees, and so does the cash that actually moves on 5 April.
    assert ledger.balance(month, FE, "1300", date(2026, 3, 31), FR) == D("-9035.00")
    assert ledger.balance(month, FE, "1300", date(2026, 3, 31), PC) == D("-4200.00")
    settle(month, clean_cfg, date(2026, 4, 5), preparer, approver)
    moved = {(t["from_account_id"], t["to_account_id"]): t["amount_cents"]
             for t in month.execute("SELECT * FROM transfers WHERE value_date = '2026-04-05'")}
    assert moved[("ba-tx-dallas-fe", "ba-franchisor")] == 903500
    assert moved[("ba-tx-dallas-fe", "ba-tx-dallas-pc")] == 420000
