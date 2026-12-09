# Load testing

`run.py` sends transfers between 200 funded wallets at several concurrency levels. It reports throughput, latency percentiles, and what PostgreSQL sessions were waiting on.

## Running it

```bash
python deploy/make_local_env.py                       # once: secrets for the local stack
RATE_LIMIT_TRANSFERS_PER_MINUTE=1000000 VELOCITY_HOURLY_TRANSFERS=1000000 docker compose --profile app up -d --build --wait
docker compose exec -T api python manage.py shell -c "$(cat loadtest/seed.py)"   # prints a key
python loadtest/run.py --key sk_... --concurrency 1 5 10 20 40 --seconds 20
docker compose exec -T api python manage.py verify_ledger                        # money still right?
```

The rate limit and velocity rule are raised **only for the test**. With the normal limits (60 transfers per minute per client, 30 per hour per wallet), the test would just be measuring the limiters.

## Results (2026-12-09)

**Setup:** a Windows 11 laptop with Docker Desktop. Gunicorn ran 3 processes × 4 threads, against one PostgreSQL 17 container. The load generator ran on the same machine. Internal transfers of GHS 1.00.

### Baseline: one suspense account

| Concurrency | tx/s | p50 ms | p95 ms | p99 ms | Top wait |
|---:|---:|---:|---:|---:|---|
| 1 | 13.8 | 76 | 88 | 122 | WAL sync (disk) |
| 5 | 36.2 | 131 | 212 | 251 | row locks |
| 10 | 30.6 | 222 | 829 | 1,196 | row locks |
| 20 | 31.7 | 529 | 1,405 | 1,877 | row locks |
| 40 | 32.9 | 1,189 | 2,288 | 2,762 | row locks |

- **Throughput plateaued at about 32 per second.** Past that point, latency grew in proportion to concurrency. That's Little's law: 40 clients ÷ 32.9 per second ≈ 1.2 s wait.
- **Every one of 1,905 sampled lock waits was on one row, `suspense:transfers`.** Every transfer moves money into and out of it.

### After sharding suspense into 16 accounts (ADR-0016)

| Concurrency | tx/s | p50 ms | p95 ms | p99 ms | Top wait |
|---:|---:|---:|---:|---:|---|
| 1 | 15.1 | 75 | 89 | 112 | WAL sync (disk) |
| 5 | 69.8 | 68 | 108 | 129 | running / WAL |
| 10 | 56.0 | 170 | 266 | 322 | WAL write |
| 20 | 57.5 | 332 | 554 | 620 | WAL write |
| 40 | 58.5 | 653 | 1,211 | 1,431 | WAL write |

- **Throughput rose by about 1.8×, and p99 halved.** Lock waits fell from 1,905 samples on 1 row to 144 samples spread over 37 rows.
- **The bottleneck moved to writing the WAL to disk.** That's the next limit: every transfer makes about 4 commits (create, reserve, complete, idempotency record), and each must reach the disk.
- **After 9,855 transfers:** all invariants hold, there were zero 5xx errors, and the outbox never lagged more than 0.52 s.

### Caveats

- One laptop, with Docker Desktop's virtual disk, which is slow at `fsync`. A server with an NVMe disk would be several times faster.
- The load generator competed with the system for the same CPU.
- These numbers show **where** the system breaks and **why**, which is what a load test is for. They aren't a capacity promise.
- At this level the single load-test API client's rate-limit counter is itself a hot row: 15% of lock waits. Real traffic comes from many clients, each with its own counter.

### Next levers, in order (not done)

1. **One transaction for internal transfers.** Reserve and complete together would mean fewer commits, but it gives up the uniform state machine (ADR-0008).
2. **Faster disk, and PostgreSQL group commit** (`commit_delay`).
3. **More suspense shards** (fewer collisions at high concurrency).
4. **Never `synchronous_commit = off`.** It would multiply throughput, by acknowledging transfers that a crash can then forget. For a ledger that's lost money.

## Chaos experiment (Bit 14)

```bash
python loadtest/chaos.py --key sk_...
```

While 8 clients send internal transfers and a 9th sends 40 payouts (retrying with the same idempotency key, like a real app), it SIGKILLs the **api**, the **payout consumer**, the **relay**, then **the database**, and starts each again. Result on 2026-12-09 ([results/chaos.txt](results/chaos.txt)):
- 776 internal transfers and 40 payouts were acknowledged; 0 were unfinished 74 s after start.
- All 7 checks passed: final states; no acknowledged transfer lost; 40 payouts for 40 requests; the provider received exactly our accepted total; invariants hold; reconciliation clean.
- The recovery job sent 16 payouts orphaned by the consumer kill. Five workers crashed when the database died, and Docker restarted them. No reconnection code was needed (crash-only design).
