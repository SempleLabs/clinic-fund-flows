from decimal import Decimal

import pytest

from clinic_fund_flows.cli import main
from clinic_fund_flows.config import ConfigError, load_config


def edit(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_loads_three_clinics_with_state_fees(cfg):
    assert [c.clinic_id for c in cfg.clinics] == ["fl-miami", "tx-austin", "tx-dallas"]
    assert len(cfg.entities) == 7
    dallas = {f.name: f for f in cfg.clinic("tx-dallas").fees}
    assert dallas["mso_fee"].rate == Decimal("0.60")
    assert dallas["state_program_fee"].rate == Decimal("0.005")
    miami = {f.name: f for f in cfg.clinic("fl-miami").fees}
    assert miami["state_compliance_fee"].amount == Decimal("400.00")


def test_unquoted_rate_is_rejected(config_dir):
    edit(config_dir / "clinics/tx-dallas.yaml", 'rate: "0.06"', "rate: 0.06")
    with pytest.raises(ConfigError, match="quote this value"):
        load_config(config_dir)


def test_unknown_state_is_rejected(config_dir):
    edit(config_dir / "clinics/tx-dallas.yaml", "state: TX", "state: CA")
    with pytest.raises(ConfigError, match="state 'CA' has no block"):
        load_config(config_dir)


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("id: tx-dallas-pc", "id: tx-austin-pc", "entity id 'tx-austin-pc'"),
        ("id: ba-tx-dallas-pc", "id: ba-tx-austin-pc", "bank account id 'ba-tx-austin-pc'"),
        ("id: ba-tx-dallas-pc", "id: ba-franchisor", "bank account id 'ba-franchisor'"),
    ],
)
def test_repeated_ids_are_rejected(config_dir, old, new, message):
    edit(config_dir / "clinics/tx-dallas.yaml", old, new)
    with pytest.raises(ConfigError, match=message):
        load_config(config_dir)


def test_fee_account_must_exist(config_dir):
    edit(config_dir / "clinics/tx-dallas.yaml", 'expense_account: "6100"', 'expense_account: "6199"')
    with pytest.raises(ConfigError, match="6199.*not in the chart"):
        load_config(config_dir)


def test_fee_account_must_apply_to_the_party(config_dir):
    edit(config_dir / "clinics/tx-dallas.yaml", 'expense_account: "6100"', 'expense_account: "6000"')
    with pytest.raises(ConfigError, match="does not apply to franchise"):
        load_config(config_dir)


def test_fee_needs_the_term_its_basis_uses(config_dir):
    edit(config_dir / "clinics/tx-dallas.yaml", 'rate: "0.06"', 'amount: "100.00"')
    with pytest.raises(ConfigError, match="needs a rate"):
        load_config(config_dir)


@pytest.mark.parametrize("role", ["prepare", "approve"])
def test_reconciler_may_not_move_money(config_dir, role):
    edit(config_dir / "users.yaml", "roles: [reconcile]", f"roles: [reconcile, {role}]")
    with pytest.raises(ConfigError, match=f"spatel holds reconcile together with {role}"):
        load_config(config_dir)


def test_validate_command(config_dir, capsys):
    assert main(["--config", str(config_dir), "validate"]) == 0
    out = capsys.readouterr().out
    assert "3 clinics, 7 entities, 4 users" in out
    edit(config_dir / "clinics/tx-dallas.yaml", "state: TX", "state: CA")
    assert main(["--config", str(config_dir), "validate"]) == 1


def test_injected_exception_must_name_a_known_entity(config_dir):
    (config_dir / "clinics/fl-miami.yaml").unlink()
    with pytest.raises(ConfigError, match="fl-miami-pc"):
        load_config(config_dir)
