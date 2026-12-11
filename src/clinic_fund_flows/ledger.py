"""Double-entry ledger, one per entity. Append-only: corrections are new entries."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .config import AppConfig, User
from .db import add_bank_line, connect, create_schema, one, transaction
from .errors import (
    ClosedPeriodError,
    RoleError,
    SelfApprovalError,
    UnbalancedEntryError,
    UnknownAccountError,
)
from .loans import total_balance
from .money import Money, from_cents, to_cents
from .periods import month_of, month_start

CASH = "1000"
INTERCOMPANY = "1300"
RESERVE_DEPOSIT = "1400"
NOTES_RECEIVABLE = "1500"
DEFERRED_REVENUE = "2300"
RESERVES_HELD = "2400"
NOTES_PAYABLE = "2500"
OPENING_EQUITY = "3900"
REVENUE = "4000"
DEFERRAL = "4010"
REFUNDS = "4050"
INTEREST_INCOME = "4300"
INTEREST_EXPENSE = "6400"


@dataclass(frozen=True)
class Line:
    account: str
    amount: Decimal  # signed: debit positive, credit negative
    counterparty: str | None = None


def dr(account: str, amount: Decimal, counterparty: str | None = None) -> Line:
    return Line(account, amount, counterparty)


def cr(account: str, amount: Decimal, counterparty: str | None = None) -> Line:
    return Line(account, -amount, counterparty)


def period_status(conn, month: str) -> str:
    return one(conn, "SELECT status FROM periods WHERE month = ?", (month,)) or "OPEN"


def post(conn, entity_id: str, entry_date: date, lines: list[Line], memo: str, source: str, ref: str | None,
         prepared_by: str | None = None, approved_by: str | None = None) -> int:
    """Post one entry. Every check runs before anything is written."""
    if period_status(conn, month_of(entry_date)) == "CLOSED":
        raise ClosedPeriodError(f"{month_of(entry_date)} is closed; cannot post {memo!r} dated {entry_date}")

    kind = one(conn, "SELECT kind FROM entities WHERE id = ?", (entity_id,))
    if kind is None:
        raise UnknownAccountError(f"unknown entity {entity_id!r}")
    for line in lines:
        account = conn.execute("SELECT * FROM accounts WHERE code = ?", (line.account,)).fetchone()
        if account is None or kind not in account["applies_to"].split(","):
            raise UnknownAccountError(f"account {line.account} is not valid for {entity_id} ({kind})")
        if account["needs_counterparty"] and not line.counterparty:
            raise UnknownAccountError(f"account {line.account} needs a counterparty")
        if line.counterparty == entity_id:
            raise UnknownAccountError(f"{entity_id} cannot be its own counterparty")

    total = sum((line.amount for line in lines), Decimal(0))
    if not lines or total != 0:
        raise UnbalancedEntryError(f"{memo!r} for {entity_id} is out of balance by {total}")

    with transaction(conn):
        entry_id = conn.execute(
            "INSERT INTO journal_entries (entity_id, entry_date, memo, source, ref, prepared_by, approved_by)"
            " VALUES (?,?,?,?,?,?,?)",
            (entity_id, entry_date.isoformat(), memo, source, ref, prepared_by, approved_by),
        ).lastrowid
        conn.executemany(
            "INSERT INTO journal_lines (entry_id, account, amount_cents, counterparty_entity_id) VALUES (?,?,?,?)",
            [(entry_id, line.account, to_cents(line.amount), line.counterparty) for line in lines],
        )
    return entry_id


def post_adjustment(conn, entity_id: str, entry_date: date, lines: list[Line], memo: str, ref: str | None,
                    prepared_by: User, approved_by: User) -> int:
    """A manual entry. Needs a preparer and a different approver."""
    if prepared_by.id == approved_by.id:
        raise SelfApprovalError(f"{approved_by.id} cannot approve an adjustment they prepared")
    if "prepare" not in prepared_by.roles:
        raise RoleError(f"{prepared_by.id} does not hold the prepare role")
    if "approve" not in approved_by.roles:
        raise RoleError(f"{approved_by.id} does not hold the approve role")
    return post(conn, entity_id, entry_date, lines, memo, "adjustment", ref, prepared_by.id, approved_by.id)


def movement(conn, entity_id: str, account: str, start: date | None, end: date, counterparty: str | None = None) -> Money:
    """Net debit-positive activity in an account between two dates, inclusive."""
    sql = (
        "SELECT SUM(l.amount_cents) FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id"
        " WHERE e.entity_id = ? AND l.account = ? AND e.entry_date <= ?"
    )
    params = [entity_id, account, end.isoformat()]
    if start is not None:
        sql += " AND e.entry_date >= ?"
        params.append(start.isoformat())
    if counterparty is not None:
        sql += " AND l.counterparty_entity_id = ?"
        params.append(counterparty)
    return from_cents(one(conn, sql, params))


def balance(conn, entity_id: str, account: str, as_of: date, counterparty: str | None = None) -> Money:
    """Debit-positive balance at the end of a day."""
    return movement(conn, entity_id, account, None, as_of, counterparty)


def trial_balance(conn, entity_id: str, as_of: date) -> list[tuple[str, str, Money]]:
    """(code, name, debit-positive balance) for every account the entity has used."""
    rows = conn.execute(
        "SELECT a.code, a.name, SUM(l.amount_cents) AS cents FROM journal_lines l"
        " JOIN journal_entries e ON e.id = l.entry_id JOIN accounts a ON a.code = l.account"
        " WHERE e.entity_id = ? AND e.entry_date <= ? GROUP BY a.code ORDER BY a.code",
        (entity_id, as_of.isoformat()),
    )
    return [(r["code"], r["name"], from_cents(r["cents"])) for r in rows]


def post_opening_balances(conn, cfg: AppConfig, period_start: date) -> None:
    """Cash, reserves and loans against equity, on both sides of each mirror pair."""
    fr = cfg.franchisor
    fr_lines = [dr(CASH, fr.bank_account.opening_balance)]
    entries = []
    for c in cfg.clinics:
        fe, reserve = c.franchise, c.reserve.opening_balance
        owed = total_balance(c.loans, period_start - timedelta(days=1))
        entries.append((c.pc, [dr(CASH, c.pc.bank_account.opening_balance)]))
        entries.append((fe, [dr(CASH, fe.bank_account.opening_balance), dr(RESERVE_DEPOSIT, reserve, fr.id),
                             cr(NOTES_PAYABLE, owed, fr.id)]))
        fr_lines += [cr(RESERVES_HELD, reserve, fe.id), dr(NOTES_RECEIVABLE, owed, fe.id)]
    entries.append((fr, fr_lines))

    with transaction(conn):
        for entity, lines in entries:
            lines = [line for line in lines if line.amount]
            equity = sum((line.amount for line in lines), Decimal(0))
            if lines:
                post(conn, entity.id, period_start, lines + [cr(OPENING_EQUITY, equity)],
                     "Opening balances", "opening", "OPENING")
            cash = entity.bank_account.opening_balance
            if cash:
                add_bank_line(conn, entity.bank_account.id, period_start, to_cents(cash), "Opening balance", "OPENING")


def create_books(path: str | Path, cfg: AppConfig, month: str):
    """A fresh database with opening balances. Replaces any file already at the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    conn = connect(path)
    create_schema(conn, cfg)
    post_opening_balances(conn, cfg, month_start(month))
    return conn
