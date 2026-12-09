# Bit 10: Reconciliation against provider settlement reports

**Goal:** check, independently and line by line, that **what our ledger says happened** is **what really happened** at the provider. Reconciliation is the last line of defence. It catches mistakes that every other layer missed, including bugs in our own code.

Code: `reconciliation/` (models, `services.py`, the `reconcile` command), simulator report endpoints in `provider_sim/app.py`. Tests: `tests/test_reconciliation.py`.

---

## 1. Why reconcile at all?

Bits 1–9 built many safeguards: double entry, database constraints, locks, idempotency, a state machine, outcome classification, status checks. Why check again?

Because every one of those safeguards checks **our own records against our own rules**. None of them can tell whether **another company's records** agree with ours. And things go wrong between companies all the time:

- the provider quietly deducts a fee;
- the provider loses a record, or reverses a payment on its side;
- the provider pays something by mistake and puts our name on it;
- **our** code has a bug, like Bit 9's "unknown means rejected" experiment;
- someone posts a manual adjustment they shouldn't have.

Every real payment company reconciles every day. Regulators require it: a payment company that can't show its books agree with its partners' books doesn't keep its licence.

## 2. The settlement report

Each provider sends a daily **settlement report**: a CSV of every credit it made on a business day (in reality usually over SFTP, sometimes through an API):

```
reference,provider_reference,account_number,amount,currency,status,processed_at
13b37edd-...,volta-wallet-6d9b20a84ec5,0241234567,1200,GHS,credited,2026-12-09T10:41:07+00:00
```

`reference` is **our transfer id**, which we sent with every credit (Bit 9). That shared reference is what makes line-by-line matching possible. Without one, you'd have to match on amount, account and time, which is slow and ambiguous.

### Importing: strict, whole, idempotent

- **Strict:** one bad line (`30.00` instead of `3000`, an empty reference, an unknown status) rejects the **whole file**. A half-imported report is worse than none: every payout in the missing half would look like a break.
- **Stored exactly as received,** with a SHA-256 fingerprint. Importing the same file twice stores it once.
- **Versions:** if the provider sends a corrected report for the same day, it's stored as a **new version**, and matching uses the newest. The old one is kept as evidence.
- **Append-only:** reports, report lines, runs and breaks can never be edited or deleted. A database trigger enforces this, reusing Bit 2's function.

## 3. Matching

`reconcile(provider)` compares **all** our payouts to that provider with **all** its report lines, **by reference**, not by date. Our completion time and the provider's processing time can fall on different business days. Matching by reference makes that harmless (`test_a_payout_reported_on_another_day_still_matches`).

**Every line the provider reports** is one of:

| Our side | Result |
|---|---|
| no payout with that reference | **unknown_to_us**: the provider paid something we never sent |
| amount or currency differs | **amount_mismatch** / **currency_mismatch** |
| transfer `reversed` | **paid_but_reversed**: we refunded the sender, but the receiver was paid. **Money lost** |
| transfer still `reserved` | **paid_but_not_completed**: a *warning*. Recovery will resolve it; the report is extra evidence |
| transfer `completed`, same amount | **matched** ✔ |
| reference appears twice | **duplicate_in_report** |

**Every completed payout of ours** that no report mentions is:
- **awaiting report** if completed less than 48 h ago (tomorrow's report may contain it);
- **missing_at_provider** after that: we think we paid, and the provider says it didn't. A customer is waiting for money.

**Totals:** our own settlement account balance must equal the sum of our completed payouts. If not, that's **ledger_inconsistent**: something changed our ledger outside the normal payout flow.

### Why line by line, not totals?

It's tempting to just compare "we paid out GHS 20.01, the provider says GHS 20.01". But two mistakes can cancel out. `test_matching_totals_can_hide_two_errors`: the provider **loses** a 10.01 payout and **over-reports** another by 10.01. The totals agree perfectly, yet there are two critical breaks.

## 4. Breaks, runs and alerts

Each run stores its counts and its own list of breaks. The open breaks are the latest run's, and history shows when each break appeared and disappeared. A break **disappears** when the cause goes away. For example, a corrected report arrives, or an awaiting payout appears in a later report.

`manage.py reconcile --provider volta-wallet` fetches today's report (or `--date`, or `--file`), imports it, reconciles and prints a summary. **It exits with status 1 if there are critical breaks**, so a scheduler (cron, Kubernetes CronJob) can alert a person. In real companies, a team investigates every critical break before money is **settled**, i.e. actually transferred between the companies' bank accounts.

## 5. Evidence

| Test or experiment | Result |
|---|---|
| Clean day: 3 paid, 1 rejected | matched 3, breaks 0; our total = their total = settlement balance |
| Fee deducted (1,000 → 950) | `amount_mismatch` |
| Bit 9's bug ("unknown = rejected") | `paid_but_reversed`; their total − our total = exactly the money lost |
| Provider paid something we never sent | `unknown_to_us` |
| Provider lost a record | awaiting report for 48 h, then `missing_at_provider` |
| Manual adjustment to the settlement account | `ledger_inconsistent` |
| Two offsetting errors | totals equal, **2 critical breaks** found |
| Corrected report re-sent | the break disappears; both versions kept |
| Bad files (wrong columns, `30.00`, empty reference, bad status, bad date) | rejected whole, with the line number; nothing stored |
| **Experiment: naive matching** ("reference in both lists = matched") | **6 tests failed**: the fee, the money lost, the waiting payout, the corrected report, the offsetting errors and the alert were all missed |
| Live: 3 payouts, then a fee and a stray payment at the provider | clean first run; second run: 2 CRITICAL breaks, exit code 1 |

The live run also showed "awaiting report 2": two Bit 9 payouts the restarted simulator had forgotten. After 48 h they'd become `missing_at_provider`, which is a real way providers' records go missing.

## 6. Known gaps

- **No break workflow.** Breaks are found and shown in the admin, but there's no "assign, investigate, resolve" process with notes. Real teams use one, often with automatic resolution rules.
- **The report isn't used to resolve payouts.** A report line is strong evidence for a `paid_but_not_completed` payout. Using it automatically is a policy decision (some companies do). We leave it to the status check.
- **Matching loads everything into memory.** That's fine for thousands of payouts, but millions would need SQL-side matching, or processing in date windows.
- **Only payouts (outgoing) are reconciled.** Incoming money (cash-in from agents, transfers from other providers) needs the same treatment.

---

## Check your understanding

1. All our earlier safeguards already exist. What can reconciliation catch that none of them can?
2. Why does one bad line reject the whole report instead of importing the good lines?
3. Why match by reference rather than by date? What goes wrong with date-based matching?
4. Why isn't a completed payout missing from today's report a break straight away?
5. Which break kinds are critical, and why is `paid_but_not_completed` only a warning?
6. Explain how two errors can hide behind matching totals. Make up your own example with different amounts.
7. Why are reports and breaks append-only, and why is an old report version kept after a correction?
8. **Try it:** start the simulator, make two payouts, then use its `/docs` page to `PATCH /_credits/{reference}` with `{"forget": true}` for one of them. Run `reconcile`. Then, in `manage.py shell`, run `reconcile("volta-wallet", now=timezone.now() + timedelta(days=3))` and compare the two results. Explain the difference.
