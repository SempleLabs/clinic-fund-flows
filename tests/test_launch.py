import pytest

from clinic_fund_flows.cli import main
from clinic_fund_flows.config import load_config
from clinic_fund_flows.launch import run_launch_checks


def change(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def failing(config_dir, clinic="tx-dallas"):
    cfg = load_config(config_dir)
    return [c.name for c in run_launch_checks(cfg, cfg.clinic(clinic)) if not c.passed]


@pytest.mark.parametrize("clinic", ["tx-dallas", "tx-austin", "fl-miami"])
def test_configured_clinics_are_ready(config_dir, clinic):
    assert failing(config_dir, clinic) == []


def test_unfunded_account_is_caught(config_dir):
    change(config_dir / "clinics/tx-dallas.yaml", 'opening_balance: "60000.00"', 'opening_balance: "0.00"')
    assert failing(config_dir) == ["Both bank accounts are funded"]


def test_missing_management_fee_is_caught(config_dir):
    path = config_dir / "clinics/tx-dallas.yaml"
    path.write_text("\n".join(line for line in path.read_text().splitlines() if "name: mso_fee" not in line))
    assert failing(config_dir) == ["Agreement terms are in the clinic file"]


def test_one_person_cannot_fill_two_roles(config_dir):
    (config_dir / "users.yaml").write_text(
        "- {id: akim, name: Alex Kim, title: Assistant Controller, roles: [prepare, approve]}\n"
        "- {id: spatel, name: Sam Patel, title: Staff Accountant, roles: [reconcile]}\n")
    assert failing(config_dir) == ["Preparer, approver and reconciler are different people", "Test transfer passes every control"]


def test_command_writes_the_checklist(config_dir, tmp_path, capsys):
    args = ["--config", str(config_dir), "launch-check", "--clinic", "fl-miami", "--out", str(tmp_path)]
    assert main(args) == 0
    text = (tmp_path / "launch-fl-miami.md").read_text()
    assert "5 of 5 software checks pass" in text
    assert text.count("- [ ]") == len(load_config(config_dir).launch_steps) == 12
    change(config_dir / "clinics/fl-miami.yaml", 'opening_balance: "190000.00"', 'opening_balance: "0.00"')
    assert main(args) == 1
    assert "**FAIL** Both bank accounts are funded" in (tmp_path / "launch-fl-miami.md").read_text()
