"""The close: eleven checks, and a period that only locks when all of them pass."""

from dataclasses import dataclass

from . import deferrals, transfers
from .bankrec import moved_cash, open_exceptions
from .config import AppConfig, User
from .db import one
from .errors import CloseBlockedError, InvalidTransitionError
from .intercompany import aging, assert_mirrors, balances
from .ledger import (
    DEFERRED_REVENUE,
    NOTES_PAYABLE,
    NOTES_RECEIVABLE,
    RESERVE_DEPOSIT,
    balance,
    movement,
    period_status,
    trial_balance,
)
from .loans import total_balance
from .money import ZERO, Money, fmt, from_cents
from .monthend import collections, fee_owed, has_run, required_reserve
from .periods import days_in, month_end, month_start


@dataclass(frozen=True)
class CheckResult:
    id: str
    name: str
    passed: bool
    detail: str


def run_checks(conn, cfg: AppConfig, month: str) -> list[CheckResult]:
    results = []
    for check_id, name, check in CHECKS:
        problems, summary = check(conn, cfg, month)
        results.append(CheckResult(check_id, name, not problems, "; ".join(problems) or summary))
    return results


def close_period(conn, cfg: AppConfig, month: str, closed_by: User) -> list[CheckResult]:
    """Lock the month, or raise CloseBlockedError with the checks that failed."""
    if period_status(conn, month) == "CLOSED":
        raise InvalidTransitionError(f"{month} is already closed")
    results = run_checks(conn, cfg, month)
    failed = [r for r in results if not r.passed]
    if failed:
        raise CloseBlockedError(failed)
    conn.execute("UPDATE periods SET status = 'CLOSED', closed_at = ?, closed_by = ? WHERE month = ?",
                 (month_end(month).isoformat(), closed_by.id, month))
    return results


def format_checks(results: list[CheckResult], indent: str = "") -> str:
    lines = [f"{indent}{'ID':<4} {'Check':<38} {'Result':<7} Detail"]
    lines += [f"{indent}{r.id:<4} {r.name:<38} {'PASS' if r.passed else 'FAIL':<7} {r.detail}" for r in results]
    return "\n".join(lines)


# Each check returns (problems, summary). No problems means it passes.


def _span(month):
    return month_start(month).isoformat(), month_end(month).isoformat()


def _ledgers_balanced(conn, cfg, month):
    end = month_end(month)
    bad = conn.execute(
        "SELECT e.id, e.entity_id, SUM(l.amount_cents) AS cents FROM journal_entries e"
        " JOIN journal_lines l ON l.entry_id = e.id WHERE e.entry_date <= ? GROUP BY e.id HAVING cents != 0",
        (end.isoformat(),),
    ).fetchall()
    problems = [f"entry {r['id']} in {r['entity_id']} is off by {fmt(from_cents(r['cents']))}" for r in bad]
    for e in cfg.entities:
        total = sum((r[2] for r in trial_balance(conn, e.id, end)), ZERO)
        if total:
            problems.append(f"{e.id} trial balance is off by {fmt(total)}")
    return problems, f"{len(cfg.entities)} entities"


def _mirrors(conn, cfg, month):
    end = month_end(month)
    problems = [f"{p.entity_a} / {p.entity_b} ({p.account_a}) differ by {fmt(p.difference)}" for p in assert_mirrors(conn, end)]
    return problems, f"{len(balances(conn, end))} pairs net to 0.00"


def _dual_approved(conn, cfg, month):
    rows = conn.execute("SELECT * FROM transfers WHERE status = 'EXECUTED' AND value_date BETWEEN ? AND ?", _span(month)).fetchall()
    problems = []
    for t in rows:
        approver = cfg.users.get(t["approved_by"])
        if approver is None or "approve" not in approver.roles:
            problems.append(f"TRF-{t['id']} has no authorized approver")
        elif approver.id == t["prepared_by"]:
            problems.append(f"TRF-{t['id']} was prepared and approved by {approver.id}")
    return problems, f"{len(rows)} of {len(rows)}"


def _none_pending(conn, cfg, month):
    rows = transfers.pending(conn, month_start(month), month_end(month))
    detail = ", ".join(f"{t['from_entity']} to {t['to_entity']}, {t['value_date']}" for t in rows)
    return [f"{len(rows)} pending: {detail}"] if rows else [], "none pending"


def _recs_complete(conn, cfg, month):
    recs = conn.execute("SELECT * FROM reconciliations WHERE rec_date BETWEEN ? AND ?", _span(month)).fetchall()
    done = {(r["bank_account_id"], r["rec_date"]) for r in recs}
    people = {(r["bank_account_id"], r["reconciled_by"]) for r in recs}
    accounts, days = [e.bank_account.id for e in cfg.entities], days_in(month)
    problems = []
    for account in accounts:
        missing = [d for d in days if (account, d.isoformat()) not in done]
        if missing:
            problems.append(f"{account} has no rec for {len(missing)} days, first {missing[0]}")
    for account, person in sorted(people):
        if moved_cash(conn, account, person):
            problems.append(f"{person} reconciled {account} and also moved its cash")
    expected = len(accounts) * len(days)
    return problems, f"{expected} of {expected}"


