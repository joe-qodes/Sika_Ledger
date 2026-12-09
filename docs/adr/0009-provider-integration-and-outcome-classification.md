# ADR-0009: Provider calls are classified as ACCEPTED, REJECTED or UNKNOWN, and retried only against idempotent providers

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Transfers to other wallet operators and banks require HTTP calls to systems we don't control. Those calls can fail before processing, fail after processing, or time out while the provider is still working. In several of these cases the response gives no way to know whether the credit happened. A wrong assumption either pays twice or never pays.

## Decision

1. **Simulated providers run as a separate service** (`provider_sim/`, FastAPI), reached only over HTTP. They inject three failure modes (`fail_before`, `fail_after`, `slow`) with a seeded random generator, and expose a status-check endpoint.
2. **Three outcomes.** `providers.client.ProviderClient` classifies every call result:
   - **ACCEPTED** only on a success code with a readable "accepted" body.
   - **REJECTED** only on a definite refusal: a 4xx other than 408/429, or an explicit "rejected" body.
   - **UNKNOWN** for everything else: timeouts, connection failures, 5xx, 408, 429, unreadable bodies.
3. **Retries.** UNKNOWN is retried with the same reference, using exponential backoff with full jitter (`base × 2^(n−1)`, capped). REJECTED is never retried.
4. **Requirement on providers:** credits must be idempotent by our reference (the transfer id). Integration with a non-idempotent provider is refused.
5. Transport failures record when they happened: `not_connected`, `timeout` or `network_error`.

## Consequences

- **Good:** the client never reports a credit that didn't happen, and never reports "not credited" without a definite refusal. Verified against the simulator's ground truth over 150–300 credit chaos runs.
- **Good:** retries resolved most transient failures. In a 300-credit run, UNKNOWN fell from 71 (no retries) to 2 (3 attempts), with zero double credits.
- **Cost:** UNKNOWN can't be eliminated by retrying. A follow-up mechanism (status checks and a recovery job, Bit 9) is required, and transfers may stay unresolved for a while.
- **Cost:** a test-only HTTP server runs inside the test suite, adding about 8 s.

## Alternatives considered

- **Two outcomes (success/failure):** simpler, but forces timeouts into one bucket or the other. Shown by the chaos run to be wrong about half the time either way.
- **Mocking HTTP in tests:** faster, but hides real timeout and connection behaviour. That behaviour is what revealed the Windows connect-timeout difference.
- **Retrying without idempotency:** tested as an experiment by disabling the simulator's deduplication. A `fail_after` credit was paid three times.
