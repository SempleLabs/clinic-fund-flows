"""What the entities owe each other: accrue on both ledgers, check the mirrors, settle in cash."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from . import transfers
from .config import AppConfig, LeavePending, User
from .db import transaction
from .ledger import (
    INTERCOMPANY,
    NOTES_PAYABLE,
    NOTES_RECEIVABLE,
    RESERVE_DEPOSIT,
    RESERVES_HELD,
    balance,
    cr,
    dr,
    post,
)
from .money import Money, from_cents, to_cents

# Accounts that must net to zero between a pair of entities.
MIRRORS = [(INTERCOMPANY, INTERCOMPANY), (RESERVE_DEPOSIT, RESERVES_HELD), (NOTES_PAYABLE, NOTES_RECEIVABLE)]


@dataclass(frozen=True)
class PairBalance:
    entity_a: str
    account_a: str
    balance_a: Money
    entity_b: str
    account_b: str
    balance_b: Money

    @property
    def difference(self) -> Money:
        return self.balance_a + self.balance_b


def accrue(conn, clinic_id: str, name: str, kind: str, day: date, due: date, payer: str, payee: str,
           amount: Decimal, payer_account: str, payee_account: str) -> None:
    """Record that payer owes payee, on both ledgers at once. A negative amount reverses."""
    if amount == 0:
        return
    memo = f"{name} {kind.replace('_', ' ')}"
    with transaction(conn):
        accrual_id = conn.execute(
            "INSERT INTO accruals (clinic_id, fee_name, kind, accrual_date, due_date, payer_entity_id,"
            " payee_entity_id, amount_cents) VALUES (?,?,?,?,?,?,?,?)",
            (clinic_id, name, kind, day.isoformat(), due.isoformat(), payer, payee, to_cents(amount)),
        ).lastrowid
        ref = f"ACC-{accrual_id}"
        post(conn, payer, day, [dr(payer_account, amount, payee), cr(INTERCOMPANY, amount, payee)], memo, "accrual", ref)
        post(conn, payee, day, [dr(INTERCOMPANY, amount, payer), cr(payee_account, amount, payer)], memo, "accrual", ref)


def balances(conn, as_of: date) -> list[PairBalance]:
    """Both sides of every pair of entities that has ever used a mirrored account."""
    found = set()
    for mine, theirs in MIRRORS:
        for side, other in ((mine, theirs), (theirs, mine)):
            rows = conn.execute(
                "SELECT DISTINCT e.entity_id, l.counterparty_entity_id FROM journal_lines l"
                " JOIN journal_entries e ON e.id = l.entry_id WHERE l.account = ? AND e.entry_date <= ?",
                (side, as_of.isoformat()),
            )
            for entity, counterparty in rows:
                if side == other:
                    found.add((mine, theirs, *sorted((entity, counterparty))))
                elif side == mine:
                    found.add((mine, theirs, entity, counterparty))
                else:
                    found.add((mine, theirs, counterparty, entity))
    return [
        PairBalance(a, mine, balance(conn, a, mine, as_of, b), b, theirs, balance(conn, b, theirs, as_of, a))
        for mine, theirs, a, b in sorted(found)
    ]


def assert_mirrors(conn, as_of: date) -> list[PairBalance]:
    """The pairs whose two sides do not net to zero. Empty means everything agrees."""
    return [p for p in balances(conn, as_of) if p.difference != 0]


def aging(conn, as_of: date) -> list:
    """Accruals dated on or before the day and not settled yet, oldest due date first."""
    return conn.execute(
        "SELECT * FROM accruals WHERE settled = 0 AND accrual_date <= ? ORDER BY due_date, id", (as_of.isoformat(),)
    ).fetchall()


def settle(conn, cfg: AppConfig, day: date, preparer: User, approver: User) -> list[int]:
    """Net every due accrual per pair of entities and move one transfer per pair."""
    by_pair: dict[tuple[str, str], list] = {}
    for a in conn.execute(
        "SELECT * FROM accruals WHERE settled = 0 AND transfer_id IS NULL AND due_date <= ? ORDER BY id",
        (day.isoformat(),),
    ).fetchall():
        by_pair.setdefault(tuple(sorted((a["payer_entity_id"], a["payee_entity_id"]))), []).append(a)

    left_pending = {
        (x.from_entity, x.to_entity)
        for x in cfg.simulation.injected_exceptions
        if isinstance(x, LeavePending) and x.date == day
    }

    created = []
    with transaction(conn):
        for (first, second), items in sorted(by_pair.items()):
            net = sum(a["amount_cents"] if a["payer_entity_id"] == first else -a["amount_cents"] for a in items)
            ids = [(a["id"],) for a in items]
            if net == 0:
                conn.executemany("UPDATE accruals SET settled = 1 WHERE id = ?", ids)
                continue
            payer, payee = (first, second) if net > 0 else (second, first)
            transfer_id = transfers.request(
                conn, cfg.entity(payer).bank_account.id, cfg.entity(payee).bank_account.id, from_cents(abs(net)), day,
                "settlement", f"Settlement {payer} to {payee}", preparer,
            )
            conn.executemany(f"UPDATE accruals SET transfer_id = {transfer_id} WHERE id = ?", ids)
            created.append(transfer_id)
            if (payer, payee) not in left_pending:
                transfers.approve(conn, transfer_id, approver)
                transfers.execute(conn, transfer_id)
    return created
