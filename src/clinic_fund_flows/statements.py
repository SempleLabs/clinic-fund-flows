"""Monthly franchisee statement.

build_statement gathers the numbers, _sections lays them out once, and the Markdown and
PDF renderers both draw those same sections, so the two files cannot disagree.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from fpdf import FPDF

from . import fees
from .config import AppConfig, Fee
from .db import one
from .errors import InvalidTransitionError
from .ledger import RESERVE_DEPOSIT, balance
from .loans import Payment, balance_as_of, schedule
from .money import ZERO, Money, fmt, fmt_rate, from_cents
from .monthend import accrued, collections, has_run
from .periods import month_end, month_name, month_start

DISCLAIMER = (
    "Synthetic data. Fee, reserve and loan terms are illustrative assumptions. "
    "Not legal, tax or accounting advice. Not affiliated with or endorsed by any real company."
)


@dataclass(frozen=True)
class FeeLine:
    label: str
    payer: str
    payee: str
    is_flat: bool
    estimated: Money
    actual: Money
    paid: Money

    @property
    def true_up(self) -> Money:
        return ZERO if self.is_flat else self.actual - self.estimated

    @property
    def due(self) -> Money:
        return self.actual - self.paid


@dataclass(frozen=True)
class LoanLine:
    title: str
    opening: Money
    payment: Payment | None  # this month's payment, if one was due
    closing: Money
    upcoming: list[Payment]


@dataclass(frozen=True)
class Statement:
    clinic_id: str
    clinic_name: str
    state: str
    month: str
    pc_name: str
    franchise_name: str
    gross: Money
    refunds: Money
    net: Money
    fees: list[FeeLine]
    reserve_rate: Decimal
    reserve_held: Money
    reserve_required: Money
    loans: list[LoanLine]
    settlement_date: date

    def fees_between(self, *parties: str) -> list[FeeLine]:
        return [f for f in self.fees if {f.payer, f.payee} == set(parties)]

    def net_due(self, payer: str, payee: str) -> Money:
        """What payer still owes payee in fees. Negative means the payee owes the payer."""
        lines = self.fees_between(payer, payee)
        return sum((f.due if f.payer == payer else -f.due for f in lines), ZERO)

    @property
    def reserve_adjustment(self) -> Money:
        return self.reserve_required - self.reserve_held

    @property
    def franchisor_fees_due(self) -> Money:
        return self.net_due("franchise", "franchisor")

    @property
    def net_settlement(self) -> Money:
        return self.franchisor_fees_due + self.reserve_adjustment


def _fee_label(fee: Fee, state: str) -> str:
    label = fee.name.replace("_", " ")
    label = f"{state} {label}" if fee.name.startswith("state_") else label.capitalize()
    label = label.replace("Mso", "MSO")
    return f"{label}, {fmt_rate(fee.rate)}" if fee.rate is not None else label


def build_statement(conn, cfg: AppConfig, clinic_id: str, month: str) -> Statement:
    if not has_run(conn, month):
        raise InvalidTransitionError(f"run month-end for {month} before preparing statements")
    clinic, end = cfg.clinic(clinic_id), month_end(month)
    total = collections(conn, clinic, month)

    fee_lines = []
    for fee in clinic.fees:
        estimated, flat, true_up = (accrued(conn, clinic, fee.name, month, k) for k in ("estimate", "flat", "true_up"))
        paid = from_cents(one(
            conn, "SELECT SUM(a.amount_cents) FROM accruals a JOIN transfers t ON t.id = a.transfer_id"
            " WHERE a.clinic_id = ? AND a.fee_name = ? AND a.accrual_date LIKE ? AND t.status = 'EXECUTED' AND t.value_date <= ?",
            (clinic_id, fee.name, f"{month}-%", end.isoformat()),
        ))
        fee_lines.append(FeeLine(_fee_label(fee, clinic.state), fee.payer, fee.payee, fee.basis == "flat_monthly",
                                 estimated, estimated + flat + true_up, paid))

    loan_lines = []
    for loan in clinic.loans:
        rows = schedule(loan)
        loan_lines.append(LoanLine(
            title=f"{loan.kind.replace('_', ' ').capitalize()} ({fmt(loan.principal)} at {fmt_rate(loan.annual_rate)}, {loan.term_months} months)",
            opening=balance_as_of(loan, month_start(month) - timedelta(days=1)),
            payment=next((p for p in rows if month_start(month) <= p.due <= end), None),
            closing=balance_as_of(loan, end),
            upcoming=[p for p in rows if p.due > end][:3],
        ))

    required = balance(conn, clinic.franchise.id, RESERVE_DEPOSIT, end)
    return Statement(
        clinic_id=clinic_id, clinic_name=clinic.name, state=clinic.state, month=month,
        pc_name=clinic.pc.legal_name, franchise_name=clinic.franchise.legal_name,
        gross=total.gross, refunds=total.refunds, net=total.net, fees=fee_lines,
        reserve_rate=clinic.reserve.pct_of_net_collections,
        reserve_held=required - accrued(conn, clinic, "reserve", month, "reserve"), reserve_required=required,
        loans=loan_lines, settlement_date=fees.monthly_due_date(end, cfg.calendar),
    )


@dataclass(frozen=True)
class _Section:
    title: str
    rows: list[list[str]]  # the first column is text, the rest are amounts
    header: list[str] = field(default_factory=list)
    note: str = ""
    total: bool = False  # draw the last row as a total


def _owed(amount: Money, payer: str, payee: str, when: date) -> str:
    if amount == 0:
        return "Nothing is owed either way."
    if amount < 0:
        payer, payee = payee, payer
    return f"{payer.capitalize()} owes {payee} {fmt(abs(amount))}, settling {when}."


def _fee_table(title: str, lines: list[FeeLine], note: str = "") -> _Section:
    def cells(label, estimated, actual, true_up, paid, due):
        return [label, *(fmt(x) if x is not None else "" for x in (estimated, actual, true_up, paid, due))]

    rows = [cells(f.label, None if f.is_flat else f.estimated, f.actual, None if f.is_flat else f.true_up, f.paid, f.due)
            for f in lines]
    if len(lines) > 1:
        totals = [sum((getattr(f, n) for f in lines), ZERO) for n in ("estimated", "actual", "true_up", "paid", "due")]
        if any(f.is_flat for f in lines):
            totals[0] = None  # flat fees have no estimate, so a total here would not foot to actual
        rows.append(cells("Total", *totals))
    return _Section(title, rows, ["Fee", "Estimated", "Actual", "True-up", "Paid", "Due"], note, len(lines) > 1)


def _sections(s: Statement) -> list[_Section]:
    sections = [_Section("Collections", [
        ["Gross settlements", fmt(s.gross)], ["Refunds", fmt(-s.refunds)], ["Net collections", fmt(s.net)]], total=True)]

    mso = s.fees_between("pc", "franchise")
    if mso:
        note = _owed(s.net_due("pc", "franchise"), "practice entity", "franchise entity", s.settlement_date)
        sections.append(_fee_table("Management (MSO) fee: practice entity and franchise entity", mso, note))
    sections.append(_fee_table("Franchisor fees", s.fees_between("franchise", "franchisor")))
    direct = s.fees_between("pc", "franchisor")
    if direct:
        sections.append(_fee_table("Fees between practice entity and franchisor", direct))

    change = "Top-up due" if s.reserve_adjustment >= 0 else "Release to franchise entity"
    sections.append(_Section(f"Reserve held by franchisor ({fmt_rate(s.reserve_rate)} of net collections)", [
        ["Required", fmt(s.reserve_required)], ["Held", fmt(s.reserve_held)], [change, fmt(s.reserve_adjustment)]], total=True))

    for loan in s.loans:
        rows = [["Opening balance", "", "", "", fmt(loan.opening)]]
        paid = [(loan.payment, "paid")] if loan.payment else []
        for p, label in paid + [(p, "next") for p in loan.upcoming]:
            rows.append([f"{p.due} ({label})", fmt(p.payment), fmt(p.interest), fmt(p.principal), fmt(p.balance)])
        sections.append(_Section(loan.title, rows, ["Payment date", "Payment", "Interest", "Principal", "Balance"],
                                 f"Closing balance {fmt(loan.closing)}."))

    owes = "due to franchisor" if s.net_settlement >= 0 else "due from franchisor"
    sections.append(_Section(f"Net settlement {owes} on {s.settlement_date}", [
        ["Franchisor fees due", fmt(s.franchisor_fees_due)], ["Reserve adjustment", fmt(s.reserve_adjustment)],
        ["Net settlement", fmt(s.net_settlement)]], total=True))
    return sections


def _heading(s: Statement) -> tuple[str, list[str]]:
    return f"Franchisee Statement: {s.clinic_name}, {month_name(s.month)}", [
        f"Practice entity: {s.pc_name}", f"Franchise entity: {s.franchise_name}",
        f"State: {s.state}. Period: {month_start(s.month)} to {month_end(s.month)}. Synthetic data."]


def render_markdown(s: Statement) -> str:
    title, details = _heading(s)
    out = [f"# {title}", "", *(f"{d}  " for d in details), ""]
    for sec in _sections(s):
        width = len(sec.rows[0]) if sec.rows else len(sec.header)
        out += [f"## {sec.title}", "", "| " + " | ".join(sec.header or [" "] * width) + " |",
                "|---|" + "---:|" * (width - 1)]
        for i, row in enumerate(sec.rows):
            bold = sec.total and i == len(sec.rows) - 1
            out.append("| " + " | ".join(f"**{c}**" if bold and c else c for c in row) + " |")
        out += ["", *([sec.note, ""] if sec.note else [])]
    return "\n".join([*out, "---", "", DISCLAIMER, ""])


def render_pdf(s: Statement, path: str | Path) -> None:
    title, details = _heading(s)
    pdf = FPDF(format="Letter")
    pdf.set_creation_date(datetime(*month_end(s.month).timetuple()[:3], tzinfo=timezone.utc))  # same input, same file
    pdf.set_title(title)
    pdf.set_margins(16, 13)
    pdf.set_auto_page_break(True, margin=10)
    pdf.add_page()

    def text(content, size, style="", height=4.6, grey=0):
        pdf.set_font("Helvetica", style, size)
        pdf.set_text_color(grey)
        pdf.multi_cell(0, height, content, new_x="LMARGIN", new_y="NEXT")

    def table_row(cells, style="", rule=False):
        pdf.set_font("Helvetica", style, 8.5)
        pdf.set_text_color(0)
        amount = 24 if len(cells) > 2 else 34
        label = pdf.epw - amount * (len(cells) - 1) if len(cells) > 2 else 66
        pdf.set_draw_color(150)
        for i, cell in enumerate(cells):
            pdf.cell(label if i == 0 else amount, 4.5, cell, border="T" if rule else 0, align="L" if i == 0 else "R")
        pdf.ln()

    text(title, 14, "B", 7)
    for line in details:
        text(line, 8.5, grey=80)
    for sec in _sections(s):
        pdf.ln(2.6)
        text(sec.title, 10, "B", 5.4)
        if sec.header:
            table_row(sec.header, "B")
        for i, cells in enumerate(sec.rows):
            last = sec.total and i == len(sec.rows) - 1
            table_row(cells, "B" if last else "", rule=last or (i == 0 and bool(sec.header)))
        if sec.note:
            text(sec.note, 8.5)
    pdf.ln(3)
    text(DISCLAIMER, 7.5, "I", 3.8, 80)
    pdf.output(str(path))


def write_statements(conn, cfg: AppConfig, month: str, out_dir: str | Path) -> list[Path]:
    """One Markdown file and one PDF per clinic, under <out_dir>/<month>/."""
    folder = Path(out_dir) / month
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for clinic in cfg.clinics:
        statement = build_statement(conn, cfg, clinic.clinic_id, month)
        markdown, pdf = folder / f"{clinic.clinic_id}.md", folder / f"{clinic.clinic_id}.pdf"
        markdown.write_text(render_markdown(statement), encoding="utf-8")
        render_pdf(statement, pdf)
        written += [markdown, pdf]
    return written
