from datetime import date
from decimal import Decimal as D

import pytest

from clinic_fund_flows import daily, ledger
from clinic_fund_flows.close import close_period
from clinic_fund_flows.documents import render_markdown
from clinic_fund_flows.errors import InvalidTransitionError, OutOfBalanceError
from clinic_fund_flows.generator import generate
from clinic_fund_flows.intercompany import settle
from clinic_fund_flows.ledger import cr, dr
from clinic_fund_flows.monthend import run_month_end
from clinic_fund_flows.reporting import build_report, document, write_report

MONTH, END = "2026-03", date(2026, 3, 31)


def section(doc, title):
    (found,) = [s for s in doc.sections if s.title == title]
    return {row[0]: row[1:] for row in found.rows}


def amount(text):
    text = text.replace(",", "")
    return D(0) if text == "-" else -D(text[1:-1]) if text.startswith("(") else D(text)


def test_cash_ties_to_the_ledger_and_the_forecast_comes_true(ready, clean_cfg, preparer, approver):
    r = build_report(ready, clean_cfg, MONTH)
    for c in r.cash:
        assert c.closing == ledger.balance(ready, c.entity_id, "1000", END)
        assert c.opening == clean_cfg.entity(c.entity_id).bank_account.opening_balance
    assert sum(c.transfers for c in r.cash) == sum(c.to_settle for c in r.cash) == 0
    settle(ready, clean_cfg, r.settlement_date, preparer, approver)
    for c in r.cash:
        assert c.after_settlement == ledger.balance(ready, c.entity_id, "1000", r.settlement_date)


def test_intercompany_disappears_and_both_statements_foot(ready, clean_cfg):
    doc = document(clean_cfg, build_report(ready, clean_cfg, MONTH))
    income, sheet = section(doc, "Combined income statement"), section(doc, "Combined balance sheet")
    for name in ("Management Fee Revenue", "Royalty Expense", "Interest Expense"):
        assert income[name][-1] == "-"
    for name in ("Reserve Deposit Held by Franchisor", "Notes Payable, Franchisor", "Due from / (Due to) Affiliates"):
        assert sheet[name][-1] == "-"
    assert sheet["Total assets"] == sheet["Total liabilities and equity"]
    assert amount(sheet["Total assets"][-1]) == sum(c.closing for c in build_report(ready, clean_cfg, MONTH).cash)
    for table in (income, sheet):
        for row in table.values():
            *parts, combined = map(amount, row)
            assert sum(parts) == combined
    assert amount(income["Total revenue"][-1]) - amount(income["Total expenses"][-1]) == amount(income["Net income"][-1])


def test_every_clinic_gets_its_own_statements(ready, clean_cfg):
    doc = document(clean_cfg, build_report(ready, clean_cfg, MONTH))
    combined, kinds = section(doc, "Combined income statement")["Net income"], [D(0), D(0)]
    for place in ("Dallas", "Austin", "Miami"):
        sheet = section(doc, f"Example {place}: balance sheet")
        assert sheet["Total assets"] == sheet["Total liabilities and equity"]
        for i, text in enumerate(section(doc, f"Example {place}: income statement")["Net income"]):
            kinds[i] += amount(text)
    assert kinds == [amount(x) for x in combined[:2]]


def test_open_items_are_listed(march, cfg):
    run_month_end(march, cfg, MONTH)
    r = build_report(march, cfg, MONTH)
    assert r.status == "OPEN" and len(r.open_items) == 3
    assert "waiting for approval" in r.open_items[0]
    assert "tx-austin-fe to franchisor" in render_markdown(document(cfg, r))


def test_earlier_income_carries_into_the_next_month(ready, clean_cfg, preparer, approver, reconciler):
    march = build_report(ready, clean_cfg, MONTH)
    close_period(ready, clean_cfg, MONTH, approver)
    generate(ready, clean_cfg, "2026-04", 7)
    daily.run_month(ready, clean_cfg, "2026-04", preparer, approver, reconciler)
    run_month_end(ready, clean_cfg, "2026-04")
    april = build_report(ready, clean_cfg, "2026-04")
    assert [c.opening for c in april.cash] == [c.closing for c in march.cash]
    assert april.earlier == {e: march.net_income(e) for e in march.kinds}


def test_refuses_books_that_do_not_eliminate(ready, clean_cfg):
    ledger.post(ready, "tx-dallas-fe", END, [dr("6100", D(10)), cr("6310", D(10))], "x", "activity", "x")
    with pytest.raises(OutOfBalanceError, match="charges do not eliminate; .10.00. is left over"):
        build_report(ready, clean_cfg, MONTH)


def test_refuses_one_sided_balances(ready, clean_cfg):
    ledger.post(ready, "tx-dallas-pc", END, [dr("6210", D(5)), cr("1300", D(5), "tx-dallas-fe")], "x", "activity", "x")
    with pytest.raises(OutOfBalanceError, match="balances do not eliminate"):
        build_report(ready, clean_cfg, MONTH)


def test_refuses_a_balance_sheet_that_is_off(ready, clean_cfg):
    ready.execute("UPDATE journal_lines SET amount_cents = amount_cents + 100 WHERE id ="
                  " (SELECT l.id FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id"
                  "  WHERE l.account = '6200' LIMIT 1)")
    with pytest.raises(OutOfBalanceError, match="balance sheet is off by"):
        build_report(ready, clean_cfg, MONTH)


def test_needs_month_end(clean_march, clean_cfg):
    with pytest.raises(InvalidTransitionError):
        build_report(clean_march, clean_cfg, MONTH)


def test_writes_the_same_files_every_time(ready, clean_cfg, tmp_path):
    a, b = (write_report(ready, clean_cfg, MONTH, tmp_path / n) for n in ("a", "b"))
    assert [p.name for p in a] == ["leadership-report.md", "leadership-report.pdf"]
    assert [p.read_bytes() for p in a] == [p.read_bytes() for p in b]
