"""Deferred revenue: cash taken for packages and memberships before the care is delivered.

Fees are charged on collections, so deferral never changes what the entities owe each other.
It only moves revenue into the month the care is delivered, through its own account.
"""

from calendar import monthrange
from datetime import date

from .config import AppConfig, Clinic, Package, Prepaid
from .db import one
from .ledger import DEFERRAL, DEFERRED_REVENUE, balance, cr, dr, post
from .money import ZERO, Money, q


def _months_later(day: date, months: int) -> date:
    years, month = divmod(day.month - 1 + months, 12)
    year, month = day.year + years, month + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def unearned(item: Prepaid, as_of: date) -> Money:
    """What was paid for care not yet delivered at the end of a day."""
    if as_of < item.sold:
        return ZERO
    if isinstance(item, Package):
        used = sum(n for month, n in item.visits_used.items() if month <= f"{as_of:%Y-%m}")
        return q(item.price * (item.visits - used) / item.visits)
    term = (_months_later(item.sold, item.months) - item.sold).days
    elapsed = (as_of - item.sold).days + 1  # the day of sale counts
    return q(item.price * max(term - elapsed, 0) / term)


def unearned_total(items: list[Prepaid], as_of: date) -> Money:
    return sum((unearned(i, as_of) for i in items), ZERO)


def sales(conn, cfg: AppConfig, clinic: Clinic, as_of: date) -> list[Prepaid]:
    """Prepaid sales made while these books have been open. Earlier ones have no cash here to defer."""
    opened = one(conn, "SELECT MIN(entry_date) FROM journal_entries WHERE source = 'opening'")
    if opened is None:
        return []
    return [p for p in cfg.prepaid if p.clinic == clinic.clinic_id and opened <= p.sold.isoformat() <= as_of.isoformat()]


def post_deferral(conn, cfg: AppConfig, clinic: Clinic, day: date) -> None:
    """Bring the liability to what is still owed in care. Posts nothing if it is already there."""
    pc = clinic.pc.id
    change = unearned_total(sales(conn, cfg, clinic, day), day) + balance(conn, pc, DEFERRED_REVENUE, day)
    if change > 0:
        lines = [dr(DEFERRAL, change), cr(DEFERRED_REVENUE, change)]
    elif change < 0:
        lines = [dr(DEFERRED_REVENUE, -change), cr(DEFERRAL, -change)]
    else:
        return
    post(conn, pc, day, lines, "Deferred revenue for prepaid care", "accrual", f"DEFERRAL-{day:%Y%m}")
