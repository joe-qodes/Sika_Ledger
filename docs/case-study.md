# Case study: building a payment switch that can prove it never loses money

*Sika Ledger: a learning and portfolio project, built in 15 steps ("bits"), December 2026. All providers are simulated.*

## The problem

In Ghana, mobile money is how people get paid, pay rent and send money home. A **payment switch** sits between providers, moving money from a wallet at one provider to a wallet or bank at another. Every hop can fail, time out, or be retried. The hardest question in the field is this one:

> We asked another provider to credit Kofi, and the request **timed out**. Did Kofi get paid?

If we guess "no" and retry, Kofi may be paid twice. If we guess "yes", he may never be paid. **You can't know from the timeout.** This project is about building a system that never has to guess, and can **prove** afterwards that every pesewa is accounted for.

## What I built

| Layer | In one line |
|---|---|
| Ledger | Double-entry and append-only. Money is integers (pesewas). Invariants are enforced **in PostgreSQL**, not just in Python. |
| Transfers | A persisted state machine with a suspense account, so a crash at any step leaves a well-defined state that can be resumed. |
| API | REST, with API keys (hashed), idempotency keys, rate limits and velocity rules. |
| Providers | A client that classifies every call as ACCEPTED, REJECTED or **UNKNOWN**, and never treats UNKNOWN as a failure. |
| Events | A transactional outbox → Redpanda (Kafka) → idempotent consumers. |
| Safety nets | A recovery job; daily reconciliation against providers' settlement reports. |
| Clients | HMAC-signed webhooks with retries, and protection against SSRF. |
| Operations | One Docker image, Prometheus + Grafana, JSON logs, request IDs, a threat model. |

About 5,100 lines of application code, 280 tests (92% coverage, enforced in CI), 17 architecture decision records.

## Five decisions, and the evidence for each

I tried never to claim a design was right because it sounded right. For each important decision, I **broke the code on purpose** and showed the tests catch it.

**1. Lock the account rows before checking balances (Bit 4).** Without locks, 10 simultaneous GHS 30 transfers from a wallet holding GHS 100 **all succeeded, leaving it at −GHS 200**. A database constraint then stopped the overdraft, but with raw errors. Row locks taken in a fixed order made the checks correct, and refusals clean. Locking in the wrong order produced a deadlock, which the tests also caught.

**2. UNKNOWN is never refunded (Bit 9).** I changed the code to treat UNKNOWN as rejected, then ran 30 payouts against a flaky provider. **6 were refunded although the provider had paid them: 20% of the money lost.** The real design checks the status instead, and sends anything unresolved after 24 hours to a human.

**3. The outbox marks an event published only after the broker confirms it (Bit 8).** Marking it first, with the broker down, **lost all 3 events**. Without row locks, two relays sent **36 messages for 18**. Consumers deduplicate, so at-least-once delivery is safe.

**4. Check limits under the lock, not before it (Bits 12 and 14).** Counting "transfers so far", then allowing one more, is a race. In the experiment, **7, 10 and 7 of 10 simultaneous transfers got through a limit of 3** (three runs). The same mistake in the rate-limit counter counted 10 requests as `1, 1, 1, 1, 1, 2…`.

**5. Shard the suspense account (Bit 13).** See the load test below.

## Measuring instead of guessing

**Load test.** Throughput stopped at **~32 transfers per second** however many clients I added, while latency grew in proportion (Little's law). PostgreSQL showed that **every one of 1,905 queued lock waits was on one row: the single suspense account**, which every transfer passes through. Splitting it into 16 shards gave **~58 per second (1.8×), with p99 latency halved**. The bottleneck moved to disk commits.

**Chaos test.** Under load, I hard-killed the API, the payout consumer, the event relay and **the database itself**. Within 74 seconds, every transfer had finished:
- no acknowledged transfer was lost;
- 40 retried payout requests produced exactly 40 payouts;
- the provider's balance matched ours to the pesewa;
- reconciliation was clean.

**Property-based tests.** Hypothesis generates random sequences of transfers, and checks the ledger against a simple model. My first version **missed a planted off-by-one bug**: random amounts rarely land on a boundary. After I aimed the generator at "balance ± 2", it found the bug and shrank it to one line: *a wallet with GHS 0 sends 1 pesewa*.

## What I didn't achieve, and why

I set two performance targets in week one, before measuring anything: 200 transfers per second, and p99 under 100 ms at 100 per second. **I met neither.** The system peaks around 58–70 per second on a laptop with Docker Desktop, because each transfer makes about 4 durable commits, and that disk is slow to flush.

There is a one-line setting (`synchronous_commit = off`) that would close most of the gap. I chose not to use it. It's faster precisely because it acknowledges transfers that a crash can then forget, and for a ledger that is lost money. The honest levers are listed in the load-test report.

The threat model also lists what isn't protected. Most importantly, **any API client can debit any wallet it names**. That's acceptable for one trusted operator, but not for third parties.

## Bugs the process caught

Some of the best lessons were mistakes found before they shipped:
- **CI would have failed** on the HTTPS redirect (35 tests). I found it by running the suite with CI's settings locally.
- **A test that checked only a total** would have hidden +3,000 in one suspense shard and −3,000 in another.
- **The final review found three gaps:** FR-11's velocity rules had never been built; property tests promised in week one didn't exist; two recovery paths had no tests.
- **A flaky test** led to two production bugs:
  - the containerised stack shared Kafka consumer-group names with development;
  - workers ignored SIGTERM, which **left every consumer group stalled for 20+ seconds after each restart**.

## What I'd do next

1. **Wallet ownership and customer authorisation (PIN/OTP)** before any third-party access (threat model R1).
2. **One transaction for internal transfers**, and a faster disk, for throughput.
3. **OpenTelemetry tracing**, building on the request IDs.
4. **A real deployment:** a TLS proxy, a secrets manager, managed PostgreSQL, multi-node Kafka.

## Where to look

- [README](../README.md): run it in five minutes.
- [Architecture](architecture.md): components, flows, invariants.
- [Requirements](requirements.md): each one marked met or not met, with evidence.
- [ADRs](adr/): 17 decisions, with context and alternatives.
- [Threat model](security/threat-model.md) and [load and chaos tests](../loadtest/README.md).
- [Journal](journal.md): what happened in each bit, including the problems.
