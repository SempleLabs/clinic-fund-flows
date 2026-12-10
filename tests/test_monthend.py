from datetime import date

import pytest

from clinic_fund_flows import db, ledger
from clinic_fund_flows.errors import InvalidTransitionError
from clinic_fund_flows.intercompany import assert_mirrors, balances, settle
from clinic_fund_flows.monthend import collections, fee_owed, required_reserve, run_month_end

MONTH, START, END = "2026-03", date(2026, 3, 1), date(2026, 3, 31)


def test_fee_expense_equals_the_agreement(ready, clean_cfg):
    for c in clean_cfg.clinics:
        net = collections(ready, c, MONTH).net
        by_account = {}
        for fee in c.fees:
            key = clean_cfg.party(c, fee.payer).id, fee.expense_account
            by_account[key] = by_account.get(key, 0) + fee_owed(c, fee, MONTH, net)
        for (entity, account), owed in by_account.items():
            assert ledger.movement(ready, entity, account, START, END) == owed


def test_reserve_reaches_the_required_level(ready, clean_cfg):
    for c in clean_cfg.clinics:
        assert ledger.balance(ready, c.franchise.id, "1400", END) == required_reserve(c, collections(ready, c, MONTH).net)
    # Miami held more than it needed, so some is released back.
    assert db.one(ready, "SELECT amount_cents FROM accruals WHERE kind = 'reserve' AND clinic_id = 'fl-miami'") < 0


def test_mirrors_still_net_to_zero(ready):
    assert assert_mirrors(ready, END) == []


def test_second_run_posts_nothing(ready, clean_cfg):
    before = db.one(ready, "SELECT COUNT(*) FROM journal_entries")
    assert run_month_end(ready, clean_cfg, MONTH) is False
    assert db.one(ready, "SELECT COUNT(*) FROM journal_entries") == before


def test_needs_every_day_run_first(opened, cfg):
    with pytest.raises(InvalidTransitionError, match="31 days"):
        run_month_end(opened, cfg, MONTH)


def test_monthly_settlement_clears_every_balance(ready, clean_cfg, preparer, approver):
    day = date(2026, 4, 5)
    assert len(settle(ready, clean_cfg, day, preparer, approver)) == 6
    pairs = [p for p in balances(ready, day) if p.account_a == "1300"]
    assert len(pairs) == 6
    assert all(p.balance_a == 0 and p.balance_b == 0 for p in pairs)
