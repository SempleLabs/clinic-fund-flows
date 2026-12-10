"""Command line interface: python -m clinic_fund_flows <command>."""

import argparse
import sys
from datetime import date
from pathlib import Path

from . import daily, db, ledger, transfers
from .config import AppConfig, ConfigError, load_config
from .errors import ControlError
from .generator import generate
from .loans import schedule
from .money import ZERO, fmt, fmt_rate, from_cents
from .periods import month_end, month_of, month_start


class UsageError(Exception):
    """The command needs an earlier step, or an argument does not fit."""


def create_database(cfg: AppConfig, path: str | Path, month: str):
    """A fresh database with opening balances. Replaces any file already at the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    conn = db.connect(path)
    db.create_schema(conn, cfg)
    ledger.post_opening_balances(conn, cfg, month_start(month))
    return conn


def open_database(args):
    if not Path(args.db).is_file():
        raise UsageError(f"no database at {args.db}; run `python -m clinic_fund_flows init` first")
    return db.connect(args.db)


def cmd_init(args, cfg) -> int:
    create_database(cfg, args.db, args.month or cfg.simulation.month)
    print(f"Created {args.db} with opening balances for {len(cfg.entities)} entities, {args.month or cfg.simulation.month}")
    return 0


def cmd_generate(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    seed = cfg.simulation.seed if args.seed is None else args.seed
    if Path(args.db).is_file():
        conn = open_database(args)
    else:
        conn = create_database(cfg, args.db, month)
        print(f"Created {args.db} with opening balances")
    generate(conn, cfg, month, seed)
    print(f"Generated {month} with seed {seed}")
    rows = conn.execute(
        "SELECT clinic_id, SUM(CASE WHEN kind LIKE 'settlement%' THEN amount_cents END) AS gross,"
        " SUM(CASE WHEN kind = 'refund' THEN amount_cents END) AS refunds, COUNT(*) AS n"
        " FROM activity WHERE date LIKE ? GROUP BY clinic_id",
        (f"{month}-%",),
    )
    for r in rows:
        print(f"  {r['clinic_id']:<12} gross {fmt(from_cents(r['gross'])):>12}  refunds {fmt(from_cents(r['refunds'])):>10}  {r['n']} activity rows")
    return 0


def staff(cfg: AppConfig):
    """Who does what in the simulated runs: preparer, approver, reconciler."""
    return cfg.user("dlee"), cfg.user("mreyes"), cfg.user("spatel")


def open_or_generate(args, cfg, month: str):
    """The database, created and filled with the month's activity if that has not happened yet."""
    if Path(args.db).is_file():
        conn = open_database(args)
    else:
        conn = create_database(cfg, args.db, month)
        print(f"Created {args.db} with opening balances")
    if not db.one(conn, "SELECT COUNT(*) FROM activity WHERE date LIKE ?", (f"{month}-%",)):
        generate(conn, cfg, month, cfg.simulation.seed)
        print(f"Generated {month} with seed {cfg.simulation.seed}")
    return conn


def cmd_run_day(args, cfg) -> int:
    month = month_of(args.date)
    conn = open_or_generate(args, cfg, month)
    earlier = [d for d in daily.days_not_run(conn, month) if d < args.date]
    if earlier:
        print(f"Running {len(earlier)} earlier days of {month} first")
    for day in [*earlier, args.date]:
        daily.run_day(conn, cfg, day, *staff(cfg))

    print(f"\n{args.date:%A %Y-%m-%d}")
    rows = conn.execute("SELECT id FROM transfers WHERE value_date = ? ORDER BY id", (args.date.isoformat(),)).fetchall()
    for t in (transfers.get(conn, r["id"]) for r in rows):
        print(f"  TRF-{t['id']:<4} {t['from_entity']:>14} -> {t['to_entity']:<14} {fmt(from_cents(t['amount_cents'])):>12}"
              f"  {t['status']}, prepared {t['prepared_by']}, approved {t['approved_by'] or 'nobody'}")
    if not rows:
        print("  no transfers")
    print("  Closing cash")
    for e in cfg.entities:
        print(f"    {e.id:<14} {fmt(ledger.balance(conn, e.id, ledger.CASH, args.date)):>14}")
    return 0


