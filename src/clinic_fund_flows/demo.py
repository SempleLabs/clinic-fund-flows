"""One scripted month, end to end: run it, break it, fix it, close it."""

from pathlib import Path

from . import bankrec, daily, db, intercompany, ledger, transfers
from .ai_explainer import explain
from .close import close_period, format_checks, run_checks
from .config import AppConfig
from .errors import CloseBlockedError, ControlError
from .fees import monthly_due_date
from .files import import_month
from .generator import generate
from .ledger import cr, dr
from .money import ZERO, fmt, from_cents
from .monthend import run_month_end
from .periods import month_end, month_name, month_start
from .reporting import write_report
from .statements import write_statements

PAD = " " * 18


def _step(n: int, title: str, text: str) -> None:
    print(f"[{n}/9] {title:<11} {text}")


def run_demo(cfg: AppConfig, month: str, seed: int, out_dir: str | Path,
             files: str | Path | None = None) -> int:
    out, end = Path(out_dir), month_end(month)
    preparer, approver, reconciler = daily.staff(cfg)

    states = ", ".join(c.state for c in cfg.clinics)
    _step(1, "Config", f"{len(cfg.clinics)} clinics ({states}) · {len(cfg.entities)} entities · "
                       f"{len(cfg.entities)} bank accounts · {len(cfg.users)} users")
    conn = ledger.create_books(out / "demo.db", cfg, month)

    if files:
        loaded = import_month(conn, cfg, month, files)
        _step(2, "Load files", f"{month_name(month)} · " + " · ".join(f"{n} {name} lines" for name, (n, _) in loaded.items()))
    else:
        generate(conn, cfg, month, seed)
        planted = sum(f"{x.date:%Y-%m}" == month for x in cfg.simulation.injected_exceptions)
        _step(2, "Generate", f"{month_name(month)}, seed {seed} · {planted} exceptions injected on purpose")

    daily.run_month(conn, cfg, month, preparer, approver, reconciler)
    _print_daily_totals(conn, cfg, month, preparer, approver, reconciler)
    _show_refusals(conn, cfg, end, preparer, approver)

    run_month_end(conn, cfg, month)
    _step(5, "Month-end", f"flat fees, true-ups, reserves and deferred revenue posted for {len(cfg.clinics)} clinics")

    _step(6, "Close", f"{month}, attempt 1")
    first, exceptions = run_checks(conn, cfg, month), bankrec.open_exceptions(conn, end)
    print(format_checks(first, "      "))
    try:
        close_period(conn, cfg, month, approver)
        print(f"      PERIOD {month} CLOSED")
    except CloseBlockedError as exc:
        print(f"      CLOSE BLOCKED: {len(exc.failed)} of {len(first)} checks failed")
        _resolve(conn, cfg, month)
        _step(8, "Close", f"{month}, attempt 2")
        second = close_period(conn, cfg, month, approver)  # raises if anything is still wrong
        print(f"      C01-{second[-1].id}  {'PASS':<7} {len(second)} of {len(second)}")
        print(f"      PERIOD {month} CLOSED")

    written = write_statements(conn, cfg, month, out / "statements")
    _step(9, "Outputs", f"{len(written)} statement files (Markdown and PDF) in {out / 'statements' / month}/")
    print(f"{PAD}leadership report in {write_report(conn, cfg, month, out / 'reports')[0].parent}/")
    settlement = monthly_due_date(end, cfg.calendar)
    moved = intercompany.settle(conn, cfg, settlement, preparer, approver)
    unsettled = [p for p in intercompany.balances(conn, settlement)
                 if p.account_a == ledger.INTERCOMPANY and (p.balance_a or p.balance_b)]
    result = f"{len(unsettled)} pairs still have a balance" if unsettled else "all intercompany balances 0.00"
    print(f"{PAD}settlement {settlement}: {len(moved)} transfers · {result}")
    print(PAD, end="")
    explain(first, exceptions, out / "close-narrative.md")
    conn.close()
    return 1 if unsettled else 0


