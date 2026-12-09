# ADR-0008: Transfers as a persisted state machine, with money in flight held in a suspense account

- **Status:** Accepted; amended by ADR-0016 (the suspense account is now 16 shards)
- **Date:** 2026-12-09
- **Changes:** the transfer API contract from ADR-0007 (see Consequences)

## Context

Bit 5 executed a transfer in a single database transaction. Transfers to external providers (Bits 7–9) involve slow, unreliable network calls that can't be part of a database transaction, and must not run while row locks are held. A crash between "money taken" and "money delivered" must leave a state that is well-defined, visible and recoverable.

## Decision

1. A `Transfer` model with states `initiated → reserved → completed | reversed`, and `initiated → failed`. Completed, reversed and failed are final.
2. Each state corresponds to a ledger position. Reserving moves money from the sender to `suspense:transfers` (a new `suspense` account kind). Completing moves it from suspense to the receiver; reversing moves it back to the sender.
3. Each transition is a separate durable transaction (a recovery point). It locks the transfer row (`FOR UPDATE OF` the transfer only), checks the state, writes the ledger entry, updates the state, and records a `TransferEvent`.
4. Transitions are idempotent: repeating a completed step is a no-op; an impossible step raises `InvalidTransition`.
5. PostgreSQL enforces:
   - state/ledger agreement (CHECK);
   - allowed transitions, and immutability of amount, accounts, currency and linked entries (`BEFORE UPDATE` trigger);
   - no deletes, and append-only events.
6. New invariant INV-7: suspense balance = sum of `reserved` transfer amounts (`find_suspense_mismatch()`).
7. Global lock order: transfer row, then account rows by id.

## Consequences

- **Good:** a crash at any point leaves a well-defined state with money accounted for; work resumes by calling the next step again.
- **Good:** the API can resume an unfinished transfer when a client retries with the same idempotency key.
- **Good:** full audit history per transfer.
- **API change:** insufficient funds now returns `201` with `status: failed` instead of `422`, because a transfer record exists. Transfer ids are UUIDs. `GET /v1/transfers/<id>` is restricted to the creating client.
- **Cost:** two ledger entries per transfer instead of one.
- **Cost:** `suspense:transfers` is locked by every transfer (a hot account; to be measured in Bit 13).
- **Gap:** without a recovery job, a transfer abandoned mid-way (no client retry) stays non-final. INV-6 depends on Bit 9.

## Alternatives considered

- **Keep one transaction per transfer:** impossible once external calls are involved.
- **Holds without moving money** (a "reserved amount" column subtracted from the available balance): avoids the suspense account, but money in flight wouldn't appear in the ledger, and every balance check would need to account for holds. Moving money to suspense keeps the ledger the single source of truth.
- **Per-transfer suspense accounts:** removes the hot-account contention, at the cost of creating an account per transfer. Deferred until measurements justify it.
- **A workflow engine (e.g. Temporal):** powerful, but hides the very mechanics this project is meant to demonstrate.
