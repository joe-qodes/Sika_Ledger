# ADR-0017: Velocity rules per customer wallet, checked under the wallet's row lock

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

FR-11 asks for "velocity (fraud) rules and per-client rate limits". Bit 12 built the rate limits (per API client) but not the velocity rules (per customer wallet). The gap was found in the Bit 14 review of the requirements.

The difference matters:
- **Rate limits** protect *our service* from a misbehaving client.
- **Velocity rules** protect *a customer* from someone who has stolen their phone, PIN or a client's API key. They cap how fast a wallet can be emptied.

## Decision

1. **Two rules per customer wallet:**
   - at most **GHS 20,000 sent in 24 hours** (`VELOCITY_DAILY_PESEWAS`);
   - at most **30 transfers per hour** (`VELOCITY_HOURLY_TRANSFERS`).

   Both are configurable. Only `reserved` and `completed` transfers count: failed and reversed ones moved no money. System accounts are not limited.
2. **Checked in `reserve`, after `record_entry`, inside the same savepoint.**
   - At that point the source wallet's row is locked, so a simultaneous transfer from the same wallet waits, then counts this one.
   - If a rule fails, the savepoint undoes the entry, and the transfer becomes `failed` with reason `velocity_limit`.
3. **Every block is audited** (`transfer.velocity_blocked`, with the rule) for fraud review.
4. **An index on `(source, created_at)`** keeps the check cheap.

## Consequences

- **The API needs no change:** a blocked transfer is reported like insufficient funds (`status: failed`, `failure_reason: velocity_limit`).
- **The check is race-free without a new lock.** The experiment moved the check *before* the lock: 7, 10 and 7 of 10 simultaneous transfers got through a limit of 3. In its proper place, exactly 3 do.
- **Load tests must raise the limits,** or they only measure the rules.
- **Limits are global,** not per customer tier (real providers vary them by KYC level). The window is by creation time and fixed, not per calendar day.

## Alternatives considered

- **Check in the API before creating the transfer:** a race (see the experiment), and it misses transfers created by other paths.
- **An advisory lock per wallet:** works, but is an extra lock to reason about. The row lock we already take is enough.
- **A rules engine or ML scoring:** the real-world next step. The place to call it (under the lock, before money moves) stays the same.
