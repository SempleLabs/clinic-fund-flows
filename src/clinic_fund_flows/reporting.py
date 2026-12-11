"""Month-end leadership report: cash, income statement, balance sheet and what is still open.

The last columns combine the entities and remove what they owe and charge each other.
Combined is not the same as consolidated: whether a practice belongs in the franchise
entity's books is a judgment about the real agreements, which this model does not have.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from . import documents, transfers
from .bankrec import open_exceptions
from .config import AppConfig
from .documents import Document, Section
from .errors import InvalidTransitionError, OutOfBalanceError
from .fees import monthly_due_date
from .ledger import CASH, INTERCOMPANY, INTEREST_EXPENSE, INTEREST_INCOME, balance, period_status
from .money import ZERO, Money, fmt, from_cents
from .monthend import has_run
from .periods import month_end, month_name, month_start


@dataclass(frozen=True)
class CashLine:
    entity_id: str
    name: str
    opening: Money
    operating: Money  # patients, vendors and bank charges
    transfers: Money  # to and from the other entities
    to_settle: Money  # net intercompany still to be received, or (paid)

    @property
    def closing(self) -> Money:
        return self.opening + self.operating + self.transfers

    @property
    def after_settlement(self) -> Money:
        return self.closing + self.to_settle


@dataclass(frozen=True)
class Report:
    month: str
    status: str
    settlement_date: date
    cash: list[CashLine]
    kinds: dict[str, str]  # entity id to pc, franchise or franchisor
    income: dict[str, dict[str, Money]]  # account to entity id to amount, credit positive
    assets_etc: dict[str, dict[str, Money]]  # same, for balance sheet accounts, debit positive
    earlier: dict[str, Money]  # income of earlier months by entity
    eliminated: set[str]  # accounts that only exist between the entities
    open_items: list[str]

    def net_income(self, entity_id: str) -> Money:
        return sum((by.get(entity_id, ZERO) for by in self.income.values()), ZERO)


def _movements(conn, start: date | None, end: date) -> dict[str, dict[str, Money]]:
    """Debit-positive movement by account and entity."""
    out: dict[str, dict[str, Money]] = {}
    for r in conn.execute(
        "SELECT l.account, e.entity_id, SUM(l.amount_cents) AS cents FROM journal_lines l"
        " JOIN journal_entries e ON e.id = l.entry_id WHERE e.entry_date BETWEEN ? AND ?"
        " GROUP BY l.account, e.entity_id ORDER BY l.account",
        (start.isoformat() if start else "", end.isoformat()),
    ):
        out.setdefault(r["account"], {})[r["entity_id"]] = from_cents(r["cents"])
    return out


def _cash(conn, cfg: AppConfig, month: str) -> list[CashLine]:
    start, end = month_start(month), month_end(month)
    by_source: dict[tuple[str, str], Money] = {}
    for r in conn.execute(
        "SELECT e.entity_id, e.source, SUM(l.amount_cents) AS cents FROM journal_lines l"
        " JOIN journal_entries e ON e.id = l.entry_id WHERE l.account = ? AND e.entry_date BETWEEN ? AND ?"
        " GROUP BY e.entity_id, e.source", (CASH, start.isoformat(), end.isoformat()),
    ):
        by_source[r["entity_id"], r["source"]] = from_cents(r["cents"])
    lines = []
    for e in cfg.entities:
        got = {s: by_source.get((e.id, s), ZERO) for s in ("opening", "activity", "adjustment", "transfer")}
        lines.append(CashLine(
            e.id, _short_name(cfg, e.id), balance(conn, e.id, CASH, start - timedelta(days=1)) + got["opening"],
            got["activity"] + got["adjustment"], got["transfer"], balance(conn, e.id, INTERCOMPANY, end),
        ))
    return lines


def _short_name(cfg: AppConfig, entity_id: str) -> str:
    for c in cfg.clinics:
        place = c.name.replace(" (synthetic)", "").replace("Example ", "")
        if entity_id == c.pc.id:
            return f"{place} practice"
        if entity_id == c.franchise.id:
            return f"{place} clinic co."
    return "Franchisor"


def build_report(conn, cfg: AppConfig, month: str) -> Report:
    if not has_run(conn, month):
        raise InvalidTransitionError(f"run month-end for {month} before preparing the leadership report")
    start, end = month_start(month), month_end(month)
    is_income = {a.code for a in cfg.accounts.values() if a.type in ("revenue", "expense")}

    income = {code: {e: -x for e, x in by.items()} for code, by in _movements(conn, start, end).items() if code in is_income}
    balances = {code: by for code, by in _movements(conn, None, end).items() if code not in is_income}
    earlier: dict[str, Money] = {}
    for code, by in _movements(conn, None, start - timedelta(days=1)).items():
        for entity_id, amount in by.items() if code in is_income else ():
            earlier[entity_id] = earlier.get(entity_id, ZERO) - amount

    charged = {code for c in cfg.clinics for f in c.fees for code in (f.expense_account, f.revenue_account)}
    eliminated = charged | {INTEREST_INCOME, INTEREST_EXPENSE} | {a.code for a in cfg.accounts.values() if a.counterparty}

    items = [f"{t['from_entity']} to {t['to_entity']}: transfer of {fmt(from_cents(t['amount_cents']))} waiting for approval"
             for t in transfers.pending(conn, start, end)]
    items += [f"{x['bank_account_id']}: bank and books differ by {fmt(from_cents(x['bank_cents'] - x['ledger_cents']))}"
              f" since {x['item_date']}" for x in open_exceptions(conn, end)]

    report = Report(month, period_status(conn, month), monthly_due_date(end, cfg.calendar), _cash(conn, cfg, month),
                    {e.id: e.kind for e in cfg.entities}, income, balances, earlier, eliminated, items)
    _check(report)
    return report


def _check(r: Report) -> None:
    """Refuse to report numbers that do not balance or do not eliminate."""
    for name, accounts in (("charges", r.income), ("balances", r.assets_etc)):
        left = sum((x for code, by in accounts.items() if code in r.eliminated for x in by.values()), ZERO)
        if left:
            raise OutOfBalanceError(f"intercompany {name} do not eliminate; {fmt(left)} is left over")
    for e in r.kinds:
        off = sum((by.get(e, ZERO) for by in r.assets_etc.values()), ZERO) - r.earlier.get(e, ZERO) - r.net_income(e)
        if off:
            raise OutOfBalanceError(f"{e} balance sheet is off by {fmt(off)}")
    moved = sum((c.transfers for c in r.cash), ZERO)
    if moved:
        raise OutOfBalanceError(f"transfers between entities should net to zero, not {fmt(moved)}")


def _table(title: str, cfg: AppConfig, r: Report, groups: list[tuple[str, list[str]]], lines, combined: bool) -> Section:
    """Each line is (label, {account: amounts by entity}, is it a total). Rows with no amounts are left out."""
    header = ["", *(name for name, _ in groups), *(["Eliminations", "Combined"] if combined else [])]
    rows, bold = [], []
    for label, accounts, is_total in lines:
        amounts = [sum((by.get(e, ZERO) for by in accounts.values() for e in ids), ZERO) for _, ids in groups]
        if combined:
            removed = -sum((x for code, by in accounts.items() if code in r.eliminated for x in by.values()), ZERO)
            amounts += [removed, sum(amounts, ZERO) + removed]
        if is_total:
            bold.append(len(rows))
        elif not any(amounts):
            continue
        rows.append([label, *(fmt(a) if a else "-" for a in amounts)])
    return Section(title, rows, header, bold=tuple(bold))


def _income_lines(cfg: AppConfig, r: Report):
    def of(kind):
        return {c: by for c, by in r.income.items() if cfg.accounts[c].type == kind}

    revenue, expense = of("revenue"), of("expense")
    costs = {c: {e: -x for e, x in by.items()} for c, by in expense.items()}
    return [
        *((cfg.accounts[c].name.replace(" (contra revenue)", ""), {c: by}, False) for c, by in revenue.items()),
        ("Total revenue", revenue, True),
        *((cfg.accounts[c].name, {c: by}, False) for c, by in costs.items()),
        ("Total expenses", costs, True),
        ("Net income", r.income, True),
    ]


def _balance_lines(cfg: AppConfig, r: Report):
    def of(kind, sign):
        return {c: {e: sign * x for e, x in by.items()} for c, by in r.assets_etc.items() if cfg.accounts[c].type == kind}

    assets, owed, equity = of("asset", 1), of("liability", -1), of("equity", -1)
    # Income is not a balance sheet account here, so these two get keys that no account uses.
    earlier, this_month = {"earlier": r.earlier}, {"this month": {e: r.net_income(e) for e in r.kinds}}
    return [
        *((cfg.accounts[c].name, {c: by}, False) for c, by in assets.items()),
        ("Total assets", assets, True),
        *((cfg.accounts[c].name, {c: by}, False) for c, by in {**owed, **equity}.items()),
        ("Income from earlier months", earlier, False),
        ("Net income this month", this_month, False),
        ("Total liabilities and equity", {**owed, **equity, **earlier, **this_month}, True),
    ]


def document(cfg: AppConfig, r: Report) -> Document:
    ids = {kind: [e for e, k in r.kinds.items() if k == kind] for kind in ("pc", "franchise", "franchisor")}
    groups = [("Practices", ids["pc"]), ("Clinic cos.", ids["franchise"]), ("Franchisor", ids["franchisor"])]

    def total(name):
        return sum((getattr(c, name) for c in r.cash), ZERO)

    columns = ("opening", "operating", "transfers", "closing", "to_settle", "after_settlement")
    cash = [[c.name, *(fmt(getattr(c, n)) for n in columns)] for c in r.cash]
    cash.append(["Total", *(fmt(total(n)) for n in columns)])

    lowest = min(r.cash, key=lambda c: c.closing)
    income = sum((r.net_income(e) for e in r.kinds), ZERO)
    summary = [
        ["Cash, all entities", fmt(total("closing"))],
        ["Change in the month", fmt(total("closing") - total("opening"))],
        ["Combined net income", fmt(income)],
        [f"Lowest balance: {lowest.name}", fmt(lowest.closing)],
    ]
    sections = [
        Section("At a glance", summary, note="Open items: " + ("; ".join(r.open_items) + "." if r.open_items else "none.")),
        Section("Cash by entity", cash, ["", "Opening", "Operating", "Transfers", "Closing", "To settle", "After"], total=True,
                note=f"To settle is the net amount each entity receives or (pays) by {r.settlement_date}. After is cash once that has moved."),
        _table("Combined income statement", cfg, r, groups, _income_lines(cfg, r), True),
        _table("Combined balance sheet", cfg, r, groups, _balance_lines(cfg, r), True),
    ]
    # One pair of statements per clinic, so a clinic added in config gets its own table.
    for c in cfg.clinics:
        pair = [(_short_name(cfg, e.id), [e.id]) for e in (c.pc, c.franchise)]
        place = c.name.replace(" (synthetic)", "")
        sections.append(_table(f"{place}: income statement", cfg, r, pair, _income_lines(cfg, r), False))
        sections.append(_table(f"{place}: balance sheet", cfg, r, pair, _balance_lines(cfg, r), False))

    details = [
        f"{len(cfg.clinics)} clinics, {len(r.kinds)} entities. Period: {month_start(r.month)} to {month_end(r.month)}, "
        f"{r.status.lower()}. Synthetic data.",
        "Combined means added together with intercompany removed. It is not a consolidation, which depends on the real agreements.",
    ]
    return Document(f"Leadership Report: {month_name(r.month)}", details, sections, month_end(r.month))


def write_report(conn, cfg: AppConfig, month: str, out_dir: str | Path) -> list[Path]:
    """The report as Markdown and PDF, under <out_dir>/<month>/."""
    return documents.write(document(cfg, build_report(conn, cfg, month)), Path(out_dir) / month, "leadership-report", landscape=True)
