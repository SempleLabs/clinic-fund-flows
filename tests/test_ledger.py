from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import db, ledger
from clinic_fund_flows.cli import main
from clinic_fund_flows.errors import (
    ClosedPeriodError,
    RoleError,
    SelfApprovalError,
    UnbalancedEntryError,
    UnknownAccountError,
)
from clinic_fund_flows.ledger import cr, dr

DAY = date(2026, 3, 10)


def entries(conn):
    return db.one(conn, "SELECT COUNT(*) FROM journal_entries")


def test_posts_and_reads_a_balance(conn):
    ledger.post(conn, "tx-dallas-pc", DAY, [dr("1000", D("100.00")), cr("4000", D("100.00"))], "Sale", "activity", "r1")
    assert ledger.balance(conn, "tx-dallas-pc", "1000", DAY) == D("100.00")
    assert ledger.balance(conn, "tx-dallas-pc", "4000", DAY) == D("-100.00")
    assert ledger.balance(conn, "tx-dallas-pc", "1000", date(2026, 3, 9)) == 0


def test_unbalanced_entry_is_refused_and_writes_nothing(conn):
    with pytest.raises(UnbalancedEntryError):
        ledger.post(conn, "tx-dallas-pc", DAY, [dr("1000", D("100.00")), cr("4000", D("99.99"))], "Bad", "activity", "r1")
    with pytest.raises(UnbalancedEntryError):
        ledger.post(conn, "tx-dallas-pc", DAY, [], "Empty", "activity", "r1")
    assert entries(conn) == 0
    assert db.one(conn, "SELECT COUNT(*) FROM journal_lines") == 0


@pytest.mark.parametrize(
    "entity, lines",
    [
        ("tx-dallas-fe", [dr("1000", D(1)), cr("4000", D(1))]),  # patient revenue belongs to the PC
        ("tx-dallas-pc", [dr("1000", D(1)), cr("9999", D(1))]),  # no such account
        ("tx-dallas-pc", [dr("1000", D(1)), cr("1300", D(1))]),  # intercompany without a counterparty
        ("tx-dallas-pc", [dr("1000", D(1)), cr("1300", D(1), "tx-dallas-pc")]),  # owes itself
        ("nobody", [dr("1000", D(1)), cr("4000", D(1))]),
    ],
)
def test_invalid_accounts_are_refused(conn, entity, lines):
    with pytest.raises(UnknownAccountError):
        ledger.post(conn, entity, DAY, lines, "Bad", "activity", "r1")
    assert entries(conn) == 0


def test_closed_month_is_refused(conn):
    conn.execute("INSERT INTO periods VALUES ('2026-03', 'CLOSED', '2026-04-05', 'mreyes')")
    lines = [dr("1000", D(1)), cr("4000", D(1))]
    with pytest.raises(ClosedPeriodError):
        ledger.post(conn, "tx-dallas-pc", DAY, lines, "Late", "activity", "r1")
    ledger.post(conn, "tx-dallas-pc", date(2026, 4, 1), lines, "Next month", "activity", "r2")


def test_ledger_has_no_way_to_change_an_entry():
    names = [n.lower() for n in dir(ledger)]
    assert not [n for n in names if "update" in n or "delete" in n or "remove" in n]


def test_adjustment_needs_two_people_with_the_right_roles(conn, cfg):
    lines = [dr("6330", D("35.00")), cr("1000", D("35.00"))]
    dlee, mreyes, akim, spatel = (cfg.user(u) for u in ("dlee", "mreyes", "akim", "spatel"))

    def adjust(by, ok):
        return ledger.post_adjustment(conn, "tx-austin-fe", DAY, lines, "Bank fee", "r1", by, ok)

    with pytest.raises(SelfApprovalError):
        adjust(akim, akim)
    with pytest.raises(RoleError):
        adjust(mreyes, akim)
    with pytest.raises(RoleError):
        adjust(akim, spatel)
    assert entries(conn) == 0
    adjust(dlee, akim)
    assert entries(conn) == 1


def test_opening_balances_tie_out(opened, cfg):
    day = date(2026, 3, 1)
    for e in cfg.entities:
        assert sum(r[2] for r in ledger.trial_balance(opened, e.id, day)) == 0
        assert ledger.balance(opened, e.id, "1000", day) == e.bank_account.opening_balance
    for c in cfg.clinics:
        fe = c.franchise.id
        assert ledger.balance(opened, fe, "1400", day, "franchisor") == c.reserve.opening_balance
        for ours, theirs in (("1300", "1300"), ("1400", "2400"), ("2500", "1500")):
            assert ledger.balance(opened, fe, ours, day, "franchisor") + ledger.balance(opened, "franchisor", theirs, day, fe) == 0
    assert ledger.balance(opened, "tx-dallas-fe", "2500", day) == D("-142574.43")
    assert ledger.balance(opened, "tx-austin-fe", "2500", day) == D("-10000.00")


def test_transaction_rolls_back_to_its_own_start(conn):
    with db.transaction(conn):
        conn.execute("INSERT INTO daily_runs VALUES ('2026-03-01')")
        with pytest.raises(RuntimeError):
            with db.transaction(conn):
                conn.execute("INSERT INTO daily_runs VALUES ('2026-03-02')")
                raise RuntimeError
    assert [r[0] for r in conn.execute("SELECT day FROM daily_runs")] == ["2026-03-01"]


def test_init_then_trial_balance(tmp_path, config_dir, capsys):
    path = str(tmp_path / "t.db")
    base = ["--config", str(config_dir)]
    assert main([*base, "trial-balance", "--db", path]) == 1
    assert "init" in capsys.readouterr().err
    assert main([*base, "init", "--db", path]) == 0
    assert main([*base, "trial-balance", "--db", path, "--entity", "tx-dallas-fe"]) == 0
    assert "(142,574.43)" in capsys.readouterr().out
