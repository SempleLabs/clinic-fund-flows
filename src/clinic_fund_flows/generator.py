"""Seeded synthetic activity, plus what the bank reports for it.

`activity` is what the practice system and payables feed say happened. `bank_lines` is
what the bank says happened. They are separate records that share a ref, which is what
gives the bank reconciliation something real to do.
"""

from datetime import date
from decimal import Decimal
from random import Random

from .config import WEEKDAYS, AmountMismatch, AppConfig, BankOnly, Entity
from .db import add_bank_line, one, transaction
from .errors import InvalidTransitionError
from .ledger import REFUNDS, REVENUE
from .money import Money, q, to_cents
from .periods import days_in, month_end, month_start

CARD_SHARE = Decimal("0.80")
REFUND_DAYS_PCT = 30
MERCHANT_FEE_RATE = Decimal("0.029")
PAYROLL_DAYS = (13, 27)
SUPPLIES_WEEKDAY = "wednesday"
MARKETING_WEEKDAY = "monday"

# Expense size as a multiple of the clinic's average daily gross, so any clinic scales.
CLINICAL_PAYROLL = Decimal("4.0")  # each of two runs a month
MEDICAL_SUPPLIES = Decimal("0.11")
RENT = Decimal("1.2")
STAFF_PAYROLL = Decimal("4.5")  # each of two runs a month
LOCAL_MARKETING = Decimal("0.25")


def _between(rng: Random, low: str, high: str) -> Decimal:
    """A uniform draw in steps of 0.0001, as an exact Decimal."""
    return Decimal(rng.randint(int(Decimal(low) * 10000), int(Decimal(high) * 10000))) / 10000


def record(conn, clinic_id: str, entity: Entity, day: date, kind: str, account: str, amount: Money,
           label: str) -> str:
    """Write one activity row and the matching bank line. Returns the shared ref."""
    ref = f"{entity.id}-{day:%Y%m%d}-{label}"
    cents = to_cents(amount)
    conn.execute(
        "INSERT INTO activity (clinic_id, entity_id, date, kind, account, amount_cents, ref) VALUES (?,?,?,?,?,?,?)",
        (clinic_id, entity.id, day.isoformat(), kind, account, cents, ref),
    )
    signed = cents if kind.startswith("settlement") else -cents
    add_bank_line(conn, entity.bank_account.id, day, signed, label.replace("-", " ").capitalize(), ref)
    return ref


def generate(conn, cfg: AppConfig, month: str, seed: int) -> None:
    """One month of activity for every clinic. The same seed always gives the same rows."""
    span = (month_start(month).isoformat(), month_end(month).isoformat())
    if one(conn, "SELECT COUNT(*) FROM activity WHERE date BETWEEN ? AND ?", span):
        raise InvalidTransitionError(f"activity for {month} has already been generated")

    rng = Random(seed)
    with transaction(conn):
        for clinic in cfg.clinics:
            level = cfg.simulation.daily_gross.get(clinic.clinic_id, cfg.simulation.default_daily_gross)
            for day in days_in(month):
                if day >= clinic.open_date:
                    _clinic_day(conn, cfg, rng, clinic, level, day)
        _inject(conn, cfg, month)


def _clinic_day(conn, cfg, rng, clinic, level, day) -> None:
    weekday = WEEKDAYS[day.weekday()]

    def pay(entity, account, amount, label):
        record(conn, clinic.clinic_id, entity, day, "expense", account, q(amount), label)

    def around(multiple):
        return level * multiple * _between(rng, "0.95", "1.05")

    if weekday not in cfg.simulation.closed_weekdays:
        gross = q(level * _between(rng, "0.80", "1.20"))
        card = q(gross * CARD_SHARE)
        record(conn, clinic.clinic_id, clinic.pc, day, "settlement_card", REVENUE, card, "card-settlement")
        record(conn, clinic.clinic_id, clinic.pc, day, "settlement_ach", REVENUE, gross - card, "ach-settlement")
        if rng.randint(1, 100) <= REFUND_DAYS_PCT:
            refund = q(gross * _between(rng, "0.03", "0.08"))
            record(conn, clinic.clinic_id, clinic.pc, day, "refund", REFUNDS, refund, "patient-refund")
        pay(clinic.pc, "6220", card * MERCHANT_FEE_RATE, "merchant-fees")

    if day.day == 1:
        pay(clinic.franchise, "6300", level * RENT, "rent")
    if day.day in PAYROLL_DAYS:
        pay(clinic.pc, "6200", around(CLINICAL_PAYROLL), "clinical-payroll")
        pay(clinic.franchise, "6310", around(STAFF_PAYROLL), "staff-payroll")
    if weekday == SUPPLIES_WEEKDAY:
        pay(clinic.pc, "6210", around(MEDICAL_SUPPLIES), "medical-supplies")
    if weekday == MARKETING_WEEKDAY:
        pay(clinic.franchise, "6320", around(LOCAL_MARKETING), "local-marketing")


def _inject(conn, cfg: AppConfig, month: str) -> None:
    """Plant the exceptions from simulation.yaml that fall in this month.

    leave_pending is not handled here: intercompany.settle leaves that transfer unapproved.
    """
    for item in cfg.simulation.injected_exceptions:
        if f"{item.date:%Y-%m}" != month:
            continue
        if isinstance(item, BankOnly):
            ref = f"{item.bank_account}-{item.date:%Y%m%d}-bank-charge"
            add_bank_line(conn, item.bank_account, item.date, -to_cents(item.amount), item.description, ref)
        elif isinstance(item, AmountMismatch):
            ref = one(
                conn, "SELECT ref FROM activity WHERE entity_id = ? AND account = ? AND date = ? AND kind = 'expense'",
                (item.entity, item.account, item.date.isoformat()),
            )
            if ref is None:
                raise InvalidTransitionError(
                    f"simulation.yaml: {item.entity} has no {item.account} expense on {item.date} to change"
                )
            conn.execute("UPDATE activity SET amount_cents = ? WHERE ref = ?", (to_cents(item.ledger_amount), ref))
            conn.execute("UPDATE bank_lines SET amount_cents = ? WHERE ref = ?", (-to_cents(item.bank_amount), ref))
