# ADR-0016: Shard the suspense account into 16 accounts

- **Status:** Accepted (amends ADR-0008)
- **Date:** 2026-12-09

## Context

ADR-0008 moves every transfer's money through one account, `suspense:transfers`. Posting to an account locks its row, so every transfer in the system queued for that one lock.

In the load test (`loadtest/README.md`), throughput stopped at **~32 transfers per second** at any concurrency. **Every one of 1,905 sampled lock waits was on that single row.** This is the "hot account" problem.

## Decision

- **16 suspense accounts:** `suspense:transfers:00` to `:15`.
- **`reserve`** puts a transfer's money in shard `transfer.id.int % 16`. Shard accounts are created on first use.
- **`complete` and `reverse` take the money out of the shard that `reserve` used,** read from the reserve entry's postings. It is **not** recomputed from the ID, so changing `SUSPENSE_SHARDS`, or transfers reserved before sharding, can never strand money.
- **INV-7** now compares the **sum** of all suspense accounts (the shards, plus the original account) with the total of reserved transfers. The metric `sika_suspense_balance_pesewas` sums them too.

## Consequences

- **Measured:** throughput ~32 → ~58 transfers per second (1.8×); p99 at 40 clients 2.76 s → 1.43 s. Lock waits fell from 1,905 samples on 1 row to 144 over 37 rows. The bottleneck moved to WAL disk writes.
- **"Money in flight" is now a sum,** not one balance. Tests check every shard individually, because a total of 0 can hide +X in one shard and −X in another. The experiment showed exactly this.
- **Some collisions remain:** 20 concurrent transfers over 16 shards still collide sometimes (the birthday problem). The shard count can be raised safely.
- **No migration:** existing reserved transfers finish against the original account.

## Alternatives considered

- **Skip suspense for internal transfers** (one transaction, wallet to wallet): faster still, but breaks the uniform state machine and the recovery model of ADR-0008/0011.
- **Don't lock suspense (no running balance, sum the postings instead):** removes the lock, but INV-7 and balance checks become expensive scans.
- **Shard by source wallet:** uneven, because a busy merchant would get its own hot shard.