def _recs_tied(conn, cfg, month):
    end = month_end(month)
    open_items = open_exceptions(conn, end)
    problems = []
    if open_items:
        detail = ", ".join(
            f"{x['bank_account_id']} {x['kind']} {fmt(from_cents(x['bank_cents'] - x['ledger_cents']))}" for x in open_items
        )
        problems.append(f"{len(open_items)} open: {detail}")
    explained = {x["bank_account_id"] for x in open_items}
    for e in cfg.entities:
        status = one(conn, "SELECT status FROM reconciliations WHERE bank_account_id = ? AND rec_date = ? ORDER BY id DESC",
                     (e.bank_account.id, end.isoformat()))
        if status != "TIED" and e.bank_account.id not in explained:
            problems.append(f"{e.bank_account.id} is {'not tied' if status else 'not reconciled'} at {end}")
    return problems, f"{len(cfg.entities)} accounts tied at {end}"


def _fees_agree(conn, cfg, month):
    """Recompute every fee from revenue and compare it with what each ledger says."""
    span = month_start(month), month_end(month)
    expected: dict[tuple[str, str], Money] = {}
    lines = 0
    for clinic in cfg.clinics:
        net = collections(conn, clinic, month).net
        for fee in clinic.fees:
            owed = fee_owed(clinic, fee, month, net)
            expense = cfg.party(clinic, fee.payer).id, fee.expense_account
            revenue = cfg.party(clinic, fee.payee).id, fee.revenue_account
            expected[expense] = expected.get(expense, ZERO) + owed
            expected[revenue] = expected.get(revenue, ZERO) - owed
            lines += 1
    problems = [] if has_run(conn, month) else ["month-end has not run"]
    if not problems:
        for (entity, account), amount in expected.items():
            actual = movement(conn, entity, account, *span)
            if actual != amount:
                problems.append(f"{entity} {account} is {fmt(actual)}, agreement says {fmt(amount)}")
    return problems, f"{lines} fees recomputed from revenue"


def _reserves(conn, cfg, month):
    problems = []
    for clinic in cfg.clinics:
        held = balance(conn, clinic.franchise.id, RESERVE_DEPOSIT, month_end(month))
        required = required_reserve(clinic, collections(conn, clinic, month).net)
        if held != required:
            problems.append(f"{clinic.clinic_id} holds {fmt(held)}, needs {fmt(required)}")
    return problems, f"{len(cfg.clinics)} clinics"


def _loans(conn, cfg, month):
    end, fr = month_end(month), cfg.franchisor.id
    problems = []
    for clinic in cfg.clinics:
        owed, fe = total_balance(clinic.loans, end), clinic.franchise.id
        sides = ((fe, NOTES_PAYABLE, -balance(conn, fe, NOTES_PAYABLE, end, fr)),
                 (fr, NOTES_RECEIVABLE, balance(conn, fr, NOTES_RECEIVABLE, end, fe)))
        for entity, account, booked in sides:
            if booked != owed:
                problems.append(f"{clinic.clinic_id}: {entity} {account} is {fmt(booked)}, schedule says {fmt(owed)}")
    return problems, f"{sum(len(c.loans) for c in cfg.clinics)} loans"


def _settled_on_time(conn, cfg, month):
    end = month_end(month)
    late = [a for a in aging(conn, end) if a["due_date"] <= end.isoformat()]
    if not late:
        return [], "nothing past due"
    groups = sorted({(a["clinic_id"], a["fee_name"]) for a in late})
    return [f"{len(late)} accruals past due: " + ", ".join(f"{c} {f}" for c, f in groups)], ""


def _deferrals(conn, cfg, month):
    end, problems, items = month_end(month), [], 0
    for clinic in cfg.clinics:
        sold = deferrals.sales(conn, cfg, clinic, end)
        items += len(sold)
        booked, owed = -balance(conn, clinic.pc.id, DEFERRED_REVENUE, end), deferrals.unearned_total(sold, end)
        if booked != owed:
            problems.append(f"{clinic.pc.id} defers {fmt(booked)}, undelivered care is {fmt(owed)}")
    return problems, f"{items} prepaid sales"


CHECKS = [
    ("C01", "Ledgers balanced", _ledgers_balanced),
    ("C02", "Intercompany mirrors", _mirrors),
    ("C03", "Transfers dual-approved", _dual_approved),
    ("C04", "No open transfer requests", _none_pending),
    ("C05", "Daily recs complete and independent", _recs_complete),
    ("C06", "Bank recs tied", _recs_tied),
    ("C07", "Fees agree to agreement terms", _fees_agree),
    ("C08", "Reserves at required level", _reserves),
    ("C09", "Loan balances tie to schedule", _loans),
    ("C10", "Settlements on schedule", _settled_on_time),
    ("C11", "Deferred revenue ties to care owed", _deferrals),
]
