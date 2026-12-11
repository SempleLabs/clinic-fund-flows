"""Monthly franchisee statement.

build_statement gathers the numbers, document lays them out once, and documents.py draws
that one layout as both Markdown and PDF.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from . import documents, fees
from .config import AppConfig, Fee
from .db import one
from .documents import Document, Section
from .errors import InvalidTransitionError
from .ledger import RESERVE_DEPOSIT, balance
from .loans import Payment, balance_as_of, schedule
from .money import ZERO, Money, fmt, fmt_rate, from_cents
from .monthend import accrued, collections, has_run
from .periods import month_end, month_name, month_start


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


def _owed(amount: Money, payer: str, payee: str, when: date) -> str:
    if amount == 0:
        return "Nothing is owed either way."
    if amount < 0:
        payer, payee = payee, payer
    return f"{payer.capitalize()} owes {payee} {fmt(abs(amount))}, settling {when}."


def _fee_table(title: str, lines: list[FeeLine], note: str = "") -> Section:
    def cells(label, estimated, actual, true_up, paid, due):
        return [label, *(fmt(x) if x is not None else "" for x in (estimated, actual, true_up, paid, due))]

    rows = [cells(f.label, None if f.is_flat else f.estimated, f.actual, None if f.is_flat else f.true_up, f.paid, f.due)
            for f in lines]
    if len(lines) > 1:
        totals = [sum((getattr(f, n) for f in lines), ZERO) for n in ("estimated", "actual", "true_up", "paid", "due")]
        if any(f.is_flat for f in lines):
            totals[0] = None  # flat fees have no estimate, so a total here would not foot to actual
        rows.append(cells("Total", *totals))
    return Section(title, rows, ["Fee", "Estimated", "Actual", "True-up", "Paid", "Due"], note, len(lines) > 1)


def _sections(s: Statement) -> list[Section]:
    sections = [Section("Collections", [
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
    sections.append(Section(f"Reserve held by franchisor ({fmt_rate(s.reserve_rate)} of net collections)", [
        ["Required", fmt(s.reserve_required)], ["Held", fmt(s.reserve_held)], [change, fmt(s.reserve_adjustment)]], total=True))

    for loan in s.loans:
        rows = [["Opening balance", "", "", "", fmt(loan.opening)]]
        paid = [(loan.payment, "paid")] if loan.payment else []
        for p, label in paid + [(p, "next") for p in loan.upcoming]:
            rows.append([f"{p.due} ({label})", fmt(p.payment), fmt(p.interest), fmt(p.principal), fmt(p.balance)])
        sections.append(Section(loan.title, rows, ["Payment date", "Payment", "Interest", "Principal", "Balance"],
                                f"Closing balance {fmt(loan.closing)}."))

    owes = "due to franchisor" if s.net_settlement >= 0 else "due from franchisor"
    sections.append(Section(f"Net settlement {owes} on {s.settlement_date}", [
        ["Franchisor fees due", fmt(s.franchisor_fees_due)], ["Reserve adjustment", fmt(s.reserve_adjustment)],
        ["Net settlement", fmt(s.net_settlement)]], total=True))
    return sections


def document(s: Statement) -> Document:
    details = [f"Practice entity: {s.pc_name}", f"Franchise entity: {s.franchise_name}",
               f"State: {s.state}. Period: {month_start(s.month)} to {month_end(s.month)}. Synthetic data."]
    return Document(f"Franchisee Statement: {s.clinic_name}, {month_name(s.month)}", details, _sections(s), month_end(s.month))


def write_statements(conn, cfg: AppConfig, month: str, out_dir: str | Path) -> list[Path]:
    """One Markdown file and one PDF per clinic, under <out_dir>/<month>/."""
    written = []
    for clinic in cfg.clinics:
        statement = build_statement(conn, cfg, clinic.clinic_id, month)
        written += documents.write(document(statement), Path(out_dir) / month, clinic.clinic_id)
    return written
