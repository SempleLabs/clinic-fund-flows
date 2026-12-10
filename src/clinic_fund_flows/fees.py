"""Fee math: daily estimate, month-end actual, and the true-up between them."""

from datetime import date, timedelta
from decimal import Decimal

from .config import WEEKDAYS, Fee, SettlementCalendar
from .money import ZERO, Money, q
from .periods import month_of, next_month_start


def estimate(fee: Fee, day_gross: Decimal) -> Money:
    """Accrued each day on gross settlements. Flat fees accrue only at month-end."""
    return q(fee.rate * day_gross) if fee.rate is not None else ZERO


def actual(fee: Fee, month_net: Decimal) -> Money:
    """What the agreement says is owed for the month, rounded once on the month total."""
    return q(fee.rate * month_net) if fee.rate is not None else q(fee.amount)


def true_up(fee: Fee, month_net: Decimal, estimates: Decimal) -> Money:
    """Actual less estimates: picks up refunds and daily rounding. Flat fees have none."""
    return actual(fee, month_net) - estimates if fee.rate is not None else ZERO


def monthly_due_date(accrual_date: date, calendar: SettlementCalendar) -> date:
    return next_month_start(month_of(accrual_date)).replace(day=calendar.monthly_settlement_day)


def due_date(fee: Fee, accrual_date: date, calendar: SettlementCalendar) -> date:
    if fee.settle == "daily":
        return accrual_date
    if fee.settle == "weekly":
        target = WEEKDAYS.index(calendar.weekly_settlement_weekday)
        return accrual_date + timedelta(days=(target - accrual_date.weekday()) % 7)
    return monthly_due_date(accrual_date, calendar)
