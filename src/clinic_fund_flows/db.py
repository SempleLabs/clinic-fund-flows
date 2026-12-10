"""SQLite schema and connection. Amounts are integer cents; dates are ISO text."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .config import AppConfig

SCHEMA = """
CREATE TABLE accounts (
    code TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
    applies_to TEXT NOT NULL, needs_counterparty INTEGER NOT NULL
);
CREATE TABLE entities (
    id TEXT PRIMARY KEY, clinic_id TEXT, kind TEXT NOT NULL, legal_name TEXT NOT NULL
);
CREATE TABLE bank_accounts (
    id TEXT PRIMARY KEY, entity_id TEXT NOT NULL UNIQUE REFERENCES entities(id),
    bank TEXT NOT NULL, last4 TEXT NOT NULL
);
CREATE TABLE journal_entries (
    id INTEGER PRIMARY KEY, entity_id TEXT NOT NULL REFERENCES entities(id),
    entry_date TEXT NOT NULL, memo TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('activity','accrual','transfer','adjustment','opening')),
    ref TEXT, prepared_by TEXT, approved_by TEXT
);
-- Signed amounts: debit positive, credit negative.
CREATE TABLE journal_lines (
    id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL REFERENCES journal_entries(id),
    account TEXT NOT NULL REFERENCES accounts(code), amount_cents INTEGER NOT NULL,
    counterparty_entity_id TEXT REFERENCES entities(id),
    cleared_rec_id INTEGER REFERENCES reconciliations(id)
);
CREATE TABLE activity (
    id INTEGER PRIMARY KEY, clinic_id TEXT NOT NULL, entity_id TEXT NOT NULL REFERENCES entities(id),
    date TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('settlement_card','settlement_ach','refund','expense')),
    account TEXT NOT NULL REFERENCES accounts(code), amount_cents INTEGER NOT NULL, ref TEXT NOT NULL
);
-- Signed amounts: money in positive, money out negative.
CREATE TABLE bank_lines (
    id INTEGER PRIMARY KEY, bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
    date TEXT NOT NULL, amount_cents INTEGER NOT NULL, description TEXT NOT NULL, ref TEXT,
    matched_rec_id INTEGER REFERENCES reconciliations(id)
);
CREATE TABLE transfers (
    id INTEGER PRIMARY KEY,
    from_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
    to_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0), value_date TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('settlement','loan_payment')), memo TEXT NOT NULL,
    interest_cents INTEGER NOT NULL DEFAULT 0,  -- loan payments only: the interest part of the amount
    status TEXT NOT NULL CHECK (status IN ('PENDING_APPROVAL','APPROVED','EXECUTED','REJECTED')),
    prepared_by TEXT NOT NULL, prepared_at TEXT NOT NULL,
    approved_by TEXT, approved_at TEXT, executed_at TEXT, reject_reason TEXT
);
-- Signed amounts: positive means the payer owes the payee.
CREATE TABLE accruals (
    id INTEGER PRIMARY KEY, clinic_id TEXT NOT NULL, fee_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('estimate','flat','true_up','reserve')),
    accrual_date TEXT NOT NULL, due_date TEXT NOT NULL,
    payer_entity_id TEXT NOT NULL REFERENCES entities(id),
    payee_entity_id TEXT NOT NULL REFERENCES entities(id),
    amount_cents INTEGER NOT NULL, transfer_id INTEGER REFERENCES transfers(id),
    settled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE reconciliations (
    id INTEGER PRIMARY KEY, bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
    rec_date TEXT NOT NULL, reconciled_by TEXT NOT NULL,
    bank_balance_cents INTEGER NOT NULL, book_balance_cents INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('TIED','EXCEPTIONS')), created_at TEXT NOT NULL
);
CREATE TABLE rec_exceptions (
    id INTEGER PRIMARY KEY, rec_id INTEGER NOT NULL REFERENCES reconciliations(id),
    bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
    kind TEXT NOT NULL CHECK (kind IN ('bank_only','ledger_only','amount_mismatch')),
    ref TEXT, bank_cents INTEGER NOT NULL, ledger_cents INTEGER NOT NULL, item_date TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0
);
-- A month gets a row when month-end runs (OPEN), and the close sets it to CLOSED.
CREATE TABLE periods (
    month TEXT PRIMARY KEY, status TEXT NOT NULL CHECK (status IN ('OPEN','CLOSED')),
    closed_at TEXT, closed_by TEXT
);
CREATE TABLE daily_runs (day TEXT PRIMARY KEY);

CREATE INDEX ix_lines_entry ON journal_lines(entry_id);
CREATE INDEX ix_lines_account ON journal_lines(account);
CREATE INDEX ix_entries_entity ON journal_entries(entity_id, entry_date);
CREATE INDEX ix_bank_lines ON bank_lines(bank_account_id, date);
CREATE INDEX ix_activity ON activity(date, entity_id);
CREATE INDEX ix_accruals ON accruals(settled, due_date);
"""


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    """All or nothing. Nests, because each level is a savepoint."""
    conn.execute("SAVEPOINT step")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK TO step")
        conn.execute("RELEASE step")
        raise
    conn.execute("RELEASE step")


def create_schema(conn: sqlite3.Connection, cfg: AppConfig) -> None:
    """Create the tables and load the reference data that comes from config."""
    conn.executescript(SCHEMA)
    with transaction(conn):
        conn.executemany(
            "INSERT INTO accounts VALUES (?,?,?,?,?)",
            [(a.code, a.name, a.type, ",".join(a.applies_to), int(a.counterparty)) for a in cfg.accounts.values()],
        )
        owners = [(e, c.clinic_id) for c in cfg.clinics for e in (c.pc, c.franchise)] + [(cfg.franchisor, None)]
        conn.executemany(
            "INSERT INTO entities VALUES (?,?,?,?)", [(e.id, cid, e.kind, e.legal_name) for e, cid in owners]
        )
        conn.executemany(
            "INSERT INTO bank_accounts VALUES (?,?,?,?)",
            [(e.bank_account.id, e.id, e.bank_account.bank, e.bank_account.last4) for e, _ in owners],
        )


def one(conn: sqlite3.Connection, sql: str, params=()):
    """First column of the first row, or None."""
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else None


def add_bank_line(conn, bank_account_id: str, day, amount_cents: int, description: str, ref: str | None) -> int:
    return conn.execute(
        "INSERT INTO bank_lines (bank_account_id, date, amount_cents, description, ref) VALUES (?,?,?,?,?)",
        (bank_account_id, day.isoformat(), amount_cents, description, ref),
    ).lastrowid
