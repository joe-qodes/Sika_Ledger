# ADR-0012: Daily reconciliation of payouts against provider settlement reports, matched line by line by reference

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Internal safeguards (Bits 1–9) only check our records against our own rules. Discrepancies with providers (fees, lost or extra payments) and bugs in our own payout logic can only be detected by comparing our records with the provider's. Providers send daily CSV settlement reports.

## Decision

1. **Import strictly.** One malformed line rejects the whole file. Reports are stored as received, with a SHA-256 (same file = one report). Corrected reports for a day are new versions, and the newest is used.
2. **Match by our transfer id** (sent as the credit reference), across all report dates, not per date. Every report line and every completed payout is classified as matched, awaiting report (completed under 48 h ago), or a break.
3. **Break kinds:** unknown_to_us, amount_mismatch, currency_mismatch, paid_but_reversed, duplicate_in_report, missing_at_provider and ledger_inconsistent (critical); paid_but_not_completed (warning).
4. **Each run stores its own breaks.** The latest run's breaks are the open ones. Reports, lines, runs and breaks are append-only (database trigger).
5. **`manage.py reconcile`** exits non-zero on critical breaks, for alerting.

## Consequences

- **Good:** detects provider-side and our-side errors, including offsetting errors that totals would hide. Every break kind is reproduced in a test against the simulator.
- **Good:** timing differences (different business days, late reports) don't produce false breaks.
- **Cost:** a 48-hour blind spot before missing payouts are flagged.
- **Cost:** a run recomputes everything, so it grows with history (to be windowed later).
- **Not done:** break investigation workflow; automatic resolution of payouts from report evidence; reconciliation of incoming funds.

## Alternatives considered

- **Totals only:** cheap, but offsetting errors cancel out (shown by a test).
- **Per-day matching:** produces false breaks whenever the provider's business day differs from ours.
- **Tolerant import** (skip bad lines): produces false `missing_at_provider` breaks for the skipped lines, and hides a provider's file problems.
- **Mutable break records with a status:** convenient for a workflow, but loses the history of when breaks appeared. Can be added later on top of immutable runs.
