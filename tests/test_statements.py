from datetime import date

import pytest

from clinic_fund_flows import ledger, statements
from clinic_fund_flows.documents import render_markdown, render_pdf
from clinic_fund_flows.errors import InvalidTransitionError
from clinic_fund_flows.intercompany import settle
from clinic_fund_flows.money import fmt
from clinic_fund_flows.statements import build_statement, document, write_statements

MONTH, START, END = "2026-03", date(2026, 3, 1), date(2026, 3, 31)
CLINICS = ["tx-dallas", "tx-austin", "fl-miami"]


@pytest.mark.parametrize("clinic_id", CLINICS)
def test_every_figure_agrees_with_the_ledger(ready, clean_cfg, clinic_id):
    s, c = build_statement(ready, clean_cfg, clinic_id, MONTH), clean_cfg.clinic(clinic_id)
    pc, fe, fr = c.pc.id, c.franchise.id, "franchisor"

    def moved(entity, account):
        return ledger.movement(ready, entity, account, START, END)

    assert (s.gross, s.refunds) == (-moved(pc, "4000"), moved(pc, "4050"))
    assert sum(f.actual for f in s.fees_between("pc", "franchise")) == moved(pc, "6000") == -moved(fe, "4100")
    assert sum(f.actual for f in s.fees_between("franchise", "franchisor")) == sum(
        moved(fe, a) for a in ("6100", "6110", "6120", "6130"))
    assert s.net_due("pc", "franchise") == -ledger.balance(ready, pc, "1300", END, fe)
    assert s.reserve_required == ledger.balance(ready, fe, "1400", END)
    assert s.reserve_held == ledger.balance(ready, fe, "1400", date(2026, 3, 30))
    assert s.franchisor_fees_due + s.reserve_adjustment == s.net_settlement
    assert s.net_settlement == -ledger.balance(ready, fe, "1300", END, fr)
    assert sum(x.closing for x in s.loans) == -ledger.balance(ready, fe, "2500", END)
    assert sum(x.opening for x in s.loans) == -ledger.balance(ready, fe, "2500", START)
    assert sum(x.payment.interest for x in s.loans) == moved(fe, "6400")


def test_statement_does_not_change_after_settlement(ready, clean_cfg, preparer, approver):
    before = build_statement(ready, clean_cfg, "tx-dallas", MONTH)
    settle(ready, clean_cfg, date(2026, 4, 5), preparer, approver)
    assert build_statement(ready, clean_cfg, "tx-dallas", MONTH) == before


def test_needs_month_end(clean_march, clean_cfg):
    with pytest.raises(InvalidTransitionError):
        build_statement(clean_march, clean_cfg, "tx-dallas", MONTH)


def test_writes_both_files_for_every_clinic(ready, clean_cfg, tmp_path):
    written = write_statements(ready, clean_cfg, MONTH, tmp_path)
    assert sorted(p.name for p in written) == sorted(f"{c}.{ext}" for c in CLINICS for ext in ("md", "pdf"))
    for c in CLINICS:
        pdf = (tmp_path / MONTH / f"{c}.pdf").read_bytes()
        assert pdf.startswith(b"%PDF") and b"/Count 1\n" in pdf  # one page
        text = (tmp_path / MONTH / f"{c}.md").read_text()
        assert fmt(build_statement(ready, clean_cfg, c, MONTH).net_settlement) in text
        assert "Not affiliated with or endorsed by any real company" in text


def test_both_formats_draw_the_same_statement(ready, clean_cfg, tmp_path, monkeypatch):
    s, seen = build_statement(ready, clean_cfg, "tx-dallas", MONTH), []
    original = statements._sections
    monkeypatch.setattr(statements, "_sections", lambda x: seen.append(x) or original(x))
    render_markdown(document(s))
    render_pdf(document(s), tmp_path / "x.pdf")
    assert len(seen) == 2 and seen[0] is seen[1] is s


def test_pdf_is_reproducible(ready, clean_cfg, tmp_path):
    s = build_statement(ready, clean_cfg, "tx-dallas", MONTH)
    render_pdf(document(s), tmp_path / "a.pdf")
    render_pdf(document(s), tmp_path / "b.pdf")
    assert (tmp_path / "a.pdf").read_bytes() == (tmp_path / "b.pdf").read_bytes()
