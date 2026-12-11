"""New-clinic launch checklist: what the software can check, and what a person has to do."""

from dataclasses import dataclass
from pathlib import Path

from . import db, ledger, transfers
from .bankrec import reconcile
from .config import AppConfig, Clinic, User
from .errors import ControlError, SelfApprovalError
from .fees import due_date
from .intercompany import assert_mirrors
from .money import fmt, fmt_rate, q

TEST_AMOUNT = q("1.00")


@dataclass(frozen=True)
class LaunchCheck:
    name: str
    passed: bool
    detail: str


def pick_team(cfg: AppConfig) -> tuple[User, User, User] | None:
    """Any preparer, a different approver, and a reconciler who does neither."""
    def holding(role):
        return [u for u in cfg.users.values() if role in u.roles]

    for preparer in holding("prepare"):
        for approver in holding("approve"):
            if approver.id != preparer.id and (reconcilers := holding("reconcile")):
                return preparer, approver, reconcilers[0]
    return None


def _terms(clinic: Clinic) -> LaunchCheck:
    needed = {("pc", "franchise"): "management fee", ("franchise", "franchisor"): "franchisor fees"}
    have = {(f.payer, f.payee) for f in clinic.fees}
    missing = [name for pair, name in needed.items() if pair not in have]
    detail = f"no {' or '.join(missing)} in the clinic file" if missing else (
        f"{len(clinic.fees)} fees including {clinic.state}, reserve {fmt_rate(clinic.reserve.pct_of_net_collections)}, loans or advances: {len(clinic.loans)}")
    return LaunchCheck("Agreement terms are in the clinic file", not missing, detail)


def _funded(clinic: Clinic) -> LaunchCheck:
    empty = [e.bank_account.id for e in (clinic.pc, clinic.franchise) if not e.bank_account.opening_balance]
    detail = f"no opening cash in {', '.join(empty)}" if empty else " and ".join(
        fmt(e.bank_account.opening_balance) for e in (clinic.pc, clinic.franchise))
    return LaunchCheck("Both bank accounts are funded", not empty, detail)


def _test_transfer(cfg: AppConfig, clinic: Clinic) -> LaunchCheck:
    """Send 1.00 there and back in a scratch set of books, through every control."""
    name = "Test transfer passes every control"
    team = pick_team(cfg)
    if team is None:
        return LaunchCheck(name, False, "no team to send it")
    preparer, approver, reconciler = team
    pc, fe, day = clinic.pc.bank_account.id, clinic.franchise.bank_account.id, clinic.open_date
    conn = db.connect()
    try:
        db.create_schema(conn, cfg)
        ledger.post_opening_balances(conn, cfg, day.replace(day=1))
        for source, target in ((pc, fe), (fe, pc)):
            transfer = transfers.request(conn, source, target, TEST_AMOUNT, day, "settlement", "Launch test", preparer)
            try:
                transfers.approve(conn, transfer, preparer)
                return LaunchCheck(name, False, f"{preparer.id} could approve their own transfer")
            except SelfApprovalError:
                transfers.approve(conn, transfer, approver)
            transfers.execute(conn, transfer)
        untied = [a for a in (pc, fe) if reconcile(conn, a, day, reconciler).status != "TIED"]
        if untied or assert_mirrors(conn, day):
            return LaunchCheck(name, False, "the books and the bank do not agree afterwards")
    except ControlError as exc:
        return LaunchCheck(name, False, f"{type(exc).__name__}: {exc}")
    finally:
        conn.close()
    return LaunchCheck(name, True, f"{fmt(TEST_AMOUNT)} sent and returned, self-approval refused, both accounts reconciled")


def run_launch_checks(cfg: AppConfig, clinic: Clinic) -> list[LaunchCheck]:
    """Loading the config already proved that entities, bank accounts and fee accounts are valid and unique."""
    team = pick_team(cfg)
    people = LaunchCheck("Preparer, approver and reconciler are different people", team is not None,
                         ", ".join(u.id for u in team) if team else "users.yaml cannot fill all three roles")
    entities = LaunchCheck("Two entities, each with its own bank account", True,
                           f"{clinic.pc.legal_name}; {clinic.franchise.legal_name}")
    return [entities, _terms(clinic), _funded(clinic), people, _test_transfer(cfg, clinic)]


def key_dates(cfg: AppConfig, clinic: Clinic) -> list[tuple[str, str]]:
    opens = clinic.open_date
    dates = [("Clinic opens", opens)]
    dates += [(f"First {settle} settlement", due) for settle, due in
              sorted({(f.settle, due_date(f, opens, cfg.calendar)) for f in clinic.fees})]
    dates += [(f"First payment on {loan.id}", loan.first_payment) for loan in clinic.loans]
    return [(name, day.isoformat()) for name, day in sorted(dates, key=lambda d: d[1])]


def render(cfg: AppConfig, clinic: Clinic, checks: list[LaunchCheck]) -> str:
    passed = sum(c.passed for c in checks)
    out = [f"# Launch Checklist: {clinic.name}", "", f"Opens {clinic.open_date}, {clinic.state}. "
           f"{passed} of {len(checks)} software checks pass.", "", "## Checked by the software", ""]
    out += [f"- [{'x' if c.passed else ' '}] {'' if c.passed else '**FAIL** '}{c.name}: {c.detail}" for c in checks]
    out += ["", "## Done by a person", ""]
    when = None
    for step in cfg.launch_steps:
        if step.when != when:
            when = step.when
            out += [f"**{when}**", ""] if out[-1] == "" else ["", f"**{when}**", ""]
        out.append(f"- [ ] {step.step} ({step.owner})")
    out += ["", "## Key dates", "", *(f"- {day}: {name}" for name, day in key_dates(cfg, clinic)), ""]
    return "\n".join(out)


def write_checklist(cfg: AppConfig, clinic: Clinic, checks: list[LaunchCheck], out_dir: str | Path) -> Path:
    path = Path(out_dir) / f"launch-{clinic.clinic_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(cfg, clinic, checks), encoding="utf-8")
    return path
