"""Config models and loading. Agreement terms live in YAML, not in code."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, ClassVar, Literal

import yaml
from pydantic import BaseModel as PydanticBase
from pydantic import AfterValidator, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from .money import q

Party = Literal["pc", "franchise", "franchisor"]
Role = Literal["prepare", "approve", "reconcile"]
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class ConfigError(Exception):
    """A config file is missing, malformed or inconsistent with another file."""


def _reject_binary(value):
    if isinstance(value, float):
        raise ValueError(f'quote this value in YAML, for example "{value}", so it is read exactly')
    return value


def _whole_cents(value: Decimal) -> Decimal:
    if value != q(value):
        raise ValueError(f"{value} has more than two decimal places")
    return q(value)


NonNegativeMoney = Annotated[Decimal, BeforeValidator(_reject_binary), Field(ge=0), AfterValidator(_whole_cents)]
PositiveMoney = Annotated[Decimal, BeforeValidator(_reject_binary), Field(gt=0), AfterValidator(_whole_cents)]
Rate = Annotated[Decimal, BeforeValidator(_reject_binary), Field(ge=0, le=1)]


class BaseModel(PydanticBase):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BankAccount(BaseModel):
    id: str
    bank: str
    last4: str
    opening_balance: NonNegativeMoney


class Entity(BaseModel):
    id: str
    legal_name: str
    kind: Party
    bank_account: BankAccount


class Fee(BaseModel):
    name: str
    payer: Party
    payee: Party
    basis: Literal["pct_net_collections", "flat_monthly"]
    rate: Rate | None = None
    amount: NonNegativeMoney | None = None
    settle: Literal["daily", "weekly", "monthly"]
    expense_account: str
    revenue_account: str

    @model_validator(mode="after")
    def _check(self):
        wants_rate = self.basis == "pct_net_collections"
        if wants_rate and (self.rate is None or self.amount is not None):
            raise ValueError(f"fee {self.name}: basis pct_net_collections needs a rate and no amount")
        if not wants_rate and (self.amount is None or self.rate is not None):
            raise ValueError(f"fee {self.name}: basis flat_monthly needs an amount and no rate")
        if self.payer == self.payee:
            raise ValueError(f"fee {self.name}: payer and payee are the same party")
        return self


class Reserve(BaseModel):
    pct_of_net_collections: Rate
    opening_balance: NonNegativeMoney


class Loan(BaseModel):
    id: str
    kind: Literal["startup_loan", "advance"]
    principal: PositiveMoney
    annual_rate: Rate
    term_months: int = Field(gt=0)
    first_payment: date


class Clinic(BaseModel):
    clinic_id: str
    name: str
    state: str
    open_date: date
    pc: Entity
    franchise: Entity
    fees: list[Fee]
    reserve: Reserve
    loans: list[Loan] = []

    @model_validator(mode="before")
    @classmethod
    def _set_kinds(cls, data):
        """The key (pc, franchise) already says what the entity is, so YAML need not repeat it."""
        data = dict(data)
        for key in ("pc", "franchise"):
            if isinstance(data.get(key), dict):
                data[key] = {"kind": key, **data[key]}
        return data

    @model_validator(mode="after")
    def _check(self):
        if self.pc.kind != "pc" or self.franchise.kind != "franchise":
            raise ValueError("pc and franchise entities have the wrong kind")
        names = [f.name for f in self.fees]
        if len(names) != len(set(names)):
            raise ValueError("fee names must be unique within a clinic")
        return self


class User(BaseModel):
    id: str
    name: str
    title: str
    roles: set[Role]


class Account(BaseModel):
    code: str
    name: str
    type: Literal["asset", "liability", "equity", "revenue", "expense"]
    applies_to: list[Party]
    counterparty: bool = False


class SettlementCalendar(BaseModel):
    weekly_settlement_weekday: Weekday
    monthly_settlement_day: int = Field(ge=1, le=28)


class BankOnly(BaseModel):
    kind: Literal["bank_only"]
    bank_account: str
    date: date
    amount: PositiveMoney
    description: str


class AmountMismatch(BaseModel):
    kind: Literal["amount_mismatch"]
    entity: str
    account: str
    date: date
    ledger_amount: PositiveMoney
    bank_amount: PositiveMoney


class LeavePending(BaseModel):
    kind: Literal["leave_pending"]
    from_entity: str
    to_entity: str
    date: date


InjectedException = Annotated[BankOnly | AmountMismatch | LeavePending, Field(discriminator="kind")]


class Simulation(BaseModel):
    seed: int
    month: str = Field(pattern=MONTH_PATTERN)
    default_daily_gross: PositiveMoney
    daily_gross: dict[str, PositiveMoney] = {}
    closed_weekdays: list[Weekday] = []
    injected_exceptions: list[InjectedException] = []


class Package(BaseModel):
    """Prepaid visits, earned as each one is delivered."""

    kind: Literal["package"]
    id: str
    clinic: str
    sold: date
    price: PositiveMoney
    visits: int = Field(gt=0)
    visits_used: dict[Annotated[str, Field(pattern=MONTH_PATTERN)], int] = {}

    @model_validator(mode="after")
    def _check(self):
        if any(n < 0 for n in self.visits_used.values()) or sum(self.visits_used.values()) > self.visits:
            raise ValueError(f"{self.id}: visits_used must be between 0 and {self.visits} in total")
        if any(month < f"{self.sold:%Y-%m}" for month in self.visits_used):
            raise ValueError(f"{self.id}: visits were used before the package was sold")
        return self


class Membership(BaseModel):
    """A prepaid term, earned evenly by day."""

    kind: Literal["membership"]
    id: str
    clinic: str
    sold: date
    price: PositiveMoney
    months: int = Field(gt=0)


Prepaid = Annotated[Package | Membership, Field(discriminator="kind")]


class PrepaidList(BaseModel):
    items: list[Prepaid]


class FileSpec(BaseModel):
    """How an outside CSV names its columns. Our name on the left, theirs on the right."""

    needs: ClassVar[set[str]] = set()
    file: str
    date_format: str
    columns: dict[str, str]

    @model_validator(mode="after")
    def _check(self):
        wanted = [self.needs | {"amount"}]
        if "amount" not in self.needs:
            wanted.append(self.needs | {"debit", "credit"})
        if set(self.columns) not in wanted:
            raise ValueError(f"columns must be {' or '.join(', '.join(sorted(w)) for w in wanted)}")
        return self


class BankFile(FileSpec):
    needs = {"account", "date", "description", "ref"}


class PaymentsFile(FileSpec):
    needs = {"clinic", "date", "type", "ref", "amount"}
    types: dict[str, Literal["settlement_card", "settlement_ach", "refund"]]


class BillsFile(FileSpec):
    needs = {"entity", "date", "account", "ref", "amount"}


class FileFormats(BaseModel):
    bank: BankFile
    payments: PaymentsFile
    bills: BillsFile


class LaunchStep(BaseModel):
    when: str
    owner: str
    step: str


class LaunchSteps(BaseModel):
    steps: list[LaunchStep]


class AppConfig(BaseModel):
    franchisor: Entity
    calendar: SettlementCalendar
    accounts: dict[str, Account]
    clinics: list[Clinic]
    users: dict[str, User]
    simulation: Simulation
    file_formats: FileFormats
    prepaid: list[Prepaid] = []
    launch_steps: list[LaunchStep] = []

    @property
    def entities(self) -> list[Entity]:
        return [e for c in self.clinics for e in (c.pc, c.franchise)] + [self.franchisor]

    def entity(self, entity_id: str) -> Entity:
        for e in self.entities:
            if e.id == entity_id:
                return e
        raise ConfigError(f"unknown entity {entity_id!r}")

    def clinic(self, clinic_id: str) -> Clinic:
        for c in self.clinics:
            if c.clinic_id == clinic_id:
                return c
        raise ConfigError(f"unknown clinic {clinic_id!r}; have {', '.join(c.clinic_id for c in self.clinics)}")

    def user(self, user_id: str) -> User:
        if user_id not in self.users:
            raise ConfigError(f"unknown user {user_id!r}; have {', '.join(self.users)}")
        return self.users[user_id]

    def party(self, clinic: Clinic, party: Party) -> Entity:
        """The entity playing a party's role in one clinic's agreements."""
        return {"pc": clinic.pc, "franchise": clinic.franchise, "franchisor": self.franchisor}[party]


def _read(path: Path):
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: not valid YAML: {exc}") from exc


def _build(model, data, source: str):
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'file'}: {e['msg']}" for e in exc.errors()
        )
        raise ConfigError(f"{source}: {problems}") from exc


def _check_unique(kind: str, pairs: list[tuple[str, str]]) -> None:
    seen: dict[str, str] = {}
    for value, source in pairs:
        if value in seen:
            raise ConfigError(f"{kind} {value!r} is used in both {seen[value]} and {source}")
        seen[value] = source


def _check_fee_accounts(clinic: Clinic, accounts: dict[str, Account], source: str) -> None:
    for fee in clinic.fees:
        for code, party in ((fee.expense_account, fee.payer), (fee.revenue_account, fee.payee)):
            if code not in accounts:
                raise ConfigError(f"{source}: fee {fee.name} uses account {code}, which is not in the chart of accounts")
            if party not in accounts[code].applies_to:
                raise ConfigError(f"{source}: fee {fee.name} uses account {code}, which does not apply to {party}")


def load_config(config_dir: str | Path = "config") -> AppConfig:
    root = Path(config_dir)

    accounts = [_build(Account, a, "chart_of_accounts.yaml") for a in _read(root / "chart_of_accounts.yaml")]
    _check_unique("account", [(a.code, "chart_of_accounts.yaml") for a in accounts])
    by_code = {a.code: a for a in accounts}

    raw = _read(root / "franchisor.yaml")
    franchisor = _build(Entity, {"kind": "franchisor", **raw["entity"]}, "franchisor.yaml")
    calendar = _build(SettlementCalendar, raw["calendar"], "franchisor.yaml")

    state_fees = _read(root / "state_fees.yaml")
    clinics, sources = [], []
    for path in sorted((root / "clinics").glob("*.yaml")):
        raw = _read(path)
        state = raw.get("state")
        if state not in state_fees:
            raise ConfigError(
                f"{path.name}: state {state!r} has no block in state_fees.yaml (have {', '.join(sorted(state_fees))})"
            )
        clinic = _build(Clinic, {**raw, "fees": list(raw.get("fees") or []) + state_fees[state]}, path.name)
        _check_fee_accounts(clinic, by_code, path.name)
        clinics.append(clinic)
        sources.append(path.name)
    if not clinics:
        raise ConfigError(f"no clinic files found in {root / 'clinics'}")

    _check_unique("clinic_id", [(c.clinic_id, s) for c, s in zip(clinics, sources)])
    owners = [(e, s) for c, s in zip(clinics, sources) for e in (c.pc, c.franchise)]
    owners.append((franchisor, "franchisor.yaml"))
    _check_unique("entity id", [(e.id, s) for e, s in owners])
    _check_unique("bank account id", [(e.bank_account.id, s) for e, s in owners])
    _check_unique("loan id", [(loan.id, s) for c, s in zip(clinics, sources) for loan in c.loans])

    users = [_build(User, u, "users.yaml") for u in _read(root / "users.yaml")]
    _check_unique("user id", [(u.id, "users.yaml") for u in users])
    for u in users:
        movers = u.roles & {"prepare", "approve"}
        if "reconcile" in u.roles and movers:
            raise ConfigError(
                f"users.yaml: {u.id} holds reconcile together with {' and '.join(sorted(movers))}; "
                "the person who reconciles cash may not also move it"
            )

    simulation = _build(Simulation, _read(root / "simulation.yaml"), "simulation.yaml")
    known = {e.id for e, _ in owners} | {e.bank_account.id for e, _ in owners}
    for item in simulation.injected_exceptions:
        for field in ("bank_account", "entity", "from_entity", "to_entity"):
            value = getattr(item, field, None)
            if value is not None and value not in known:
                raise ConfigError(f"simulation.yaml: {item.kind} refers to {value!r}, which no clinic file defines")

    prepaid = _build(PrepaidList, {"items": _read(root / "prepaid.yaml") or []}, "prepaid.yaml").items
    _check_unique("prepaid id", [(p.id, "prepaid.yaml") for p in prepaid])
    for item in prepaid:
        if item.clinic not in {c.clinic_id for c in clinics}:
            raise ConfigError(f"prepaid.yaml: {item.id} refers to {item.clinic!r}, which no clinic file defines")

    return AppConfig(
        franchisor=franchisor,
        calendar=calendar,
        accounts=by_code,
        clinics=clinics,
        users={u.id: u for u in users},
        simulation=simulation,
        file_formats=_build(FileFormats, _read(root / "file_formats.yaml"), "file_formats.yaml"),
        prepaid=prepaid,
        launch_steps=_build(LaunchSteps, {"steps": _read(root / "launch_checklist.yaml") or []}, "launch_checklist.yaml").steps,
    )
