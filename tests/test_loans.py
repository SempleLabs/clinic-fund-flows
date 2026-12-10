from datetime import date
from decimal import Decimal as D

from clinic_fund_flows.cli import main
from clinic_fund_flows.config import Loan
from clinic_fund_flows.loans import balance_as_of, schedule


def test_dallas_startup_loan_matches_the_plan(cfg):
    rows = schedule(cfg.clinic("tx-dallas").loans[0])
    got = [(p.due, p.payment, p.interest, p.principal, p.balance) for p in rows[:6]]
    assert got == [
        (date(2026, 1, 31), D("4700.45"), D("1000.00"), D("3700.45"), D("146299.55")),
        (date(2026, 2, 28), D("4700.45"), D("975.33"), D("3725.12"), D("142574.43")),
        (date(2026, 3, 31), D("4700.45"), D("950.50"), D("3749.95"), D("138824.48")),
        (date(2026, 4, 30), D("4700.45"), D("925.50"), D("3774.95"), D("135049.53")),
        (date(2026, 5, 31), D("4700.45"), D("900.33"), D("3800.12"), D("131249.41")),
        (date(2026, 6, 30), D("4700.45"), D("875.00"), D("3825.45"), D("127423.96")),
    ]


def test_final_payment_clears_the_balance(cfg):
    for clinic in cfg.clinics:
        for loan in clinic.loans:
            rows = schedule(loan)
            assert len(rows) == loan.term_months
            assert rows[-1].balance == 0
            assert sum(p.principal for p in rows) == loan.principal
            assert all(p.payment == p.interest + p.principal for p in rows)


def test_zero_rate_advance(cfg):
    rows = schedule(cfg.clinic("tx-austin").loans[0])
    assert [p.payment for p in rows] == [D("2000.00")] * 6
    assert all(p.interest == 0 for p in rows)


def test_zero_rate_with_uneven_division():
    rows = schedule(Loan(id="a", kind="advance", principal="100.00", annual_rate="0", term_months=3,
                         first_payment=date(2026, 1, 31)))
    assert [p.payment for p in rows] == [D("33.33"), D("33.33"), D("33.34")]


def test_balance_as_of(cfg):
    loan = cfg.clinic("tx-dallas").loans[0]
    assert balance_as_of(loan, date(2026, 1, 30)) == D("150000.00")
    assert balance_as_of(loan, date(2026, 3, 30)) == D("142574.43")
    assert balance_as_of(loan, date(2026, 3, 31)) == D("138824.48")
    assert balance_as_of(loan, date(2040, 1, 1)) == 0


def test_loan_schedule_command(config_dir, capsys):
    assert main(["--config", str(config_dir), "loan-schedule", "--clinic", "tx-dallas"]) == 0
    assert "138,824.48" in capsys.readouterr().out
