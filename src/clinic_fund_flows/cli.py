"""Command line interface: python -m clinic_fund_flows <command>."""

import argparse
import sys

from .config import ConfigError, load_config
from .errors import ControlError
from .money import fmt, fmt_rate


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="clinic_fund_flows", description=__doc__)
    parser.add_argument("--config", default="config", help="config directory (default: config)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="load the config and print what it says")
    p.set_defaults(func=cmd_validate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, load_config(args.config))
    except (ConfigError, ControlError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
