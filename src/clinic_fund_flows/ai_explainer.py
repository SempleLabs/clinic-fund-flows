"""Optional: ask Claude to draft a plain-English note about what is blocking the close.

This only drafts wording from results the deterministic code has already produced. No
number from the reply is read back, and nothing else in the package depends on it.
"""

import json
import os
from pathlib import Path

from .money import fmt, from_cents

SYSTEM = (
    "You are drafting a note for the controller of a small clinic network whose month-end close is blocked. "
    "The user message is JSON listing the failed close checks and the open bank reconciliation exceptions. "
    "Write one short note per underlying problem: what it is, the likely cause, and the next step. "
    "When several checks fail for the same reason, cover them in one note. "
    "Use only numbers that appear in the JSON. Do not compute new figures. "
    "Amounts in parentheses are negative. Plain Markdown, no preamble."
)
# Covers the model's thinking as well as the note itself, so it is larger than the note needs.
MAX_TOKENS = 4000


def build_payload(check_results, exceptions) -> dict:
    return {
        "failed_checks": [{"id": r.id, "name": r.name, "detail": r.detail} for r in check_results if not r.passed],
        "open_exceptions": [
            {
                "bank_account": x["bank_account_id"], "kind": x["kind"], "date": x["item_date"], "ref": x["ref"],
                "bank_amount": fmt(from_cents(x["bank_cents"])), "ledger_amount": fmt(from_cents(x["ledger_cents"])),
            }
            for x in exceptions
        ],
    }


def _skipped(reason: str) -> None:
    print(f"AI narrative skipped ({reason})")


def explain(check_results, exceptions, out_path: str | Path) -> str | None:
    """Write the draft to out_path and return it, or say why not and return None. Never raises for API trouble."""
    model = os.environ.get("CLINIC_FF_MODEL")
    if not os.environ.get("ANTHROPIC_API_KEY") or not model:
        return _skipped("set ANTHROPIC_API_KEY and CLINIC_FF_MODEL to enable")
    try:
        import anthropic
    except ImportError:
        return _skipped('install the extra with: pip install -e ".[ai]"')

    payload = build_payload(check_results, exceptions)
    if not payload["failed_checks"]:
        return _skipped("no failed checks to explain")
    try:
        response = anthropic.Anthropic(timeout=60, max_retries=1).messages.create(
            model=model, max_tokens=MAX_TOKENS, system=SYSTEM,
            messages=[{"role": "user", "content": json.dumps(payload, indent=2)}],
        )
    except anthropic.AnthropicError as exc:
        return _skipped(f"API error: {type(exc).__name__}")

    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if response.stop_reason != "end_turn" or not text:
        return _skipped(f"incomplete reply, stop reason {response.stop_reason}")
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Draft, AI-generated; review before use\n\n{text}\n", encoding="utf-8")
    print(f"AI narrative written to {path}")
    return text
