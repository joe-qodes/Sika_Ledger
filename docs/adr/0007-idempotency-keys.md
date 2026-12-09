# ADR-0007: Idempotency keys stored in the same transaction as the ledger entry

- **Status:** Accepted
- **Date:** 2026-12-09
- **Amends:** ADR-0005 (adds `record_entry` for composing an entry with other writes)

## Context

Clients retry requests after timeouts and network errors, and can't know whether the original request was processed. Without protection, a retry can move money twice (violating INV-5). The protection must also hold when several retries arrive at the same instant, and when the server crashes partway through a request.

## Decision

1. `POST /v1/transfers` requires an `Idempotency-Key` header (1–255 characters), scoped per API client.
2. `api.idempotency.run_once()` opens the outermost `transaction.atomic(durable=True)` and, inside it:
   - claims the key with `INSERT … ON CONFLICT (client_id, key) DO NOTHING RETURNING id`;
   - if no row is returned, replays the stored response (or returns `422 idempotency_key_reused` if the request fingerprint differs);
   - otherwise runs the operation and stores its status and body in the same record.
3. The ledger offers `record_entry()`, which writes an entry inside a transaction owned by the caller, so the entry and the idempotency record commit together. `post_entry()` stays the default for everyone else.
4. Business refusals (`422`) are stored and replayed like successes; malformed requests (`400`) are rejected before the key is claimed and aren't stored; crashes roll back the claim.
5. The request fingerprint is the SHA-256 of the path and the canonical (key-sorted) JSON body.

## Consequences

- **Good:** money moves at most once per key, including under concurrent retries (tested with 10 simultaneous identical requests) and crashes (tested by failing after the entry is written).
- **Good:** no "in progress" state to clean up after a crash: an uncommitted claim simply disappears.
- **Cost:** a duplicate request waits for the original's transaction to finish. Acceptable while transfers are fast.
- **Cost:** the whole request runs in one transaction, which won't work once transfers call slow external providers. Bit 6 onwards must introduce persisted states and recovery points.
- **Limitation:** replayed bodies are equal but not byte-identical (`jsonb` reorders keys). Keys don't expire yet.

## Alternatives considered

- **Check-then-insert** (`SELECT`, then `INSERT`): tested as an experiment. Concurrent retries all passed the check; 9 of 10 failed with unique-constraint errors (HTTP 500) instead of receiving the stored response.
- **Separate "started" record committed first** (Stripe-style recovery points): needed for multi-step operations with external calls, but unnecessary complexity while a transfer is a single local transaction. Revisit in Bits 6–9.
- **Idempotency in a cache such as Redis:** the key and the money would live in two systems that can disagree after a crash.
