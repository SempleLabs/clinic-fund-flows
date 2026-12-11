"""Loads a month from CSV files: the bank's statement, the payment processor's report and paid bills.

This replaces the generator, and nothing after it changes. Column names come from
config/file_formats.yaml. A file with any problem is refused whole, with the line number.
Transfers between the entities are still made by this model, so a bank file leaves them out.
"""

import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import AppConfig
from .db import add_bank_line, one, transaction
from .errors import ImportFileError, InvalidTransitionError
from .ledger import REFUNDS, REVENUE
from .money import ZERO, Money, from_cents, q, to_cents
from .periods import month_end, month_of, month_start


def _amount(text: str, where: str) -> Money:
    """Reads 1,234.50, $1,234.50 and (1,234.50)."""
    raw = text.strip().replace("$", "").replace(",", "")
    if raw.startswith("(") and raw.endswith(")"):
        raw = "-" + raw[1:-1]
    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or value != q(value):
        raise ImportFileError(f"{where}: {text!r} is not an amount in dollars and cents")
    return q(value)


def _rows(folder: Path, spec, month: str):
    """Yield (where, date, values by our own field names) for each line of a file."""
    path = folder / spec.file
    if not path.is_file():
        raise ImportFileError(f"missing file {path}")
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in spec.columns.values() if c not in (reader.fieldnames or [])]
        if missing:
            raise ImportFileError(f"{spec.file}: no column named {', '.join(missing)}; see config/file_formats.yaml")
        for row in reader:
            where = f"{spec.file} line {reader.line_num}"
            values = {ours: (row[theirs] or "").strip() for ours, theirs in spec.columns.items()}
            try:
                day = datetime.strptime(values["date"], spec.date_format).date()
            except ValueError:
                raise ImportFileError(f"{where}: {values['date']!r} is not a date like {spec.date_format}") from None
            if month_of(day) != month:
                raise ImportFileError(f"{where}: {day} is not in {month}")
            yield where, day, values


def _known(value: str, choices, what: str, where: str):
    if value not in choices:
        raise ImportFileError(f"{where}: unknown {what} {value!r}")
    return value


def import_month(conn, cfg: AppConfig, month: str, folder: str | Path) -> dict[str, tuple[int, Money]]:
    """Load all three files, or none of them. Returns line count and net total for each."""
    folder, formats = Path(folder), cfg.file_formats
    span = (month_start(month).isoformat(), month_end(month).isoformat())
    if one(conn, "SELECT COUNT(*) FROM activity WHERE date BETWEEN ? AND ?", span):
        raise InvalidTransitionError(f"activity for {month} has already been loaded")

    clinics = {c.clinic_id: c for c in cfg.clinics}
    owner = {e.id: c.clinic_id for c in cfg.clinics for e in (c.pc, c.franchise)}
    accounts = {e.bank_account.id for e in cfg.entities}
    expenses = {a.code for a in cfg.accounts.values() if a.type == "expense"}
    totals: dict[str, tuple[int, Money]] = {}
    seen: dict[str, str] = {}

    def count(name: str, amount: Money) -> None:
        n, total = totals.get(name, (0, ZERO))
        totals[name] = n + 1, total + amount

    def first_time(ref: str, where: str) -> None:
        if not ref:
            raise ImportFileError(f"{where}: no reference")
        if ref in seen:
            raise ImportFileError(f"{where}: reference {ref} was already used on {seen[ref]}")
        seen[ref] = where

    def add_activity(clinic_id: str, entity_id: str, day: date, kind: str, account: str, amount: Money, ref: str) -> None:
        conn.execute(
            "INSERT INTO activity (clinic_id, entity_id, date, kind, account, amount_cents, ref) VALUES (?,?,?,?,?,?,?)",
            (clinic_id, entity_id, day.isoformat(), kind, account, to_cents(amount), ref),
        )

    with transaction(conn):
        for where, day, v in _rows(folder, formats.payments, month):
            clinic = clinics[_known(v["clinic"], clinics, "clinic", where)]
            kind = formats.payments.types[_known(v["type"], formats.payments.types, "payment type", where)]
            amount = abs(_amount(v["amount"], where))  # some processors show refunds as negatives
            first_time(v["ref"], where)
            add_activity(clinic.clinic_id, clinic.pc.id, day, kind, REFUNDS if kind == "refund" else REVENUE, amount, v["ref"])
            count("payment", -amount if kind == "refund" else amount)

        for where, day, v in _rows(folder, formats.bills, month):
            entity_id = _known(v["entity"], owner, "company", where)
            account = _known(v["account"], expenses, "expense account", where)
            amount = _amount(v["amount"], where)
            if amount <= 0:
                raise ImportFileError(f"{where}: a paid bill must be more than zero")
            first_time(v["ref"], where)
            add_activity(owner[entity_id], entity_id, day, "expense", account, amount, v["ref"])
            count("bill", -amount)

        for where, day, v in _rows(folder, formats.bank, month):
            account = _known(v["account"], accounts, "bank account", where)
            if "amount" in v:
                amount = _amount(v["amount"], where)
            elif bool(v["debit"]) == bool(v["credit"]):
                raise ImportFileError(f"{where}: needs a debit or a credit, not both")
            else:
                amount = _amount(v["credit"], where) if v["credit"] else -_amount(v["debit"], where)
            add_bank_line(conn, account, day, to_cents(amount), v["description"], v["ref"] or None)
            count("bank", amount)
    return totals


def export_month(conn, cfg: AppConfig, month: str, folder: str | Path) -> list[Path]:
    """Write a generated month as the same three files, to use as samples."""
    folder, formats = Path(folder), cfg.file_formats
    folder.mkdir(parents=True, exist_ok=True)
    like = (f"{month}-%",)
    kinds = {ours: theirs for theirs, ours in formats.payments.types.items()}

    def dollars(cents: int) -> str:
        return f"{from_cents(cents):.2f}"

    def save(spec, rows: list[dict]) -> Path:
        path = folder / spec.file
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(spec.columns.values())
            for row in rows:
                row["date"] = date.fromisoformat(row["date"]).strftime(spec.date_format)
                writer.writerow(row[ours] for ours in spec.columns)
        return path

    activity = conn.execute("SELECT * FROM activity WHERE date LIKE ? ORDER BY id", like).fetchall()
    bank = conn.execute(
        "SELECT * FROM bank_lines WHERE date LIKE ? AND ref NOT LIKE 'TRF-%' AND ref != 'OPENING' ORDER BY id", like
    ).fetchall()
    return [
        save(formats.payments, [
            {"clinic": a["clinic_id"], "date": a["date"], "type": kinds[a["kind"]], "ref": a["ref"],
             "amount": dollars(-a["amount_cents"] if a["kind"] == "refund" else a["amount_cents"])}
            for a in activity if a["kind"] != "expense"]),
        save(formats.bills, [
            {"entity": a["entity_id"], "date": a["date"], "account": a["account"], "amount": dollars(a["amount_cents"]), "ref": a["ref"]}
            for a in activity if a["kind"] == "expense"]),
        save(formats.bank, [
            {"account": b["bank_account_id"], "date": b["date"], "description": b["description"], "ref": b["ref"],
             "amount": dollars(b["amount_cents"]), "debit": dollars(-b["amount_cents"]) if b["amount_cents"] < 0 else "",
             "credit": dollars(b["amount_cents"]) if b["amount_cents"] > 0 else ""}
            for b in bank]),
    ]
