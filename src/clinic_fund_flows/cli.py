"""Command line interface: python -m clinic_fund_flows <command>."""

import argparse
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import close, daily, db, files, intercompany, launch, ledger, transfers
from .ai_explainer import explain
from .bankrec import open_exceptions, reconcile
from .config import ConfigError, load_config
from .demo import run_demo
from .errors import CloseBlockedError, ControlError
from .generator import generate
from .loans import schedule
from .monthend import run_month_end
from .money import ZERO, fmt, fmt_rate, from_cents
from .periods import month_end, month_of, month_start
from .reporting import write_report
from .statements import write_statements


class UsageError(Exception):
    """The command needs an earlier step, or an argument does not fit."""


def open_database(args):
    if not Path(args.db).is_file():
        raise UsageError(f"no database at {args.db}; run `python -m clinic_fund_flows init` first")
    return db.connect(args.db)


def cmd_init(args, cfg) -> int:
    ledger.create_books(args.db, cfg, args.month or cfg.simulation.month)
    print(f"Created {args.db} with opening balances for {len(cfg.entities)} entities, {args.month or cfg.simulation.month}")
    return 0


def cmd_generate(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    seed = cfg.simulation.seed if args.seed is None else args.seed
    if Path(args.db).is_file():
        conn = open_database(args)
    else:
        conn = ledger.create_books(args.db, cfg, month)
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


def cmd_import_files(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    if Path(args.db).is_file():
        conn = open_database(args)
    else:
        conn = ledger.create_books(args.db, cfg, month)
        print(f"Created {args.db} with opening balances")
    print(f"Loaded {month} from {args.source}")
    for name, (lines, total) in files.import_month(conn, cfg, month, args.source).items():
        print(f"  {name:<9} {lines:>4} lines  net {fmt(total):>14}")
    return 0


def cmd_export_files(args, cfg) -> int:
    for path in files.export_month(open_database(args), cfg, args.month or cfg.simulation.month, args.out):
        print(path)
    return 0


def open_or_generate(args, cfg, month: str):
    """The database, created and filled with the month's activity if that has not happened yet."""
    if Path(args.db).is_file():
        conn = open_database(args)
    else:
        conn = ledger.create_books(args.db, cfg, month)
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
        daily.run_day(conn, cfg, day, *daily.staff(cfg))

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


def cmd_run_month(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    conn = open_or_generate(args, cfg, month)
    todo = len(daily.days_not_run(conn, month))
    daily.run_month(conn, cfg, month, *daily.staff(cfg))
    print(f"Ran {todo} days of {month}")
    span = (month_start(month).isoformat(), month_end(month).isoformat())
    for status, n in conn.execute(
        "SELECT status, COUNT(*) FROM transfers WHERE value_date BETWEEN ? AND ? GROUP BY status ORDER BY status", span
    ):
        print(f"  {n:>4} transfers {status}")
    for status, n in conn.execute(
        "SELECT status, COUNT(*) FROM reconciliations WHERE rec_date BETWEEN ? AND ? GROUP BY status ORDER BY status DESC", span
    ):
        print(f"  {n:>4} bank reconciliations {status}")
    for x in open_exceptions(conn, month_end(month)):
        print(f"  open: {describe_exception(x)}")
    return 0


def describe_exception(x) -> str:
    return (f"{x['bank_account_id']} {x['kind']} {x['item_date']}: bank {fmt(from_cents(x['bank_cents']))},"
            f" ledger {fmt(from_cents(x['ledger_cents']))}")


def cmd_reconcile(args, cfg) -> int:
    conn = open_database(args)
    if args.account not in {e.bank_account.id for e in cfg.entities}:
        raise UsageError(f"unknown bank account {args.account!r}")
    result = reconcile(conn, args.account, args.date, cfg.user(args.user))
    print(f"{args.account} on {args.date}: {result.status}")
    print(f"  Bank balance {fmt(result.bank_balance):>16}\n  Book balance {fmt(result.book_balance):>16}")
    for x in result.exceptions:
        print(f"  {x.kind}: {x.ref or 'no ref'} ({x.item_date}) bank {fmt(x.bank)}, ledger {fmt(x.ledger)}")
    return 0


def cmd_intercompany(args, cfg) -> int:
    conn = open_database(args)
    as_of = args.as_of or month_end(cfg.simulation.month)
    print(f"Intercompany balances as of {as_of}. Positive is due from the other entity, (negative) is due to it.\n")
    print(f"{'Entity':<14} {'Acct':<5} {'Balance':>14}   {'Entity':<14} {'Acct':<5} {'Balance':>14}   {'Net':>8}")
    for p in intercompany.balances(conn, as_of):
        print(f"{p.entity_a:<14} {p.account_a:<5} {fmt(p.balance_a):>14}   {p.entity_b:<14} {p.account_b:<5}"
              f" {fmt(p.balance_b):>14}   {fmt(p.difference):>8}")
    due: dict[tuple, Decimal] = {}
    for a in intercompany.aging(conn, as_of):
        key = (a["due_date"], a["payer_entity_id"], a["payee_entity_id"])
        due[key] = due.get(key, ZERO) + from_cents(a["amount_cents"])
    print("\nUnsettled accruals by due date")
    for (when, payer, payee), amount in sorted(due.items()):
        late = "  PAST DUE" if when <= as_of.isoformat() else ""
        print(f"  {when}  {payer:>14} -> {payee:<14} {fmt(amount):>14}{late}")
    return 0


def cmd_settle(args, cfg) -> int:
    conn = open_database(args)
    preparer, approver, _ = daily.staff(cfg)
    for t in (transfers.get(conn, i) for i in intercompany.settle(conn, cfg, args.date, preparer, approver)):
        print(f"TRF-{t['id']:<4} {t['from_entity']:>14} -> {t['to_entity']:<14} {fmt(from_cents(t['amount_cents'])):>12}  {t['status']}")
    still = [p for p in intercompany.balances(conn, args.date) if p.account_a == ledger.INTERCOMPANY and (p.balance_a or p.balance_b)]
    print(f"{len(still)} intercompany pairs still have a balance" if still else "All intercompany balances are 0.00")
    return 0


def cmd_month_end(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    posted = run_month_end(open_database(args), cfg, month)
    print(f"Posted flat fees, true-ups, reserve adjustments and deferred revenue for {month}" if posted else f"Month-end for {month} was already posted; nothing to do")
    return 0


def cmd_statements(args, cfg) -> int:
    for path in write_statements(open_database(args), cfg, args.month or cfg.simulation.month, args.out):
        print(path)
    return 0


def cmd_report(args, cfg) -> int:
    for path in write_report(open_database(args), cfg, args.month or cfg.simulation.month, args.out):
        print(path)
    return 0


def cmd_launch_check(args, cfg) -> int:
    clinic = cfg.clinic(args.clinic)
    checks = launch.run_launch_checks(cfg, clinic)
    for c in checks:
        print(f"{'PASS' if c.passed else 'FAIL'}  {c.name}: {c.detail}")
    print(f"\n{len(cfg.launch_steps)} steps for people are in {launch.write_checklist(cfg, clinic, checks, args.out)}")
    return 0 if all(c.passed for c in checks) else 1


def cmd_close(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    conn = open_database(args)
    results = close.run_checks(conn, cfg, month)
    print(close.format_checks(results))
    try:
        close.close_period(conn, cfg, month, cfg.user(args.user))
    except CloseBlockedError as exc:
        print(f"CLOSE BLOCKED: {len(exc.failed)} of {len(results)} checks failed")
        return 1
    print(f"PERIOD {month} CLOSED")
    return 0


def cmd_explain(args, cfg) -> int:
    month = args.month or cfg.simulation.month
    conn = open_database(args)
    explain(close.run_checks(conn, cfg, month), open_exceptions(conn, month_end(month)), args.out)
    return 0


def cmd_demo(args, cfg) -> int:
    seed = cfg.simulation.seed if args.seed is None else args.seed
    return run_demo(cfg, args.month or cfg.simulation.month, seed, args.out, args.from_files)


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

    p = sub.add_parser("launch-check", help="check a new clinic's setup and write its launch checklist (exit 1 if not ready)")
    p.add_argument("--clinic", required=True)
    p.add_argument("--out", default="out")
    p.set_defaults(func=cmd_launch_check)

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
    p = add("import-files", cmd_import_files, "load a month from bank, payment and bill CSV files instead of generating it")
    p.add_argument("--from", dest="source", required=True, help="folder holding the three files")
    p.add_argument("--month", type=month_arg)
    p = add("export-files", cmd_export_files, "write a generated month as the same CSV files")
    p.add_argument("--month", type=month_arg)
    p.add_argument("--out", default="out/files")
    p = add("run-day", cmd_run_day, "run one day's cycle (and any earlier days not run yet)")
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p = add("run-month", cmd_run_month, "run every day of the month not run yet")
    p.add_argument("--month", type=month_arg)
    p = add("reconcile", cmd_reconcile, "reconcile one bank account as of a date")
    p.add_argument("--account", required=True)
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p.add_argument("--user", required=True, help="who is reconciling, for example spatel")
    p = add("intercompany", cmd_intercompany, "show both sides of every intercompany balance")
    p.add_argument("--as-of", type=date.fromisoformat)
    p = add("settle", cmd_settle, "settle every accrual due on or before a date")
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p = add("month-end", cmd_month_end, "post flat fees, true-ups, reserve adjustments and deferred revenue")
    p.add_argument("--month", type=month_arg)
    p = add("statements", cmd_statements, "write a Markdown and PDF statement for every clinic")
    p.add_argument("--month", type=month_arg)
    p.add_argument("--out", default="out/statements")
    p = add("report", cmd_report, "write the month-end leadership report as Markdown and PDF")
    p.add_argument("--month", type=month_arg)
    p.add_argument("--out", default="out/reports")
    p = add("close", cmd_close, "run the close checks, and lock the month if all pass (exit 1 if blocked)")
    p.add_argument("--month", type=month_arg)
    p.add_argument("--user", default="mreyes", help="who is closing (default: mreyes)")
    p = add("trial-balance", cmd_trial_balance, "print each entity's trial balance")
    p.add_argument("--entity")
    p.add_argument("--as-of", type=date.fromisoformat)
    p = add("explain", cmd_explain, "optional: have Claude draft a note on what is blocking the close")
    p.add_argument("--month", type=month_arg)
    p.add_argument("--out", default="out/close-narrative.md")

    p = sub.add_parser("demo", help="run the whole month end to end in a fresh database")
    p.add_argument("--seed", type=int)
    p.add_argument("--month", type=month_arg)
    p.add_argument("--out", default="out")
    p.add_argument("--from-files", help="load this folder of CSV files instead of generating the month")
    p.set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, load_config(args.config))
    except (ConfigError, ControlError, UsageError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
