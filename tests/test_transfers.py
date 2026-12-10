from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import db, ledger, transfers
from clinic_fund_flows.errors import InvalidTransitionError, NotApprovedError, RoleError, SelfApprovalError

DAY = date(2026, 3, 10)
PC, FE = "ba-tx-dallas-pc", "ba-tx-dallas-fe"


def ask(conn, user, amount="100.00"):
    return transfers.request(conn, PC, FE, D(amount), DAY, "settlement", "Test", user)


def status(conn, transfer_id):
    return transfers.get(conn, transfer_id)["status"]


def nothing_moved(conn):
    return db.one(conn, "SELECT (SELECT COUNT(*) FROM journal_entries) + (SELECT COUNT(*) FROM bank_lines)") == 0


@pytest.mark.parametrize("user_id", ["dlee", "akim"])
def test_nobody_approves_their_own_request(conn, cfg, user_id):
    user = cfg.user(user_id)  # akim holds both roles and is still refused
    t = ask(conn, user)
    with pytest.raises(SelfApprovalError):
        transfers.approve(conn, t, user)
    assert status(conn, t) == "PENDING_APPROVAL"


def test_roles_are_required(conn, cfg):
    with pytest.raises(RoleError):
        ask(conn, cfg.user("mreyes"))
    t = ask(conn, cfg.user("dlee"))
    with pytest.raises(RoleError):
        transfers.approve(conn, t, cfg.user("spatel"))
    with pytest.raises(RoleError):
        transfers.reject(conn, t, cfg.user("spatel"), "no")


@pytest.mark.parametrize("amount", ["0.00", "-5.00"])
def test_amount_must_be_positive(conn, preparer, amount):
    with pytest.raises(ValueError):
        ask(conn, preparer, amount)


def test_unapproved_transfer_cannot_execute(conn, preparer, approver):
    t = ask(conn, preparer)
    with pytest.raises(NotApprovedError):
        transfers.execute(conn, t)
    transfers.reject(conn, t, approver, "duplicate")
    with pytest.raises(NotApprovedError):
        transfers.execute(conn, t)
    with pytest.raises(InvalidTransitionError):
        transfers.approve(conn, t, approver)
    assert nothing_moved(conn)


def test_executes_once_and_mirrors(conn, preparer, approver):
    t = ask(conn, preparer)
    transfers.approve(conn, t, approver)
    transfers.execute(conn, t)
    with pytest.raises(InvalidTransitionError):
        transfers.execute(conn, t)
    pc, fe = "tx-dallas-pc", "tx-dallas-fe"
    for e in (pc, fe):
        assert sum(r[2] for r in ledger.trial_balance(conn, e, DAY)) == 0
    assert ledger.balance(conn, pc, "1300", DAY, fe) == D("100.00")
    assert ledger.balance(conn, fe, "1300", DAY, pc) == D("-100.00")
    lines = conn.execute("SELECT bank_account_id, amount_cents, ref FROM bank_lines ORDER BY id").fetchall()
    assert [tuple(r) for r in lines] == [(PC, -10000, f"TRF-{t}"), (FE, 10000, f"TRF-{t}")]


def test_late_approval_moves_the_value_date(conn, preparer, approver):
    t = ask(conn, preparer)
    transfers.approve(conn, t, approver, on=date(2026, 3, 31))
    transfers.execute(conn, t)
    assert transfers.get(conn, t)["value_date"] == "2026-03-31"
    assert ledger.balance(conn, "tx-dallas-pc", "1000", date(2026, 3, 30)) == 0


def test_a_failed_execution_leaves_nothing_behind(conn, preparer, approver):
    t = ask(conn, preparer)
    transfers.approve(conn, t, approver)
    conn.execute("INSERT INTO periods VALUES ('2026-03', 'CLOSED', NULL, NULL)")
    with pytest.raises(ledger.ClosedPeriodError):
        transfers.execute(conn, t)
    assert nothing_moved(conn) and status(conn, t) == "APPROVED"
