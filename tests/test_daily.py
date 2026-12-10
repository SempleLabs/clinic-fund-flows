from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import daily, db, ledger, transfers
from clinic_fund_flows.cli import main
from clinic_fund_flows.errors import InvalidTransitionError
from clinic_fund_flows.generator import generate
from clinic_fund_flows.intercompany import assert_mirrors
from clinic_fund_flows.periods import days_in

MONTH = "2026-03"


def test_every_day_balances_and_mirrors(opened, cfg, preparer, approver, reconciler):
    generate(opened, cfg, MONTH, 42)
    for day in days_in(MONTH):
        daily.run_day(opened, cfg, day, preparer, approver, reconciler)
        assert assert_mirrors(opened, day) == []
        for e in cfg.entities:
            assert sum(r[2] for r in ledger.trial_balance(opened, e.id, day)) == 0
            assert ledger.balance(opened, e.id, "1000", day) > 0, f"{e.id} is overdrawn on {day}"

    # 26 + 26 daily sweeps, 4 weekly settlements for each of 3 clinics, 2 loan payments
    assert db.one(opened, "SELECT COUNT(*) FROM transfers") == 66
    (left,) = transfers.pending(opened, date(2026, 3, 1), date(2026, 3, 31))
    assert (left["from_entity"], left["to_entity"], left["value_date"]) == ("tx-austin-fe", "franchisor", "2026-03-27")


def test_loan_payment_splits_interest_and_principal(opened, cfg, preparer, approver, reconciler):
    day = date(2026, 3, 31)
    daily.run_day(opened, cfg, day, preparer, approver, reconciler)
    assert ledger.balance(opened, "tx-dallas-fe", "2500", day) == D("-138824.48")
    assert ledger.balance(opened, "tx-dallas-fe", "6400", day) == D("950.50")
    assert ledger.balance(opened, "franchisor", "4300", day) == D("-950.50")
    assert ledger.balance(opened, "tx-austin-fe", "2500", day) == D("-8000.00")


def test_a_day_runs_once(opened, cfg, preparer, approver, reconciler):
    day = date(2026, 3, 10)
    daily.run_day(opened, cfg, day, preparer, approver, reconciler)
    with pytest.raises(InvalidTransitionError, match="already been run"):
        daily.run_day(opened, cfg, day, preparer, approver, reconciler)


def test_run_day_command_from_nothing(tmp_path, config_dir, capsys):
    argv = ["--config", str(config_dir), "run-day", "--db", str(tmp_path / "t.db"), "--date", "2026-03-10"]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "Running 9 earlier days" in out and "EXECUTED, prepared dlee, approved mreyes" in out
    assert main(argv) == 1