def cmd_trial_balance(args, cfg) -> int:
    conn = open_database(args)
    as_of = args.as_of or month_end(cfg.simulation.month)
    for e in [cfg.entity(args.entity)] if args.entity else cfg.entities:
        rows = ledger.trial_balance(conn, e.id, as_of)
        print(f"{e.id}  {e.legal_name}  as of {as_of}")
        for code, name, amount in rows:
            print(f"  {code}  {name:<38} {fmt(amount):>16}")
        print(f"        {'Total (debits less credits)':<38} {fmt(sum((r[2] for r in rows), ZERO)):>16}\n")
    return 0


def cmd_validate(args, cfg) -> int:
    print(f"{len(cfg.clinics)} clinics, {len(cfg.entities)} entities, {len(cfg.users)} users. Config is valid.\n")
    for c in cfg.clinics:
        print(f"{c.clinic_id}  {c.name}, {c.state}")
        for e in (c.pc, c.franchise):
            print(f"  {e.id:<14} {e.legal_name}  (bank {e.bank_account.id}, opening {fmt(e.bank_account.opening_balance)})")
        for f in c.fees:
            terms = fmt_rate(f.rate) + " of net collections" if f.rate is not None else fmt(f.amount) + " a month"
            print(f"  {f.name:<22} {f.payer + ' -> ' + f.payee:<24} {terms:<26} settles {f.settle}")
        for loan in c.loans:
            print(f"  {loan.id:<22} {loan.kind}, {fmt(loan.principal)} at {fmt_rate(loan.annual_rate)}, {loan.term_months} months")
        print()
    f = cfg.franchisor
    print(f"{f.id}  {f.legal_name}  (bank {f.bank_account.id}, opening {fmt(f.bank_account.opening_balance)})\n")
    for u in cfg.users.values():
        print(f"{u.id:<8} {u.name}, {u.title}: {', '.join(sorted(u.roles))}")
    return 0


def cmd_loan_schedule(args, cfg) -> int:
    clinic = cfg.clinic(args.clinic)
    if not clinic.loans:
        print(f"{clinic.clinic_id} has no loans or advances")
    for loan in clinic.loans:
        print(f"{loan.id}  {loan.kind}, {fmt(loan.principal)} at {fmt_rate(loan.annual_rate)}, {loan.term_months} months")
        print(f"  {'#':>3}  {'Due':<10} {'Payment':>12} {'Interest':>12} {'Principal':>12} {'Balance':>14}")
        for p in schedule(loan):
            print(f"  {p.n:>3}  {p.due} {fmt(p.payment):>12} {fmt(p.interest):>12} {fmt(p.principal):>12} {fmt(p.balance):>14}")
    return 0


def month_arg(text: str) -> str:
    month_start(text)  # raises ValueError, which argparse reports
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="clinic_fund_flows", description=__doc__)
    parser.add_argument("--config", default="config", help="config directory (default: config)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="load the config and print what it says")
    p.set_defaults(func=cmd_validate)
    p = sub.add_parser("loan-schedule", help="print a clinic's loan and advance schedules")
    p.add_argument("--clinic", required=True)
    p.set_defaults(func=cmd_loan_schedule)

    def add(name, func, help_text):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--db", default="out/demo.db", help="database file (default: out/demo.db)")
        p.set_defaults(func=func)
        return p

    p = add("init", cmd_init, "create a fresh database with opening balances")
    p.add_argument("--month", type=month_arg)
    p = add("generate", cmd_generate, "generate a month of synthetic activity and bank lines")
    p.add_argument("--seed", type=int)
    p.add_argument("--month", type=month_arg)
    p = add("run-day", cmd_run_day, "run one day's cycle (and any earlier days not run yet)")
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p = add("trial-balance", cmd_trial_balance, "print each entity's trial balance")
    p.add_argument("--entity")
    p.add_argument("--as-of", type=date.fromisoformat)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, load_config(args.config))
    except (ConfigError, ControlError, UsageError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
