# ADR-0011: Payouts are dispatched asynchronously, resolved by status checks, and never reversed without a definite rejection

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Transfers to customers of other providers need a call to that provider. The call is slow and can end UNKNOWN (ADR-0009). The transfer must stay consistent with what the provider actually did, through crashes, duplicate deliveries and unanswered requests. INV-6 (every transfer reaches a final state) was still open from ADR-0008.

## Decision

1. **Data model.** A payout transfer is a normal `Transfer` whose destination is `settlement:<provider>`. A `Payout` row (one-to-one) stores the provider, the account number and the provider-side status: `pending`, `unknown`, `accepted`, `rejected` or `needs_review`.
2. **Asynchronous dispatch.** The API creates the transfer and payout, reserves the money, and returns `202`. The payout worker (`consume_payouts`) sends the credit on the `transfer.reserved` event. No database transaction is held during the call.
3. **Outcome handling.**
   - ACCEPTED → complete the transfer. REJECTED → reverse it.
   - UNKNOWN → schedule a status check, with exponential backoff capped at 30 minutes.
   - A check answering "not found" → `pending`, which is re-sent with the same reference.
4. **No reversal without a definite rejection.** A payout unresolved for 24 hours goes to `needs_review`, for a human; it is never reversed automatically.
5. **Idempotency by state** instead of an inbox:
   - decided payouts are never re-sent or overwritten (row lock in `record_result`, plus a database trigger);
   - providers must deduplicate by reference;
   - `complete` and `reverse` are idempotent.
6. **The recovery job** (`recover_transfers`, every 30 s) resumes stale `initiated` transfers, completes stale internal `reserved` ones, finishes decided payouts, checks `unknown` ones, and sends `pending` ones.

## Consequences

- **Good:** a chaos run (30 payouts with 50% injected failures) ended with every transfer final, and the ledger matching the provider transfer by transfer, with nothing paid twice.
- **Good:** payouts complete even if the event system is down, because the recovery job sends `pending` payouts.
- **Cost:** money can stay in suspense for hours (unresolved unknowns), and some payouts need human review.
- **Cost:** one more long-running process (the recovery job), and an API status code clients must handle (`202`).
- **Measured risk of the alternative:** treating UNKNOWN as REJECTED reversed 6 of 30 payouts the provider had paid (20% of the money lost).

## Alternatives considered

- **Synchronous dispatch inside the API request:** simpler for clients, but ties API latency and availability to the slowest provider, and still needs recovery for timeouts.
- **Auto-reverse after a deadline:** what many naive systems do. It loses money whenever the provider did credit. Rejected; see the experiment.
- **Inbox-based deduplication for the payout worker:** would need the provider call inside the inbox transaction, holding it open across the network.
- **A workflow engine (e.g. Temporal):** provides timers and retries, but hides the mechanics this project demonstrates.
