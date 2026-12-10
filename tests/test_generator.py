from datetime import date

import pytest

from clinic_fund_flows import db
from clinic_fund_flows.errors import InvalidTransitionError
from clinic_fund_flows.generator import generate

MONTH = "2026-03"


def dump(cfg, seed):
    conn = db.connect()
    db.create_schema(conn, cfg)
    generate(conn, cfg, MONTH, seed)
    return [[tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY id")] for t in ("activity", "bank_lines")]


@pytest.fixture
def generated(conn, cfg):
    generate(conn, cfg, MONTH, 42)
    return conn


def test_same_seed_same_rows(cfg):
    assert dump(cfg, 42) == dump(cfg, 42)
    assert dump(cfg, 42) != dump(cfg, 43)


def test_no_revenue_on_sundays(generated):
    days = [r[0] for r in generated.execute("SELECT DISTINCT date FROM activity WHERE kind LIKE 'settlement%'")]
    assert len(days) == 26
    assert all(date.fromisoformat(d).weekday() != 6 for d in days)


def test_bank_agrees_with_activity_except_where_planted(generated):
    odd = generated.execute(
        "SELECT a.ref, a.amount_cents, b.amount_cents FROM activity a LEFT JOIN bank_lines b ON b.ref = a.ref"
        " WHERE b.id IS NULL OR b.amount_cents != CASE WHEN a.kind LIKE 'settlement%' THEN a.amount_cents ELSE -a.amount_cents END"
    ).fetchall()
    assert [tuple(r) for r in odd] == [("fl-miami-pc-20260318-medical-supplies", 125000, -120500)]
    extra = generated.execute("SELECT * FROM bank_lines WHERE ref NOT IN (SELECT ref FROM activity)").fetchall()
    assert [(r["bank_account_id"], r["date"], r["amount_cents"]) for r in extra] == [("ba-tx-austin-fe", "2026-03-12", -3500)]


def test_refs_are_unique(generated):
    for table in ("activity", "bank_lines"):
        assert db.one(generated, f"SELECT COUNT(*) - COUNT(DISTINCT ref) FROM {table}") == 0


def test_a_month_is_generated_once(generated, cfg):
    with pytest.raises(InvalidTransitionError):
        generate(generated, cfg, MONTH, 42)


def test_planted_exceptions_stay_in_their_month(conn, cfg):
    generate(conn, cfg, "2026-04", 42)
    assert db.one(conn, "SELECT COUNT(*) FROM bank_lines WHERE ref NOT IN (SELECT ref FROM activity)") == 0
