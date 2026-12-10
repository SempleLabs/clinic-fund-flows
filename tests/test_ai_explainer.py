import json
import sys
from types import SimpleNamespace as NS

import pytest

from clinic_fund_flows.ai_explainer import explain
from clinic_fund_flows.close import CheckResult

CHECKS = [CheckResult("C01", "Ledgers balanced", True, "7 entities"),
          CheckResult("C06", "Bank recs tied", False, "1 open: ba-tx-austin-fe bank_only (35.00)")]
EXCEPTIONS = [{"bank_account_id": "ba-tx-austin-fe", "kind": "bank_only", "item_date": "2026-03-12", "ref": "r1",
               "bank_cents": -3500, "ledger_cents": 0}]


class FakeAPIError(Exception):
    pass


@pytest.fixture
def claude(monkeypatch):
    """Stands in for the anthropic package. No test ever reaches the network."""
    fake = NS(calls=[], error=None, stop_reason="end_turn",
              content=[NS(type="thinking", thinking=""), NS(type="text", text="A bank fee was never booked.")])

    def create(**kwargs):
        fake.calls.append(kwargs)
        if fake.error:
            raise fake.error
        return NS(content=fake.content, stop_reason=fake.stop_reason)

    module = NS(Anthropic=lambda **_: NS(messages=NS(create=create)), AnthropicError=FakeAPIError)
    monkeypatch.setitem(sys.modules, "anthropic", module)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("CLINIC_FF_MODEL", "model-from-env")
    return fake


@pytest.mark.parametrize("missing", ["ANTHROPIC_API_KEY", "CLINIC_FF_MODEL"])
def test_skips_without_settings(claude, monkeypatch, tmp_path, capsys, missing):
    monkeypatch.delenv(missing)
    assert explain(CHECKS, EXCEPTIONS, tmp_path / "n.md") is None
    assert "set ANTHROPIC_API_KEY and CLINIC_FF_MODEL to enable" in capsys.readouterr().out
    assert not claude.calls and not (tmp_path / "n.md").exists()


def test_skips_when_the_package_is_missing(claude, monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(sys.modules, "anthropic", None)  # makes the import fail
    assert explain(CHECKS, EXCEPTIONS, tmp_path / "n.md") is None
    assert "skipped" in capsys.readouterr().out


def test_writes_a_labelled_draft(claude, tmp_path):
    path = tmp_path / "out" / "n.md"
    assert explain(CHECKS, EXCEPTIONS, path) == "A bank fee was never booked."
    assert path.read_text() == "# Draft, AI-generated; review before use\n\nA bank fee was never booked.\n"


def test_sends_the_env_model_and_only_the_check_data(claude, tmp_path):
    explain(CHECKS, EXCEPTIONS, tmp_path / "n.md")
    (call,) = claude.calls
    assert call["model"] == "model-from-env"
    assert json.loads(call["messages"][0]["content"]) == {
        "failed_checks": [{"id": "C06", "name": "Bank recs tied", "detail": "1 open: ba-tx-austin-fe bank_only (35.00)"}],
        "open_exceptions": [{"bank_account": "ba-tx-austin-fe", "kind": "bank_only", "date": "2026-03-12", "ref": "r1",
                             "bank_amount": "(35.00)", "ledger_amount": "0.00"}],
    }


def test_api_errors_are_reported_not_raised(claude, tmp_path, capsys):
    claude.error = FakeAPIError("overloaded")
    assert explain(CHECKS, EXCEPTIONS, tmp_path / "n.md") is None
    assert "skipped (API error" in capsys.readouterr().out


@pytest.mark.parametrize("reason", ["max_tokens", "refusal"])
def test_incomplete_replies_are_not_saved(claude, tmp_path, capsys, reason):
    claude.stop_reason = reason
    assert explain(CHECKS, EXCEPTIONS, tmp_path / "n.md") is None
    assert reason in capsys.readouterr().out and not (tmp_path / "n.md").exists()


def test_nothing_to_explain(claude, tmp_path):
    assert explain(CHECKS[:1], [], tmp_path / "n.md") is None
    assert not claude.calls
