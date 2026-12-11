# clinic-fund-flows

Every new franchise clinic adds two legal entities, two bank accounts, and another set of balances owed between the medical practice, the franchise entity and the franchisor. This repo is a small, runnable model of a daily cash process and month-end close built so that the finance work does not grow at the same rate.

I'm a finance manager at a subsidiary, where I close intercompany receivables and payables every month. I also built an AI bookkeeping product. I used Claude Code to build this model of how cash could move between a medical practice, a franchise entity and a franchisor, with the controls and month-end close around it. All data is synthetic.

**[See the visual version](https://semplelabs.github.io/clinic-fund-flows/)**: one page, no code.

## What it does

In one simulated month for three clinics, the system prepares 66 transfers, runs 217 daily bank reconciliations and recomputes 18 fees. What is left for people is approving transfers and clearing three problems planted on purpose. The month cannot close until they are cleared:

```
Close 2026-03, attempt 1
  C04  No open transfer requests    FAIL    1 pending: tx-austin-fe to franchisor, 2026-03-27
  C06  Bank recs tied               FAIL    2 open: ba-fl-miami-pc amount_mismatch 45.00, ba-tx-austin-fe bank_only (35.00)
  C10  Settlements on schedule      FAIL    12 accruals past due: tx-austin brand_fund, tx-austin royalty
  CLOSE BLOCKED: 3 of 11 checks failed

Close 2026-03, attempt 2
  C01-C11  PASS    11 of 11
  PERIOD 2026-03 CLOSED
```

That is an excerpt; the [full output](#sample-output) is below. Each clinic also gets a monthly statement ([sample PDF](docs/sample/tx-dallas-2026-03.pdf)), and leadership gets one report for all of them ([sample PDF](docs/sample/leadership-report-2026-03.pdf)).

| If you want to see | Look at |
|---|---|
| The daily cash process between practice, franchise entity and franchisor | [How the money moves](#how-the-money-moves) |
| Dual approval, and reconciliation by someone who did not move the cash | [Controls](#controls-and-how-they-are-enforced) |
| Cash by entity, income statements and balance sheets, with intercompany eliminated | [Leadership report](#leadership-report) |
| A new clinic added with one file, and a launch checklist | [Adding a clinic](#adding-a-clinic) |
| Bank and payment files loaded instead of generated data | [Loading files](#loading-files) |
| True-ups, reserves, loans, franchisee statements and the close | [Month-end](#month-end) |
| A close that gets blocked, fixed and passed | [Sample output](#sample-output) |

## Run it

```
make install && make demo
```

Needs Python 3.11 or newer. The demo takes a few seconds, and uses no accounts, servers or API keys.

## How the money moves

```mermaid
flowchart LR
  P[Patients] -->|card and ACH settlements| PCB[(PC bank)]
  PCB -->|refunds| P
  PCB -->|clinical payroll, supplies| V1[PC vendors]
  PCB -->|MSO fee, daily, dual-approved| FEB[(Franchise entity bank)]
  FEB -->|rent, staff, marketing| V2[Franchise vendors]
  FEB -->|royalty and brand fund, weekly| FRB[(Franchisor bank)]
  FEB -->|tech and state fees, true-up, reserve, monthly| FRB
  FEB -->|loan and advance repayments, monthly| FRB
  FRB -.->|startup loans and advances| FEB
```

Many US states restrict who may own a medical practice, so clinical revenue is commonly earned by a physician-owned entity (the "PC") that buys non-clinical services from a management company for a fee. This model is not legal advice, and permitted fee structures vary by state, which is why fee method and direction are config here, not code.

### One clinic-day that ties out

Dallas, Tuesday 10 March 2026. Patients paid 17,350.00 by card and ACH, and 350.00 was refunded. The PC bought 1,200.00 of supplies, and the franchise entity paid 2,400.00 of staff payroll.

| Fee | Rate | Accrued on gross 17,350.00 | Owed on net 17,000.00 | True-up at month-end | Settles |
|---|---:|---:|---:|---:|---|
| MSO fee, PC to franchise entity | 60% | 10,410.00 | 10,200.00 | (210.00) | same day |
| Royalty, franchise entity to franchisor | 6% | 1,041.00 | 1,020.00 | (21.00) | Friday |
| Brand fund, franchise entity to franchisor | 1% | 173.50 | 170.00 | (3.50) | Friday |
| State program fee, franchise entity to franchisor | 0.5% | 86.75 | 85.00 | (1.75) | 5 April |

| End of day | Calculation | Result |
|---|---|---:|
| PC bank | 17,350.00 − 350.00 − 1,200.00 − 10,410.00 | +5,390.00 |
| Franchise entity bank | 10,410.00 − 2,400.00 | +8,010.00 |
| Franchisor bank | nothing settles until Friday | 0.00 |
| PC and franchise entity | accrued 10,410.00, settled 10,410.00 | 0.00 on both ledgers |
| Franchise entity and franchisor | one owes 1,301.25, the other is owed 1,301.25 | nets to 0.00 |

Fees are swept on gross each day because refunds are not final until month-end. The true-up then corrects the month to net collections. These exact numbers are a test: [tests/test_worked_example.py](tests/test_worked_example.py).

## Controls, and how they are enforced

A control that fails raises an error and nothing posts. There is no override flag.

| Control | Where it lives | Test that proves it |
|---|---|---|
| Dual approval: nobody approves their own transfer, and nothing moves unapproved | [transfers.py](src/clinic_fund_flows/transfers.py) | `test_nobody_approves_their_own_request`, `test_unapproved_transfer_cannot_execute` |
| Whoever moves cash cannot reconcile it | [bankrec.py](src/clinic_fund_flows/bankrec.py), and again when [config.py](src/clinic_fund_flows/config.py) loads users | `test_whoever_moved_cash_cannot_reconcile_it`, `test_reconciler_may_not_move_money` |
| Every journal entry balances | [ledger.py](src/clinic_fund_flows/ledger.py) | `test_unbalanced_entry_is_refused_and_writes_nothing` |
| Both sides of every intercompany balance agree | [intercompany.py](src/clinic_fund_flows/intercompany.py) | `test_every_day_balances_and_mirrors`, `test_one_sided_entry_is_reported` |
| A report that does not balance or eliminate is not produced | [reporting.py](src/clinic_fund_flows/reporting.py) | `test_refuses_books_that_do_not_eliminate`, `test_refuses_a_balance_sheet_that_is_off` |
| A file with one bad line is refused whole | [files.py](src/clinic_fund_flows/files.py) | `test_one_bad_line_refuses_everything` |
| The month cannot close with an open problem | [close.py](src/clinic_fund_flows/close.py) | `test_each_check_catches_its_own_problem` |
| A closed month accepts no postings | [ledger.py](src/clinic_fund_flows/ledger.py) | `test_clean_month_passes_and_locks` |

## Adding a clinic

Copy one YAML file and change the ids and terms. A new state is one block in [config/state_fees.yaml](config/state_fees.yaml). No code changes, and the daily sweeps, reconciliations, statement and close checks all pick the clinic up. `test_a_new_clinic_is_one_yaml_file` does exactly this and runs the whole demo with four clinics.

Before a clinic opens, run the launch check:

```
python -m clinic_fund_flows launch-check --clinic tx-dallas
```

It confirms that the terms, funding and team are in place, sends a 1.00 test transfer there and back through every control in a scratch set of books, and writes a checklist with the steps people still have to do ([sample](docs/sample/launch-checklist-tx-dallas.md)). The steps live in [config/launch_checklist.yaml](config/launch_checklist.yaml).

<details>
<summary>The whole file for one clinic</summary>

```yaml
clinic_id: tx-dallas
name: Example Dallas (synthetic)
state: TX
open_date: 2026-01-05
pc:
  id: tx-dallas-pc
  legal_name: Example Dallas Medical, PLLC
  bank_account: {id: ba-tx-dallas-pc, bank: First Example Bank, last4: "1001", opening_balance: "85000.00"}
franchise:
  id: tx-dallas-fe
  legal_name: Example Dallas Clinic Operations, LLC
  bank_account: {id: ba-tx-dallas-fe, bank: First Example Bank, last4: "1002", opening_balance: "60000.00"}
fees:
  - {name: mso_fee, payer: pc, payee: franchise, basis: pct_net_collections, rate: "0.60", settle: daily, expense_account: "6000", revenue_account: "4100"}
  - {name: royalty, payer: franchise, payee: franchisor, basis: pct_net_collections, rate: "0.06", settle: weekly, expense_account: "6100", revenue_account: "4200"}
  - {name: brand_fund, payer: franchise, payee: franchisor, basis: pct_net_collections, rate: "0.01", settle: weekly, expense_account: "6110", revenue_account: "4210"}
  - {name: technology_fee, payer: franchise, payee: franchisor, basis: flat_monthly, amount: "1500.00", settle: monthly, expense_account: "6120", revenue_account: "4220"}
reserve: {pct_of_net_collections: "0.05", opening_balance: "18000.00"}
loans:
  - {id: tx-dallas-startup, kind: startup_loan, principal: "150000.00", annual_rate: "0.08", term_months: 36, first_payment: 2026-01-31}
```

</details>

## Month-end

1. Flat fees accrue, and percentage fees are trued up from daily estimates to the month's actual net collections.
2. The reserve the franchisor holds for each clinic moves to 5% of net collections: a top-up, or a release.
3. Startup loans and advances follow their amortization schedules.
4. Prepaid packages and memberships are deferred, and earned as visits happen or days pass. Fees are still charged on cash collected, so this changes revenue but not what anyone owes.
5. Each clinic gets a statement in Markdown and PDF ([sample Markdown](docs/sample/tx-dallas-2026-03.md), [sample PDF](docs/sample/tx-dallas-2026-03.pdf)).
6. The close runs eleven checks:

| | Check | Passes when |
|---|---|---|
| C01 | Ledgers balanced | every entry and every trial balance sums to zero |
| C02 | Intercompany mirrors | every pair of entities agrees on what is owed |
| C03 | Transfers dual-approved | every executed transfer has an authorized approver who did not prepare it |
| C04 | No open transfer requests | nothing dated in the month is waiting for approval |
| C05 | Daily recs complete and independent | every account was reconciled every day by someone who never moved its cash |
| C06 | Bank recs tied | every account ties at month-end with no open item |
| C07 | Fees agree to agreement terms | every fee recomputed from revenue matches the ledgers |
| C08 | Reserves at required level | each reserve equals its required share of net collections |
| C09 | Loan balances tie to schedule | both sides of every loan match the amortization schedule |
| C10 | Settlements on schedule | nothing due by month-end is unsettled |
| C11 | Deferred revenue ties to care owed | the liability equals prepaid care not yet delivered |

## Leadership report

One report for the month, in [Markdown](docs/sample/leadership-report-2026-03.md) and [PDF](docs/sample/leadership-report-2026-03.pdf): cash by entity now and after the next settlement, an income statement and balance sheet for each clinic's two entities, the combined view with intercompany eliminated, and anything still open.

In March, cash rose 188,178.55 and combined net income was 178,129.67. The difference, 10,048.88, is prepaid care not yet delivered.

| | Revenue | Expenses | Net income |
|---|---:|---:|---:|
| Practices | 915,746.86 | 886,680.57 | 29,066.29 |
| Clinic operating companies | 557,179.19 | 484,582.30 | 72,596.89 |
| Franchisor | 76,466.49 | 0.00 | 76,466.49 |
| Less charges between them | (633,645.68) | (633,645.68) | 0.00 |
| **Combined** | **915,746.86** | **737,617.19** | **178,129.67** |

Combined is not the same as consolidated. Whether a practice belongs in the operating company's books is a judgment about the real agreements, so the model does not make it.

## Loading files

The generator can be replaced by three CSV files: the bank's statement, the payment processor's report and paid bills. There are [samples](docs/sample/files) to try:

```
python -m clinic_fund_flows demo --from-files docs/sample/files
```

The result matches the generated month exactly, and a test checks that. Column names and date formats are in [config/file_formats.yaml](config/file_formats.yaml), so another bank's layout is a config change. Transfers between the entities are still made by the model, so a bank file leaves them out.

## Sample output

The demo plants three problems on purpose: a bank charge nobody booked, an expense keyed as 1,250.00 that the bank paid as 1,205.00, and a transfer nobody approved. The first close attempt is blocked, the team fixes each one, and the second attempt passes.

<details>
<summary>Full demo output</summary>

```
$ make demo
[1/9] Config      3 clinics (FL, TX, TX) · 7 entities · 7 bank accounts · 4 users
[2/9] Generate    March 2026, seed 42 · 3 exceptions injected on purpose
[3/9] Daily runs  31 days · 66 transfers prepared (dlee) · 65 approved (mreyes) and executed
                  217 bank reconciliations by spatel · 183 tied · 34 carrying 2 open items forward
[4/9] Controls    REFUSED  dlee approving their own transfer                          SelfApprovalError
                  REFUSED  executing a transfer before approval                       NotApprovedError
                  REFUSED  mreyes reconciling ba-tx-dallas-fe, even if given the role SegregationOfDutiesError
[5/9] Month-end   flat fees, true-ups, reserves and deferred revenue posted for 3 clinics
[6/9] Close       2026-03, attempt 1
      ID   Check                                  Result  Detail
      C01  Ledgers balanced                       PASS    7 entities
      C02  Intercompany mirrors                   PASS    11 pairs net to 0.00
      C03  Transfers dual-approved                PASS    65 of 65
      C04  No open transfer requests              FAIL    1 pending: tx-austin-fe to franchisor, 2026-03-27
      C05  Daily recs complete and independent    PASS    217 of 217
      C06  Bank recs tied                         FAIL    2 open: ba-fl-miami-pc amount_mismatch 45.00, ba-tx-austin-fe bank_only (35.00)
      C07  Fees agree to agreement terms          PASS    18 fees recomputed from revenue
      C08  Reserves at required level             PASS    3 clinics
      C09  Loan balances tie to schedule          PASS    2 loans
      C10  Settlements on schedule                FAIL    12 accruals past due: tx-austin brand_fund, tx-austin royalty
      C11  Deferred revenue ties to care owed     PASS    5 prepaid sales
      CLOSE BLOCKED: 3 of 11 checks failed
[7/9] Resolve     1 pending transfer approved by mreyes and executed
                  fl-miami-pc: Dr 1000 / Cr 6210 45.00, prepared by akim, approved by mreyes
                  tx-austin-fe: Dr 6330 / Cr 1000 35.00, prepared by akim, approved by mreyes
                  3 affected accounts re-reconciled by spatel
[8/9] Close       2026-03, attempt 2
      C01-C11  PASS    11 of 11
      PERIOD 2026-03 CLOSED
[9/9] Outputs     6 statement files (Markdown and PDF) in out/statements/2026-03/
                  leadership report in out/reports/2026-03/
                  settlement 2026-04-05: 6 transfers · all intercompany balances 0.00
                  AI narrative skipped (set ANTHROPIC_API_KEY and CLINIC_FF_MODEL to enable)
```

</details>

Every step is also its own command. Run `python -m clinic_fund_flows --help` to list them.

## Optional AI step

With `pip install -e ".[ai]"` and both `ANTHROPIC_API_KEY` and `CLINIC_FF_MODEL` set, the demo asks Claude to draft a short note on what is blocking the close. It sees only the failed checks and open exceptions, and its reply is saved as a labelled draft for review. It never produces a number the model uses. Without those settings the step is skipped.

## What I would build next

1. **A live bank connection,** so files do not have to be downloaded and loaded.
2. **Budget against actual** in the leadership report, by clinic.
3. **Bill approval** before vendors are paid, with the same two-person rule as transfers.

## Assumptions and disclaimer

- All data is synthetic. Fee percentages, fee direction, reserve and loan terms, and state fees are illustrative and configurable. Real terms come from the governing agreements and applicable state rules.
- Not legal, tax or accounting advice. Not affiliated with or endorsed by any real company.
- Simplifications: one bank account per entity, same-day settlement, transfers on weekends and bank holidays, merchant fees as a simple percentage, and no unsettled balances brought forward from February.
- Revenue is booked when cash settles, apart from prepaid packages and memberships. Prepaid sales made before the books open are not modeled.
- Not covered: consolidation judgments, accounts payable and receivable, tax, and the items under [What I would build next](#what-i-would-build-next).

## Layout and tests

<details>
<summary>Where things are</summary>

```
config/                  agreement terms, people, chart of accounts; one file per clinic
src/clinic_fund_flows/
  generator.py           seeded activity, and separately what the bank reports
  daily.py               the daily cycle
  transfers.py           request, approve, execute
  bankrec.py             matching and exceptions
  intercompany.py        accrue, mirror, settle
  fees.py  loans.py      the math
  deferrals.py           prepaid packages and memberships
  monthend.py  close.py  true-ups, reserves and the close checks
  statements.py          franchisee statements
  reporting.py           leadership report, with intercompany eliminated
  files.py               bank, payment and bill files
  launch.py              new-clinic launch check
  ledger.py  db.py       double-entry ledger on SQLite
tests/                   make test
```

</details>

Dependencies are kept to three: `pydantic` validates the config, `PyYAML` reads it, and `fpdf2` writes the PDFs.

---

Built with Claude Code by Austin Semple, creator of Poof ([poofai.com](https://poofai.com)).
