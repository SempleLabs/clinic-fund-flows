"""Cash transfers between entities, with dual approval.

PENDING_APPROVAL -> APPROVED -> EXECUTED, or PENDING_APPROVAL -> REJECTED.

The *_at columns hold the business date being simulated, not the wall clock, so a run
with the same seed always writes the same rows.
"""

from datetime import date
from decimal import Decimal

from .config import User
from .db import add_bank_line, one, transaction
from .errors import InvalidTransitionError, NotApprovedError, RoleError, SelfApprovalError
from .ledger import (
    CASH,
    INTERCOMPANY,
    INTEREST_EXPENSE,
    INTEREST_INCOME,
    NOTES_PAYABLE,
    NOTES_RECEIVABLE,
    cr,
    dr,
    post,
)
from .money import ZERO, from_cents, to_cents


def get(conn, transfer_id: int):
    row = conn.execute(
        "SELECT t.*, f.entity_id AS from_entity, p.entity_id AS to_entity FROM transfers t"
        " JOIN bank_accounts f ON f.id = t.from_account_id JOIN bank_accounts p ON p.id = t.to_account_id"
        " WHERE t.id = ?",
        (transfer_id,),
    ).fetchone()
    if row is None:
        raise InvalidTransitionError(f"no transfer {transfer_id}")
    return row


def _require(user: User, role: str) -> None:
    if role not in user.roles:
        raise RoleError(f"{user.id} does not hold the {role} role")


def request(conn, from_account: str, to_account: str, amount: Decimal, value_date: date, purpose: str, memo: str,
            prepared_by: User, interest: Decimal = ZERO) -> int:
    """Prepare a transfer. For a loan payment, interest says how much of the amount is interest."""
    _require(prepared_by, "prepare")
    if amount <= 0:
        raise ValueError("a transfer amount must be positive")
    if from_account == to_account:
        raise ValueError("a transfer needs two different accounts")
    return conn.execute(
        "INSERT INTO transfers (from_account_id, to_account_id, amount_cents, value_date, purpose, memo,"
        " interest_cents, status, prepared_by, prepared_at) VALUES (?,?,?,?,?,?,?,'PENDING_APPROVAL',?,?)",
        (from_account, to_account, to_cents(amount), value_date.isoformat(), purpose, memo, to_cents(interest),
         prepared_by.id, value_date.isoformat()),
    ).lastrowid


def approve(conn, transfer_id: int, approved_by: User, on: date | None = None) -> None:
    """Approve a pending transfer. Approving late moves the value date to the approval date."""
    t = get(conn, transfer_id)
    if approved_by.id == t["prepared_by"]:
        raise SelfApprovalError(f"{approved_by.id} prepared transfer {transfer_id} and cannot approve it")
    _require(approved_by, "approve")
    if t["status"] != "PENDING_APPROVAL":
        raise InvalidTransitionError(f"transfer {transfer_id} is {t['status']}, not PENDING_APPROVAL")
    value_date = max(t["value_date"], on.isoformat()) if on else t["value_date"]
    conn.execute(
        "UPDATE transfers SET status = 'APPROVED', approved_by = ?, approved_at = ?, value_date = ? WHERE id = ?",
        (approved_by.id, value_date, value_date, transfer_id),
    )


def reject(conn, transfer_id: int, by: User, reason: str) -> None:
    """Reject a pending transfer and release its accruals, so the next settlement picks them up."""
    _require(by, "approve")
    t = get(conn, transfer_id)
    if t["status"] != "PENDING_APPROVAL":
        raise InvalidTransitionError(f"transfer {transfer_id} is {t['status']}, not PENDING_APPROVAL")
    with transaction(conn):
        conn.execute("UPDATE transfers SET status = 'REJECTED', reject_reason = ? WHERE id = ?", (reason, transfer_id))
        conn.execute("UPDATE accruals SET transfer_id = NULL WHERE transfer_id = ?", (transfer_id,))


def execute(conn, transfer_id: int) -> None:
    """Move the cash: both ledgers, both bank accounts and the linked accruals, or nothing."""
    t = get(conn, transfer_id)
    if t["status"] == "EXECUTED":
        raise InvalidTransitionError(f"transfer {transfer_id} has already been executed")
    if t["status"] != "APPROVED":
        raise NotApprovedError(f"transfer {transfer_id} is {t['status']}, not APPROVED")

    amount, interest = from_cents(t["amount_cents"]), from_cents(t["interest_cents"])
    payer, payee = t["from_entity"], t["to_entity"]
    if t["purpose"] == "loan_payment":
        paid = [dr(NOTES_PAYABLE, amount - interest, payee), dr(INTEREST_EXPENSE, interest, payee)]
        received = [cr(NOTES_RECEIVABLE, amount - interest, payer), cr(INTEREST_INCOME, interest, payer)]
    else:
        paid, received = [dr(INTERCOMPANY, amount, payee)], [cr(INTERCOMPANY, amount, payer)]

    ref, day = f"TRF-{transfer_id}", date.fromisoformat(t["value_date"])
    with transaction(conn):
        for entity, lines in ((payer, paid + [cr(CASH, amount)]), (payee, [dr(CASH, amount)] + received)):
            post(conn, entity, day, [line for line in lines if line.amount], t["memo"], "transfer", ref,
                 t["prepared_by"], t["approved_by"])
        add_bank_line(conn, t["from_account_id"], day, -t["amount_cents"], t["memo"], ref)
        add_bank_line(conn, t["to_account_id"], day, t["amount_cents"], t["memo"], ref)
        conn.execute("UPDATE transfers SET status = 'EXECUTED', executed_at = ? WHERE id = ?",
                     (t["value_date"], transfer_id))
        conn.execute("UPDATE accruals SET settled = 1 WHERE transfer_id = ?", (transfer_id,))


def pending(conn, start: date, end: date) -> list:
    """Unapproved transfers with a value date in the range."""
    ids = conn.execute(
        "SELECT id FROM transfers WHERE status = 'PENDING_APPROVAL' AND value_date BETWEEN ? AND ? ORDER BY id",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return [get(conn, r["id"]) for r in ids]
