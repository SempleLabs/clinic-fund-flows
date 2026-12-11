from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import daily, ledger
from clinic_fund_flows.close import close_period
from clinic_fund_flows.config import ConfigError, Membership, Package, load_config
from clinic_fund_flows.deferrals import unearned
from clinic_fund_flows.generator import generate
from clinic_fund_flows.monthend import collections, run_month_end

MARCH, APRIL = date(2026, 3, 31), date(2026, 4, 30)
PACKAGE = Package(kind="package", id="p", clinic="x", sold=date(2026, 3, 3), price="2400.00", visits=10,
                  visits_used={"2026-03": 3, "2026-04": 7})


def test_package_is_earned_by_visit():
    assert unearned(PACKAGE, date(2026, 3, 2)) == 0
    assert unearned(PACKAGE, MARCH) == D("1680.00")  # 7 of 10 visits left
    assert unearned(PACKAGE, APRIL) == 0


@pytest.mark.parametrize(
    "as_of, left",
    [
        (date(2026, 1, 30), D(0)),  # not sold yet
        (date(2026, 1, 31), D("270.00")),  # one of 28 days earned: the term ends 28 February
        (date(2026, 2, 13), D("140.00")),
        (date(2026, 2, 27), D(0)),
        (date(2026, 6, 1), D(0)),
    ],
)
def test_membership_is_earned_by_day(as_of, left):
    item = Membership(kind="membership", id="m", clinic="x", sold=date(2026, 1, 31), price="280.00", months=1)
    assert unearned(item, as_of) == left


def test_month_end_defers_without_touching_collections(ready, clean_cfg):
    # 1,680.00 of visits plus 343 of 365 days of a 3,600.00 membership
    assert -ledger.balance(ready, "tx-dallas-pc", "2300", MARCH) == D("1680.00") + D("3383.01")
    assert ledger.balance(ready, "tx-dallas-pc", "4010", MARCH) == D("5063.01")
    total = collections(ready, clean_cfg.clinic("tx-dallas"), "2026-03")
    assert total.gross == -ledger.balance(ready, "tx-dallas-pc", "4000", MARCH)


def test_next_month_releases_what_was_earned(ready, clean_cfg, preparer, approver, reconciler):
    close_period(ready, clean_cfg, "2026-03", approver)
    generate(ready, clean_cfg, "2026-04", 7)
    daily.run_month(ready, clean_cfg, "2026-04", preparer, approver, reconciler)
    run_month_end(ready, clean_cfg, "2026-04")
    # April earns 30 of 365 days, and no visits: revenue goes up and the liability comes down.
    released = ledger.movement(ready, "tx-dallas-pc", "2300", date(2026, 4, 1), APRIL)
    assert released == D("295.89")
    assert ledger.movement(ready, "tx-dallas-pc", "4010", date(2026, 4, 1), APRIL) == -released


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("clinic: tx-dallas", "clinic: tx-waco", "no clinic file defines"),
        ("visits_used: {2026-03: 3}", "visits_used: {2026-03: 11}", "between 0 and 10"),
        ("visits_used: {2026-03: 3}", "visits_used: {2026-02: 1}", "before the package was sold"),
        ("id: mem-dallas-01", "id: pkg-dallas-01", "pkg-dallas-01"),
        ('price: "2400.00"', "price: 2400.5", "quote this value"),
    ],
)
def test_bad_prepaid_config_is_rejected(config_dir, old, new, message):
    path = config_dir / "prepaid.yaml"
    path.write_text(path.read_text().replace(old, new, 1))
    with pytest.raises(ConfigError, match=message):
        load_config(config_dir)
