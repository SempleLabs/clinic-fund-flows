"""Month-end: flat fees, the estimate-to-actual true-up, the reserve adjustment and deferred revenue."""

from dataclasses import dataclass

from . import deferrals, fees
from .config import AppConfig, Clinic, Fee
from .daily import days_not_run
from .db import one, transaction
from .errors import InvalidTransitionError
from .intercompany import accrue
from .ledger import REFUNDS, RESERVE_DEPOSIT, RESERVES_HELD, REVENUE, balance, movement
from .money import ZERO, Money, from_cents, q
from .periods import month_end, month_start


@dataclass(frozen=True)
class Collections:
    gross: Money
    refunds: Money

    @property
    def net(self) -> Money:
        return self.gross - self.refunds


def collections(conn, clinic: Clinic, month: str) -> Collections:
    """The month's collections, read back from the practice entity's ledger."""
    span = month_start(month), month_end(month)
    return Collections(-movement(conn, clinic.pc.id, REVENUE, *span), movement(conn, clinic.pc.id, REFUNDS, *span))


def fee_owed(clinic: Clinic, fee: Fee, month: str, net: Money) -> Money:
    """What the agreement says this clinic owes for the month. Nothing before it opens."""
    return ZERO if clinic.open_date > month_end(month) else fees.actual(fee, net)


def required_reserve(clinic: Clinic, net: Money) -> Money:
    return q(clinic.reserve.pct_of_net_collections * net)


def accrued(conn, clinic: Clinic, name: str, month: str, kind: str) -> Money:
    """Sum of one kind of accrual for a fee (or the reserve) in the month."""
    return from_cents(one(
        conn, "SELECT SUM(amount_cents) FROM accruals WHERE clinic_id = ? AND fee_name = ? AND kind = ?"
        " AND accrual_date LIKE ?", (clinic.clinic_id, name, kind, f"{month}-%"),
    ))


def has_run(conn, month: str) -> bool:
    return one(conn, "SELECT 1 FROM periods WHERE month = ?", (month,)) is not None


def run_month_end(conn, cfg: AppConfig, month: str) -> bool:
    """Post the month-end accruals. Returns False, posting nothing, if they are already posted."""
    if has_run(conn, month):
        return False
    missing = days_not_run(conn, month)
    if missing:
        raise InvalidTransitionError(f"{len(missing)} days of {month} have not been run, starting with {missing[0]}")

    day = month_end(month)
    monthly = fees.monthly_due_date(day, cfg.calendar)
    with transaction(conn):
        conn.execute("INSERT INTO periods (month, status) VALUES (?, 'OPEN')", (month,))
        for clinic in cfg.clinics:
            net = collections(conn, clinic, month).net
            for fee in clinic.fees:
                owed = fee_owed(clinic, fee, month, net)
                if fee.basis == "flat_monthly":
                    kind, amount, due = "flat", owed, fees.due_date(fee, day, cfg.calendar)
                else:
                    kind, amount, due = "true_up", owed - accrued(conn, clinic, fee.name, month, "estimate"), monthly
                accrue(conn, clinic.clinic_id, fee.name, kind, day, due, cfg.party(clinic, fee.payer).id,
                       cfg.party(clinic, fee.payee).id, amount, fee.expense_account, fee.revenue_account)

            fe, fr = clinic.franchise.id, cfg.franchisor.id
            adjustment = required_reserve(clinic, net) - balance(conn, fe, RESERVE_DEPOSIT, day)
            accrue(conn, clinic.clinic_id, "reserve", "reserve", day, monthly, fe, fr, adjustment,
                   RESERVE_DEPOSIT, RESERVES_HELD)
            deferrals.post_deferral(conn, cfg, clinic, day)
    return True
