import pytest

from clinic_fund_flows import db, demo
from clinic_fund_flows.cli import main
from clinic_fund_flows.close import run_checks
from clinic_fund_flows.config import load_config
from clinic_fund_flows.demo import run_demo


@pytest.fixture(autouse=True)
def no_api(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLINIC_FF_MODEL", raising=False)


def run(config_dir, out, monkeypatch, *args):
    """Run the demo command. Returns (exit code, [attempt 1 results, attempt 2 results])."""
    attempts, original = [], demo.close_period

    def watched(conn, cfg, month, closed_by):
        attempts.append(run_checks(conn, cfg, month))
        return original(conn, cfg, month, closed_by)

    monkeypatch.setattr(demo, "close_period", watched)
    return main(["--config", str(config_dir), "demo", "--out", str(out), *args]), attempts


def failed(results):
    return [r.id for r in results if not r.passed]


def test_demo_blocks_then_closes(config_dir, tmp_path, monkeypatch, capsys):
    code, (first, second) = run(config_dir, tmp_path / "out", monkeypatch)
    assert code == 0
    assert failed(first) == ["C04", "C06", "C10"]
    assert failed(second) == [] and len(second) == 11
    assert len(list((tmp_path / "out/statements/2026-03").iterdir())) == 6

    out = capsys.readouterr().out
    for refusal in ("SelfApprovalError", "NotApprovedError", "SegregationOfDutiesError"):
        assert refusal in out
    assert "6 transfers · all intercompany balances 0.00" in out
    assert "AI narrative skipped" in out

    conn = db.connect(tmp_path / "out/demo.db")
    assert db.one(conn, "SELECT status FROM periods WHERE month = '2026-03'") == "CLOSED"
    assert db.one(conn, "SELECT COUNT(*) FROM transfers WHERE memo = 'Control test'") == 0
    assert db.one(conn, "SELECT COUNT(*) FROM rec_exceptions WHERE resolved = 0") == 0
    assert db.one(
        conn, "SELECT COUNT(*) FROM (SELECT SUM(amount_cents) AS s FROM journal_lines l JOIN journal_entries e"
        " ON e.id = l.entry_id WHERE account = '1300' GROUP BY entity_id, counterparty_entity_id HAVING s != 0)") == 0


def test_demo_output_is_reproducible(cfg, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    outputs = []
    for _ in range(2):
        assert run_demo(cfg, "2026-03", 42, "out") == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("source", ["tx-dallas", "tx-austin", "fl-miami"])
def test_a_new_clinic_is_one_yaml_file(config_dir, tmp_path, monkeypatch, capsys, source):
    text = (config_dir / f"clinics/{source}.yaml").read_text()
    (config_dir / "clinics/tx-houston.yaml").write_text(text.replace(source, "tx-houston"))
    assert len(load_config(config_dir).clinics) == 4

    code, (first, second) = run(config_dir, tmp_path / "out", monkeypatch)
    assert code == 0
    assert failed(first) == ["C04", "C06", "C10"] and failed(second) == []
    assert len(list((tmp_path / "out/statements/2026-03").iterdir())) == 8


@pytest.mark.parametrize("seed", ["1", "7", "2026"])
def test_other_seeds_behave_the_same(config_dir, tmp_path, monkeypatch, seed):
    code, (first, second) = run(config_dir, tmp_path / "out", monkeypatch, "--seed", seed)
    assert code == 0 and failed(first) == ["C04", "C06", "C10"] and failed(second) == []


def test_a_month_with_nothing_planted_closes_first_time(config_dir, tmp_path, monkeypatch):
    code, attempts = run(config_dir, tmp_path / "out", monkeypatch, "--month", "2026-04")
    assert code == 0 and [failed(a) for a in attempts] == [[]]
