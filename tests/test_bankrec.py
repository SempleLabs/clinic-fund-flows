from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import db, ledger, transfers
from clinic_fund_flows.bankrec import open_exceptions, reconcile
from clinic_fund_flows.config import User
from clinic_fund_flows.db import add_bank_line
from clinic_fund_flows.errors import RoleError, SegregationOfDutiesError
from clinic_fund_flows.ledger import cr, dr

DAY = date(2026, 3, 10)
PC, BANK = "tx-dallas-pc", "ba-tx-dallas-pc"
EVERYTHING = User(id="solo", name="Solo", title="Does it all", roles={"prepare", "approve", "reconcile"})


def book(conn, amount, ref, day=DAY):
    """Cash out of the ledger, coded to supplies."""
    ledger.post(conn, PC, day, [dr("6210", D(amount)), cr("1000", D(amount))], "Supplies", "activity", ref)


def bank(conn, cents, ref, day=DAY):
    add_bank_line(conn, BANK, day, cents, "Bank line", ref)


def found(result):
    return [(x.kind, x.ref, x.bank, x.ledger) for x in result.exceptions]


def test_clean_day_ties(conn, reconciler):
    book(conn, "100.00", "a")
    bank(conn, -10000, "a")
    result = reconcile(conn, BANK, DAY, reconciler)
    assert (result.status, result.bank_balance, result.book_balance) == ("TIED", D("-100.00"), D("-100.00"))


def test_split_bank_lines_match_on_the_ref_total(conn, reconciler):
    book(conn, "100.00", "a")
    bank(conn, -6000, "a")
    bank(conn, -4000, "a")
    assert reconcile(conn, BANK, DAY, reconciler).status == "TIED"


def test_three_kinds_of_exception(conn, reconciler):
    bank(conn, -3500, "fee")
    book(conn, "80.00", "unpresented")
    book(conn, "1250.00", "typo")
    bank(conn, -120500, "typo")
    result = reconcile(conn, BANK, DAY, reconciler)
    assert result.status == "EXCEPTIONS"
    assert found(result) == [
        ("amount_mismatch", "typo", D("-1205.00"), D("-1250.00")),
        ("bank_only", "fee", D("-35.00"), D("0.00")),
        ("ledger_only", "unpresented", D("0.00"), D("-80.00")),
    ]


def test_offsetting_exceptions_do_not_hide_each_other(conn, reconciler):
    """Balances agree, but two unrelated items are open. That is not tied."""
    book(conn, "50.00", "a")
    bank(conn, -2000, "b")
    bank(conn, -3000, "c")
    result = reconcile(conn, BANK, DAY, reconciler)
    assert result.bank_balance == result.book_balance
    assert result.status == "EXCEPTIONS" and len(result.exceptions) == 3


def test_matches_on_amount_and_date_when_refs_differ(conn, reconciler):
    book(conn, "75.00", "check-101")
    bank(conn, -7500, None, date(2026, 3, 13))
    assert reconcile(conn, BANK, date(2026, 3, 13), reconciler).status == "TIED"


@pytest.mark.parametrize("second_day, second_ref", [(date(2026, 3, 14), None), (DAY, "other")])
def test_no_amount_match_when_too_far_apart_or_ambiguous(conn, reconciler, second_day, second_ref):
    book(conn, "75.00", "check-101")
    if second_ref:
        bank(conn, -7500, None)
    bank(conn, -7500, second_ref, second_day)
    result = reconcile(conn, BANK, date(2026, 3, 14), reconciler)
    assert {x.kind for x in result.exceptions} == {"bank_only", "ledger_only"}


def test_adjustment_with_the_same_ref_clears_the_exception(conn, cfg, reconciler):
    akim, mreyes = cfg.user("akim"), cfg.user("mreyes")
    bank(conn, -3500, "fee")
    book(conn, "1250.00", "typo")
    bank(conn, -120500, "typo")
    reconcile(conn, BANK, DAY, reconciler)
    assert len(open_exceptions(conn, DAY)) == 2

    later = date(2026, 3, 31)
    ledger.post_adjustment(conn, PC, later, [dr("6330", D("35.00")), cr("1000", D("35.00"))], "Bank fee", "fee", akim, mreyes)
    ledger.post_adjustment(conn, PC, later, [dr("1000", D("45.00")), cr("6210", D("45.00"))], "Fix typo", "typo", akim, mreyes)
    assert reconcile(conn, BANK, later, reconciler).status == "TIED"
    assert open_exceptions(conn, later) == []


def test_carried_exception_is_recorded_once(conn, reconciler):
    bank(conn, -3500, "fee")
    for day in (10, 11, 12):
        assert reconcile(conn, BANK, date(2026, 3, day), reconciler).status == "EXCEPTIONS"
    assert db.one(conn, "SELECT COUNT(*) FROM rec_exceptions") == 1


def test_reconcile_role_is_required(conn, cfg):
    for user_id in ("dlee", "mreyes", "akim"):
        with pytest.raises(RoleError):
            reconcile(conn, BANK, DAY, cfg.user(user_id))


@pytest.mark.parametrize("did", ["prepared", "approved"])
def test_whoever_moved_cash_cannot_reconcile_it(conn, cfg, did):
    """Config would reject this user. The code refuses them again at run time."""
    other = cfg.user("akim")
    by, ok = (EVERYTHING, other) if did == "prepared" else (other, EVERYTHING)
    t = transfers.request(conn, BANK, "ba-tx-dallas-fe", D(10), DAY, "settlement", "Test", by)
    transfers.approve(conn, t, ok)
    transfers.execute(conn, t)
    for account in (BANK, "ba-tx-dallas-fe"):
        with pytest.raises(SegregationOfDutiesError):
            reconcile(conn, account, DAY, EVERYTHING)
    assert db.one(conn, "SELECT COUNT(*) FROM reconciliations") == 0
    reconcile(conn, "ba-tx-austin-pc", DAY, EVERYTHING)  # an account they never touched is fine


def test_whoever_adjusted_the_books_cannot_reconcile_them(conn, cfg):
    ledger.post_adjustment(conn, PC, DAY, [dr("6330", D(1)), cr("1000", D(1))], "x", "x", cfg.user("akim"), EVERYTHING)
    with pytest.raises(SegregationOfDutiesError):
        reconcile(conn, BANK, DAY, EVERYTHING)


def test_planted_exceptions_are_found_in_the_month(march):
    assert db.one(march, "SELECT COUNT(*) FROM reconciliations") == 7 * 31
    got = [(x["bank_account_id"], x["kind"], x["bank_cents"], x["ledger_cents"]) for x in open_exceptions(march, date(2026, 3, 31))]
    assert got == [
        ("ba-fl-miami-pc", "amount_mismatch", -120500, -125000),
        ("ba-tx-austin-fe", "bank_only", -3500, 0),
    ]


def test_clean_month_is_tied_every_day(clean_march):
    assert db.one(clean_march, "SELECT COUNT(*) FROM reconciliations WHERE status = 'TIED'") == 7 * 31
