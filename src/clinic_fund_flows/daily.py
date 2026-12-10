"""The daily cycle: post activity, accrue fees, settle what is due, pay loans, reconcile."""

from datetime import date

from . import fees, intercompany, transfers
from .bankrec import reconcile
from .config import AppConfig, User
from .db import one, transaction
from .errors import InvalidTransitionError
from .ledger import CASH, cr, dr, post
from .loans import schedule
from .money import from_cents
from .periods import days_in


def staff(cfg: AppConfig) -> tuple[User, User, User]:
    """Who does what in the scripted runs: preparer, approver, reconciler."""
    return cfg.user("dlee"), cfg.user("mreyes"), cfg.user("spatel")


def has_run(conn, day: date) -> bool:
    return one(conn, "SELECT 1 FROM daily_runs WHERE day = ?", (day.isoformat(),)) is not None


def days_not_run(conn, month: str) -> list[date]:
    return [d for d in days_in(month) if not has_run(conn, d)]


def run_day(conn, cfg: AppConfig, day: date, preparer: User, approver: User, reconciler: User) -> None:
    """One business day for every clinic. The whole day posts, or none of it does."""
    if has_run(conn, day):
        raise InvalidTransitionError(f"{day} has already been run")
    with transaction(conn):
        conn.execute("INSERT INTO daily_runs VALUES (?)", (day.isoformat(),))
        _post_activity(conn, day)
        _accrue_estimates(conn, cfg, day)
        intercompany.settle(conn, cfg, day, preparer, approver)
        _pay_loans(conn, cfg, day, preparer, approver)
        for entity in cfg.entities:
            reconcile(conn, entity.bank_account.id, day, reconciler)


def run_month(conn, cfg: AppConfig, month: str, preparer: User, approver: User, reconciler: User) -> None:
    """Run every day of the month that has not been run yet, in order."""
    for day in days_not_run(conn, month):
        run_day(conn, cfg, day, preparer, approver, reconciler)


def _post_activity(conn, day: date) -> None:
    for a in conn.execute("SELECT * FROM activity WHERE date = ? ORDER BY id", (day.isoformat(),)).fetchall():
        amount = from_cents(a["amount_cents"])
        if a["kind"].startswith("settlement"):
            lines = [dr(CASH, amount), cr(a["account"], amount)]
        else:
            lines = [dr(a["account"], amount), cr(CASH, amount)]
        post(conn, a["entity_id"], day, lines, a["kind"].replace("_", " "), "activity", a["ref"])


def _accrue_estimates(conn, cfg: AppConfig, day: date) -> None:
    for clinic in cfg.clinics:
        gross = from_cents(one(
            conn, "SELECT SUM(amount_cents) FROM activity WHERE clinic_id = ? AND date = ? AND kind LIKE 'settlement%'",
            (clinic.clinic_id, day.isoformat()),
        ))
        for fee in clinic.fees:
            intercompany.accrue(
                conn, clinic.clinic_id, fee.name, "estimate", day, fees.due_date(fee, day, cfg.calendar),
                cfg.party(clinic, fee.payer).id, cfg.party(clinic, fee.payee).id, fees.estimate(fee, gross),
                fee.expense_account, fee.revenue_account,
            )


def _pay_loans(conn, cfg: AppConfig, day: date, preparer: User, approver: User) -> None:
    for clinic in cfg.clinics:
        for loan in clinic.loans:
            for p in schedule(loan):
                if p.due == day and p.payment:
                    transfer_id = transfers.request(
                        conn, clinic.franchise.bank_account.id, cfg.franchisor.bank_account.id, p.payment, day,
                        "loan_payment", f"{loan.id} payment {p.n} of {loan.term_months}", preparer, p.interest,
                    )
                    transfers.approve(conn, transfer_id, approver)
                    transfers.execute(conn, transfer_id)
