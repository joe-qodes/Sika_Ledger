# ADR-0010: Transfer events are published through a transactional outbox, at least once, to idempotent consumers

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Other components (notifications now; provider dispatch, reconciliation and analytics later) must react to transfer state changes. Writing to PostgreSQL and then sending to a message broker is a dual write: no transaction covers both, so a crash can lose an event, or announce a change that was rolled back.

## Decision

1. **Broker:** Redpanda (Kafka protocol), pinned to v26.3.1 in `compose.yaml`; client `confluent-kafka`. Topic `transfer-events`, 3 partitions, keyed by transfer id.
2. **Outbox:** each transfer state change inserts an `OutboxMessage` in the same transaction as the change (`_record_history`). `publish_event()` refuses to run outside a transaction.
3. **Relay** (`relay_outbox`):
   - selects unpublished rows in id order with `FOR UPDATE SKIP LOCKED`;
   - publishes with `acks=all` and an idempotent producer, waiting for every confirmation;
   - then marks them published in the same transaction.

   Delivery is **at least once**. One relay is run, to preserve per-transfer order.
4. **Inbox:** consumers record `(consumer, event_id)` with `INSERT ... ON CONFLICT DO NOTHING`, in the same transaction as their work. Offsets are committed manually, only after that transaction commits.
5. **Tests:** broker-dependent tests are marked `kafka`. They skip locally without a broker, and fail in CI (`KAFKA_REQUIRED=1`), where Redpanda is started from `compose.yaml`.

## Consequences

- **Good:** no lost events and no events for rolled-back changes. Shown by tests, and by experiments that broke each guarantee in turn.
- **Good:** consumers are decoupled from transfers. A slow or failed consumer doesn't affect payments.
- **Cost:** duplicates are normal, and every consumer must be idempotent.
- **Cost:** two more processes to run (the relay and each consumer), plus a broker.
- **Cost:** the relay holds a transaction open during the broker call. This is acceptable because it locks only outbox rows.
- **Gaps:** no clean-up of published outbox rows; no event schema versioning; single-node development broker.

## Alternatives considered

- **Send to the broker directly after commit:** loses events on crash (the dual-write problem).
- **Distributed transactions (two-phase commit) across PostgreSQL and the broker:** Kafka doesn't take part in XA transactions; heavy and fragile.
- **Change data capture** (Debezium reading the PostgreSQL write-ahead log): no relay code, and the outbox could even be skipped. But it adds Kafka Connect, and is harder to see and learn from. It's a reasonable production upgrade.
- **PostgreSQL `LISTEN/NOTIFY` or a database-backed queue only:** simpler, but no durable, replayable log for multiple independent consumers.
