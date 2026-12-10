"""Bank reconciliation: match bank lines to ledger cash, and report what does not match."""

from dataclasses import dataclass
from datetime import date

from .config import User
from .db import one, transaction
from .errors import RoleError, SegregationOfDutiesError
from .ledger import CASH
from .money import Money, from_cents, to_cents

DATE_WINDOW_DAYS = 3


@dataclass(frozen=True)
class RecException:
    kind: str  # bank_only, ledger_only or amount_mismatch
    ref: str | None
    bank: Money
    ledger: Money
    item_date: date

    @property
    def difference(self) -> Money:
        return self.bank - self.ledger


@dataclass(frozen=True)
class RecResult:
    rec_id: int
    status: str
    bank_balance: Money
    book_balance: Money
    exceptions: list[RecException]


@dataclass(frozen=True)
class _Item:
    id: int
    date: date
    cents: int
    ref: str | None


def moved_cash(conn, bank_account_id: str, user_id: str) -> bool:
    """Has this person prepared or approved a transfer or adjustment on the account?"""
    return bool(one(
        conn,
        "SELECT EXISTS (SELECT 1 FROM transfers WHERE ? IN (from_account_id, to_account_id)"
        "               AND (prepared_by = ? OR approved_by = ?))"
        " OR EXISTS (SELECT 1 FROM journal_entries e JOIN bank_accounts b ON b.entity_id = e.entity_id"
        "            WHERE b.id = ? AND e.source = 'adjustment' AND (e.prepared_by = ? OR e.approved_by = ?))",
        (bank_account_id, user_id, user_id, bank_account_id, user_id, user_id),
    ))


def reconcile(conn, bank_account_id: str, rec_date: date, reconciler: User) -> RecResult:
    """Reconcile one account as of a day. Unmatched items carry forward to the next run."""
    if "reconcile" not in reconciler.roles:
        raise RoleError(f"{reconciler.id} does not hold the reconcile role")
    if moved_cash(conn, bank_account_id, reconciler.id):
        raise SegregationOfDutiesError(
            f"{reconciler.id} prepared or approved cash movements on {bank_account_id} and cannot reconcile it"
        )

    entity_id = one(conn, "SELECT entity_id FROM bank_accounts WHERE id = ?", (bank_account_id,))
    if entity_id is None:
        raise ValueError(f"unknown bank account {bank_account_id!r}")
    day = rec_date.isoformat()
    bank_cents = one(conn, "SELECT COALESCE(SUM(amount_cents), 0) FROM bank_lines WHERE bank_account_id = ? AND date <= ?",
                     (bank_account_id, day))
    book_cents = one(
        conn, "SELECT COALESCE(SUM(l.amount_cents), 0) FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id"
        " WHERE e.entity_id = ? AND l.account = ? AND e.entry_date <= ?", (entity_id, CASH, day),
    )
    bank = [_Item(r["id"], date.fromisoformat(r["date"]), r["amount_cents"], r["ref"]) for r in conn.execute(
        "SELECT * FROM bank_lines WHERE bank_account_id = ? AND date <= ? AND matched_rec_id IS NULL ORDER BY id",
        (bank_account_id, day))]
    book = [_Item(r["id"], date.fromisoformat(r["entry_date"]), r["amount_cents"], r["ref"]) for r in conn.execute(
        "SELECT l.id, l.amount_cents, e.entry_date, e.ref FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id"
        " WHERE e.entity_id = ? AND l.account = ? AND e.entry_date <= ? AND l.cleared_rec_id IS NULL ORDER BY l.id",
        (entity_id, CASH, day))]

    matched_bank, matched_book, exceptions = _match(bank, book)
    status = "TIED" if bank_cents == book_cents and not exceptions else "EXCEPTIONS"

    with transaction(conn):
        rec_id = conn.execute(
            "INSERT INTO reconciliations (bank_account_id, rec_date, reconciled_by, bank_balance_cents,"
            " book_balance_cents, status, created_at) VALUES (?,?,?,?,?,?,?)",
            (bank_account_id, day, reconciler.id, bank_cents, book_cents, status, day),
        ).lastrowid
        conn.executemany("UPDATE bank_lines SET matched_rec_id = ? WHERE id = ?", [(rec_id, i.id) for i in matched_bank])
        conn.executemany("UPDATE journal_lines SET cleared_rec_id = ? WHERE id = ?", [(rec_id, i.id) for i in matched_book])
        _save_exceptions(conn, rec_id, bank_account_id, day, exceptions)
    return RecResult(rec_id, status, from_cents(bank_cents), from_cents(book_cents), exceptions)


