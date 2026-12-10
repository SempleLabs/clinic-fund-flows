"""Loan and advance schedules. One mechanism covers both."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .config import Loan
from .money import ZERO, Money, q
from .periods import month_end, month_of, next_month_start


@dataclass(frozen=True)
class Payment:
    n: int
    due: date
    payment: Money
    interest: Money
    principal: Money
    balance: Money


def schedule(loan: Loan) -> list[Payment]:
    """Level payments on the last day of each month. The final payment clears the balance."""
    r = loan.annual_rate / 12
    n = loan.term_months
    level = q(loan.principal * r / (1 - (1 + r) ** -n)) if r else q(loan.principal / n)

    payments, balance, month = [], loan.principal, month_of(loan.first_payment)
    for i in range(1, n + 1):
        interest = q(balance * r)
        principal = balance if i == n else level - interest
        balance -= principal
        payments.append(Payment(i, month_end(month), principal + interest, interest, principal, balance))
        month = month_of(next_month_start(month))
    return payments


def balance_as_of(loan: Loan, day: date) -> Money:
    """Principal outstanding after every payment due on or before the day."""
    balance = loan.principal
    for p in schedule(loan):
        if p.due > day:
            break
        balance = p.balance
    return balance


def total_balance(loans: list[Loan], day: date) -> Decimal:
    return sum((balance_as_of(loan, day) for loan in loans), ZERO)
