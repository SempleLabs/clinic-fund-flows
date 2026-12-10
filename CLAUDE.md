# clinic-fund-flows

Synthetic model of franchise-clinic fund flows (PC, franchise entity, franchisor): daily cash, controls, month-end. Public demo repo.

## Commands
- `make install`: create .venv and install with dev extras
- `make test`: pytest -q
- `make demo`: full month end to end, writes to out/

## Conventions
- Money is `decimal.Decimal`, quantized with `money.q()`. Never use floats for money or rates. SQLite stores integer cents; convert only in `money.py`.
- Rates and amounts in YAML are quoted strings.
- Every journal entry balances to zero inside one entity. Post only through `ledger.post()`. The ledger is append-only; fix mistakes with a new entry.
- Every intercompany line has a counterparty, and the other entity's side is posted in the same operation so mirrors always net to zero.
- Controls raise exceptions from `errors.py`; never bypass them with a flag. Each control has a test that proves the refusal.
- Synthetic data only. No real people, patients, bank details or agreement terms. All randomness goes through one seeded `random.Random`.
- The AI explainer is optional, isolated in `ai_explainer.py`, and never produces numbers. No model name in code; read `CLINIC_FF_MODEL`.
- No new dependencies without a reason written in the README.

## Before finishing a milestone
1. `make test` passes.
2. The milestone's runnable command works from a clean `out/`.
3. If the worked example numbers are touched, `tests/test_worked_example.py` still passes unchanged.
4. Say what changed in the demo output, or say that nothing did.