def _match(bank: list[_Item], book: list[_Item]):
    """Returns (matched bank items, matched ledger items, exceptions)."""
    matched_bank, matched_book, exceptions = [], [], []

    # 1 and 2. Same ref: clear it when the totals agree, report a mismatch when they do not.
    shared = {i.ref for i in bank if i.ref} & {i.ref for i in book if i.ref}
    for ref in sorted(shared):
        b, g = [i for i in bank if i.ref == ref], [i for i in book if i.ref == ref]
        b_total, g_total = sum(i.cents for i in b), sum(i.cents for i in g)
        if b_total == g_total:
            matched_bank += b
            matched_book += g
        else:
            exceptions.append(RecException("amount_mismatch", ref, from_cents(b_total), from_cents(g_total),
                                           min(i.date for i in b + g)))

    # 3. No shared ref: exact amount within a few days, and only when there is one candidate each way.
    loose_bank = [i for i in bank if i.ref not in shared]
    loose_book = [i for i in book if i.ref not in shared]

    def candidates(item, others):
        return [o for o in others if o.cents == item.cents and abs((o.date - item.date).days) <= DATE_WINDOW_DAYS]

    pairs = []
    for b in loose_bank:
        found = candidates(b, loose_book)
        if len(found) == 1 and len(candidates(found[0], loose_bank)) == 1:
            pairs.append((b, found[0]))
    matched_bank += [b for b, _ in pairs]
    matched_book += [g for _, g in pairs]

    # 4. Whatever is left is on one side only.
    done_bank, done_book = {b.id for b, _ in pairs}, {g.id for _, g in pairs}
    zero = from_cents(0)
    exceptions += [RecException("bank_only", i.ref, from_cents(i.cents), zero, i.date) for i in loose_bank if i.id not in done_bank]
    exceptions += [RecException("ledger_only", i.ref, zero, from_cents(i.cents), i.date) for i in loose_book if i.id not in done_book]
    return matched_bank, matched_book, exceptions


def _save_exceptions(conn, rec_id: int, bank_account_id: str, day: str, exceptions: list[RecException]) -> None:
    """Open new exceptions, keep the ones still there, and resolve the ones that have cleared."""
    still = [(x.kind, x.ref, to_cents(x.bank), to_cents(x.ledger), x.item_date.isoformat()) for x in exceptions]
    for row in conn.execute(
        "SELECT * FROM rec_exceptions WHERE bank_account_id = ? AND resolved = 0 AND item_date <= ? ORDER BY id",
        (bank_account_id, day),
    ).fetchall():
        key = (row["kind"], row["ref"], row["bank_cents"], row["ledger_cents"], row["item_date"])
        if key in still:
            still.remove(key)
        else:
            conn.execute("UPDATE rec_exceptions SET resolved = 1 WHERE id = ?", (row["id"],))
    conn.executemany(
        "INSERT INTO rec_exceptions (rec_id, bank_account_id, kind, ref, bank_cents, ledger_cents, item_date)"
        " VALUES (?,?,?,?,?,?,?)",
        [(rec_id, bank_account_id, *key) for key in still],
    )


def open_exceptions(conn, as_of: date) -> list:
    return conn.execute(
        "SELECT * FROM rec_exceptions WHERE resolved = 0 AND item_date <= ? ORDER BY bank_account_id, id",
        (as_of.isoformat(),),
    ).fetchall()