def _print_daily_totals(conn, cfg, month, preparer, approver, reconciler) -> None:
    prepared = db.one(conn, "SELECT COUNT(*) FROM transfers")
    executed = db.one(conn, "SELECT COUNT(*) FROM transfers WHERE status = 'EXECUTED'")
    recs = db.one(conn, "SELECT COUNT(*) FROM reconciliations")
    tied = db.one(conn, "SELECT COUNT(*) FROM reconciliations WHERE status = 'TIED'")
    items = len(bankrec.open_exceptions(conn, month_end(month)))
    _step(3, "Daily runs", f"{month_end(month).day} days · {prepared} transfers prepared ({preparer.id}) · "
                           f"{executed} approved ({approver.id}) and executed")
    print(f"{PAD}{recs} bank reconciliations by {reconciler.id} · {tied} tied · "
          f"{recs - tied} carrying {items} open items forward")


def _show_refusals(conn, cfg: AppConfig, day, preparer, approver) -> None:
    """Try three things the controls must refuse. Each attempt is rolled back, so no rows are left."""
    clinic = cfg.clinics[-1]
    pc, fe = clinic.pc.bank_account.id, clinic.franchise.bank_account.id

    def new_request():
        return transfers.request(conn, pc, fe, from_cents(100_000), day, "settlement", "Control test", preparer)

    # Config never grants this combination. The check at run time refuses it anyway.
    with_both = approver.model_copy(update={"roles": approver.roles | {"reconcile"}})
    attempts = [
        (f"{preparer.id} approving their own transfer", lambda: transfers.approve(conn, new_request(), preparer)),
        ("executing a transfer before approval", lambda: transfers.execute(conn, new_request())),
        (f"{approver.id} reconciling {fe}, even if given the role", lambda: bankrec.reconcile(conn, fe, day, with_both)),
    ]
    for i, (label, attempt) in enumerate(attempts):
        conn.execute("SAVEPOINT showcase")
        try:
            attempt()
        except ControlError as exc:
            line = f"REFUSED  {label:<58} {type(exc).__name__}"
        else:
            raise RuntimeError(f"a control failed to refuse: {label}")
        finally:
            conn.execute("ROLLBACK TO showcase")
            conn.execute("RELEASE showcase")
        _step(4, "Controls", line) if i == 0 else print(f"{PAD}{line}")


def _resolve(conn, cfg: AppConfig, month: str) -> None:
    """What the team does about a blocked close: approve what was left, correct the books, reconcile again."""
    end = month_end(month)
    approver, reconciler, accountant = cfg.user("mreyes"), cfg.user("spatel"), cfg.user("akim")
    touched, notes = set(), []

    waiting = transfers.pending(conn, month_start(month), end)
    for t in waiting:
        transfers.approve(conn, t["id"], approver, on=end)
        transfers.execute(conn, t["id"])
        touched |= {t["from_account_id"], t["to_account_id"]}
    if waiting:
        notes.append(f"{len(waiting)} pending transfer approved by {approver.id} and executed")

    items = bankrec.open_exceptions(conn, end)
    for x in items:
        entity = db.one(conn, "SELECT entity_id FROM bank_accounts WHERE id = ?", (x["bank_account_id"],))
        if x["kind"] == "bank_only":
            account, memo = "6330", "Bank charge not yet in the books"
        else:
            account = db.one(conn, "SELECT account FROM activity WHERE ref = ?", (x["ref"],))
            memo = "Correct expense to the amount the bank paid"
        # Bring ledger cash to what the bank shows, against the expense the item belongs to.
        difference = from_cents(x["bank_cents"] - x["ledger_cents"])
        lines = [dr(ledger.CASH, difference), cr(account, difference)]
        if difference < ZERO:
            lines = [dr(account, -difference), cr(ledger.CASH, -difference)]
        ledger.post_adjustment(conn, entity, end, lines, memo, x["ref"], accountant, approver)
        touched.add(x["bank_account_id"])
        notes.append(f"{entity}: Dr {lines[0].account} / Cr {lines[1].account} {fmt(abs(difference))}, "
                     f"prepared by {accountant.id}, approved by {approver.id}")

    for account in sorted(touched):
        bankrec.reconcile(conn, account, end, reconciler)
    notes.append(f"{len(touched)} affected accounts re-reconciled by {reconciler.id}")
    _step(7, "Resolve", notes[0])
    for note in notes[1:]:
        print(f"{PAD}{note}")
