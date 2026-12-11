from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import daily, intercompany, ledger, transfers
from clinic_fund_flows.bankrec import reconcile
from clinic_fund_flows.close import close_period, run_checks
from clinic_fund_flows.cli import main
from clinic_fund_flows.db import add_bank_line
from clinic_fund_flows.errors import ClosedPeriodError, CloseBlockedError, InvalidTransitionError
from clinic_fund_flows.generator import generate
from clinic_fund_flows.ledger import cr, dr
from clinic_fund_flows.monthend import run_month_end

MONTH, END = "2026-03", date(2026, 3, 31)
PC, FE, FR = "tx-dallas-pc", "tx-dallas-fe", "franchisor"


def failed(conn, cfg):
    return [r.id for r in run_checks(conn, cfg, MONTH) if not r.passed]


def test_clean_month_passes_and_locks(ready, clean_cfg, approver):
    results = close_period(ready, clean_cfg, MONTH, approver)
    assert [r.id for r in results] == [f"C{n:02}" for n in range(1, 12)]
    assert all(r.passed for r in results)
    lines = [dr("6210", D(1)), cr("1000", D(1))]
    with pytest.raises(ClosedPeriodError):
        ledger.post(ready, PC, END, lines, "Late", "activity", "late")
    with pytest.raises(InvalidTransitionError):
        close_period(ready, clean_cfg, MONTH, approver)
    ledger.post(ready, PC, date(2026, 4, 1), lines, "April", "activity", "april")


def test_blocked_close_names_the_checks_and_stays_open(ready, clean_cfg, approver):
    ledger.post(ready, PC, END, [dr("6210", D(5)), cr("1300", D(5), FE)], "One-sided", "activity", "x")
    with pytest.raises(CloseBlockedError, match="C02") as caught:
        close_period(ready, clean_cfg, MONTH, approver)
    assert [c.id for c in caught.value.failed] == ["C02"]
    assert ledger.period_status(ready, MONTH) == "OPEN"


# Each function breaks one thing. The list is every check that should notice.


def unbalanced_entry(conn, cfg):  # ledger.post refuses this, so write around it
    conn.execute("INSERT INTO journal_entries (id, entity_id, entry_date, memo, source) VALUES (99999, ?, ?, 'x', 'activity')",
                 (PC, END.isoformat()))
    conn.execute("INSERT INTO journal_lines (entry_id, account, amount_cents) VALUES (99999, '6210', 100)")


def one_sided_intercompany(conn, cfg):
    ledger.post(conn, PC, END, [dr("6210", D(5)), cr("1300", D(5), FE)], "x", "activity", "x")


def self_approved(conn, cfg):
    conn.execute("UPDATE transfers SET prepared_by = 'mreyes' WHERE id = 1")


def approver_without_the_role(conn, cfg):
    conn.execute("UPDATE transfers SET approved_by = 'dlee', prepared_by = 'akim' WHERE id = 1")


def open_request(conn, cfg):
    transfers.request(conn, "ba-tx-dallas-pc", "ba-tx-dallas-fe", D(1), END, "settlement", "x", cfg.user("dlee"))


def missing_rec(conn, cfg):
    conn.execute("UPDATE reconciliations SET rec_date = '2026-03-14' WHERE rec_date = '2026-03-15' AND bank_account_id = 'ba-franchisor'")


def reconciler_moved_cash(conn, cfg):
    conn.execute("UPDATE reconciliations SET reconciled_by = 'mreyes' WHERE rec_date = '2026-03-15' AND bank_account_id = 'ba-franchisor'")


def unexplained_bank_line(conn, cfg):
    add_bank_line(conn, "ba-tx-dallas-pc", END, -3500, "Mystery", "mystery")
    reconcile(conn, "ba-tx-dallas-pc", END, cfg.user("spatel"))


def fee_expense_changed(conn, cfg):
    ledger.post(conn, FE, END, [dr("6100", D(10)), cr("6310", D(10))], "x", "adjustment", "x", "akim", "mreyes")


def reserve_short(conn, cfg):
    intercompany.accrue(conn, "tx-dallas", "reserve", "reserve", END, date(2026, 4, 5), FE, FR, D("-1.00"), "1400", "2400")


def loan_off_schedule(conn, cfg):
    ledger.post(conn, FE, END, [dr("2500", D(1), FR), cr("6400", D(1))], "x", "activity", "x")
    ledger.post(conn, FR, END, [cr("1500", D(1), FE), dr("4300", D(1))], "x", "activity", "x")


def overdue_accrual(conn, cfg):
    conn.execute("UPDATE accruals SET due_date = '2026-03-31' WHERE id = (SELECT MAX(id) FROM accruals WHERE settled = 0)")


def deferral_released_early(conn, cfg):
    ledger.post(conn, PC, END, [dr("2300", D(50)), cr("4010", D(50))], "x", "adjustment", "x", "akim", "mreyes")


@pytest.mark.parametrize(
    "break_it, noticed_by",
    [
        (unbalanced_entry, ["C01"]),
        (one_sided_intercompany, ["C02"]),
        (self_approved, ["C03"]),
        (approver_without_the_role, ["C03"]),
        (open_request, ["C04"]),
        (missing_rec, ["C05"]),
        (reconciler_moved_cash, ["C05"]),
        (unexplained_bank_line, ["C06"]),
        (fee_expense_changed, ["C07"]),
        (reserve_short, ["C08"]),
        (loan_off_schedule, ["C09"]),
        (overdue_accrual, ["C10"]),
        (deferral_released_early, ["C11"]),
    ],
)
def test_each_check_catches_its_own_problem(ready, clean_cfg, break_it, noticed_by):
    assert failed(ready, clean_cfg) == []
    break_it(ready, clean_cfg)
    assert failed(ready, clean_cfg) == noticed_by


def test_month_end_must_have_run(clean_march, clean_cfg):
    assert "C07" in failed(clean_march, clean_cfg)


def test_planted_exceptions_fail_three_checks(march, cfg):
    run_month_end(march, cfg, MONTH)
    assert failed(march, cfg) == ["C04", "C06", "C10"]


def test_the_next_month_closes_too(ready, clean_cfg, preparer, approver, reconciler):
    """Nothing here is specific to March: balances roll forward and April closes clean."""
    close_period(ready, clean_cfg, MONTH, approver)
    generate(ready, clean_cfg, "2026-04", 7)
    daily.run_month(ready, clean_cfg, "2026-04", preparer, approver, reconciler)
    run_month_end(ready, clean_cfg, "2026-04")
    assert all(r.passed for r in close_period(ready, clean_cfg, "2026-04", approver))


def test_close_command_exit_code(tmp_path, config_dir, capsys):
    base, dbarg = ["--config", str(config_dir)], ["--db", str(tmp_path / "t.db")]
    assert main([*base, "run-month", *dbarg]) == 0
    assert main([*base, "month-end", *dbarg]) == 0
    assert main([*base, "close", *dbarg]) == 1
    assert "CLOSE BLOCKED: 3 of 11 checks failed" in capsys.readouterr().out
