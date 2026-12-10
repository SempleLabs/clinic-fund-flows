from datetime import date
from decimal import Decimal as D

from clinic_fund_flows import intercompany, ledger, transfers
from clinic_fund_flows.cli import main
from clinic_fund_flows.ledger import cr, dr

DAY = date(2026, 3, 10)
PC, FE, FR = "tx-dallas-pc", "tx-dallas-fe", "franchisor"


def owe(conn, payer, payee, amount, due=DAY, payer_account="6000", payee_account="4100"):
    intercompany.accrue(conn, "tx-dallas", "test", "estimate", DAY, due, payer, payee, D(amount), payer_account, payee_account)


def test_one_sided_entry_is_reported(march):
    end = date(2026, 3, 31)
    assert intercompany.assert_mirrors(march, end) == []
    ledger.post(march, PC, end, [dr("6210", D("12.34")), cr("1300", D("12.34"), FE)], "One-sided", "activity", "oops")
    (broken,) = intercompany.assert_mirrors(march, end)
    assert (broken.entity_a, broken.entity_b, broken.difference) == (FE, PC, D("-12.34"))


def test_opening_pairs_are_listed(opened):
    pairs = {(p.entity_a, p.account_a, p.entity_b, p.account_b) for p in intercompany.balances(opened, DAY)}
    assert (FE, "1400", FR, "2400") in pairs and (FE, "2500", FR, "1500") in pairs
    assert len(pairs) == 5  # three reserves, two loans


def test_settle_nets_per_pair_and_follows_the_sign(conn, cfg, preparer, approver):
    owe(conn, PC, FE, "100.00")
    owe(conn, PC, FE, "-130.00")
    owe(conn, PC, FE, "999.00", due=date(2026, 3, 11))  # not due yet
    (t,) = intercompany.settle(conn, cfg, DAY, preparer, approver)
    row = transfers.get(conn, t)
    assert (row["from_entity"], row["to_entity"], row["amount_cents"]) == (FE, PC, 3000)
    assert [a["amount_cents"] for a in intercompany.aging(conn, DAY)] == [99900]
    assert intercompany.settle(conn, cfg, DAY, preparer, approver) == []


def test_zero_net_settles_without_a_transfer(conn, cfg, preparer, approver):
    owe(conn, PC, FE, "100.00")
    owe(conn, PC, FE, "-100.00")
    assert intercompany.settle(conn, cfg, DAY, preparer, approver) == []
    assert intercompany.aging(conn, DAY) == []


def test_rejected_settlement_is_picked_up_again(march, cfg, preparer, approver):
    (t,) = transfers.pending(march, date(2026, 3, 1), date(2026, 3, 31))
    assert intercompany.settle(march, cfg, date(2026, 3, 31), preparer, approver) == []
    transfers.reject(march, t["id"], approver, "wrong date")
    (again,) = intercompany.settle(march, cfg, date(2026, 3, 31), preparer, approver)
    assert transfers.get(march, again)["amount_cents"] == t["amount_cents"]


def test_commands(tmp_path, config_dir, capsys):
    base, dbarg = ["--config", str(config_dir)], ["--db", str(tmp_path / "t.db")]
    assert main([*base, "run-month", *dbarg]) == 0
    out = capsys.readouterr().out
    assert "65 transfers EXECUTED" in out and "1 transfers PENDING_APPROVAL" in out
    assert main([*base, "intercompany", *dbarg]) == 0
    assert "PAST DUE" in capsys.readouterr().out
    rec = [*base, "reconcile", *dbarg, "--account", "ba-tx-dallas-pc", "--date", "2026-03-10", "--user"]
    assert main([*rec, "spatel"]) == 0
    assert "TIED" in capsys.readouterr().out
    assert main([*rec, "mreyes"]) == 1
    assert "RoleError" in capsys.readouterr().err
