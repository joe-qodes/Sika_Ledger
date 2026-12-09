# Bit 13: Containers, observability and load testing

**Goal:** run the whole system the way it would run in production, **see** what it's doing, then push it until something breaks, and find out *what* and *why*.

Code: `Dockerfile`, `compose.yaml`, `config/gunicorn.conf.py`, `deploy/`, the `observability` app, `ledger/.../verify_ledger.py`, `loadtest/`, sharded suspense in `transfers/services.py`. Tests: `tests/test_observability.py`, plus the sharding tests in `tests/test_transfers.py`. Decisions: ADR-0015, ADR-0016. Results: `loadtest/README.md`.

---

## 1. Containers

A **container image** is a sealed package: our code, Python and every library, built once and run identically anywhere. "Works on my machine" stops being an excuse.

**One image, many processes.** The API, relay, consumers, webhook sender, recovery job and simulator all share our code, so they share one image. Each Compose service starts it with a different command.

The `Dockerfile` does three things worth knowing:
- **Multi-stage build.** The first stage builds the libraries; the final image only receives the results. Build tools never ship.
- **A non-root user.** If someone breaks into the process, they aren't root inside the container. CI checks this.
- **Gunicorn, not `runserver`.** Several processes × several threads, timeouts, and graceful shutdown. `runserver` is for development only.

**Compose profiles** keep two worlds apart:
- `docker compose up -d`: just PostgreSQL and Redpanda, for development (unchanged);
- `docker compose --profile app up -d`: the whole system (11 long-running containers), with **its own database and topic**.

I separated them after noticing the stack would otherwise have filled your development database with load-test data. Its different encryption key couldn't have read your stored webhook secret anyway.

**Secrets aren't in the image or the repository.** `deploy/make_local_env.py` generates them on each machine into a git-ignored file. The image build uses obvious placeholders (`build-only`), only so settings can load during `collectstatic`.

## 2. Observability: metrics, logs, traces

*Monitoring* tells you **that** something is wrong. *Observability* lets you ask **why**, without shipping new code. There are three pillars:

### Metrics (Prometheus)

Numbers over time. Prometheus **pulls** `/metrics` every 5 seconds. Two kinds:
- **HTTP metrics**, counted as requests happen: request counts by route and status, and a **latency histogram**. A histogram gives percentiles: p99 means "1 in 100 customers waits at least this long". Averages hide that pain.
- **Business metrics**, read from the database at scrape time: transfers by state, payouts, outbox lag, money in suspense, reconciliation breaks.

**Labels must have few possible values.** The experiment labelled requests with the raw path: **1,000 requests created 17,000 time series**, against 17 with the route pattern. With millions of transfer IDs, Prometheus would run out of memory. This is called *cardinality explosion*.

**Alerts** (`deploy/prometheus/alerts.yml`) fire on what hurts customers or money:
- more than 1% 5xx errors;
- p95 over 500 ms;
- the outbox stuck for 60 s;
- a payout needing review;
- a reconciliation break.

Not "CPU is busy".

**Grafana** draws the dashboard, which is loaded from the repository (`deploy/grafana/`), so it's versioned like code. Open http://localhost:3000 while the stack runs.

### Logs (structured)

One **JSON object per line**: `{"level": "INFO", "route": "v1/transfers", "status": 202, "duration_ms": 41.3, "request_id": "..."}`. A log platform can then *count and filter* by field, instead of you searching text.

### Traces (request IDs)

Every request gets an ID (or keeps the caller's, if it's safe). The ID goes back in the `X-Request-ID` header, **into every event the request causes**, and consumers **restore it** while handling those events. In the demo, `demo-payout-1` appeared in logs from **four containers**, including the outgoing call to the provider. That's the core idea of distributed tracing; OpenTelemetry adds timings per step.

**A caller's ID is accepted only if it's short and plain.** Otherwise someone could inject fake log lines (`x"\n{"level":"FAKE"...`).

## 3. Load testing

`loadtest/run.py` runs 1, 5, 10, 20, then 40 simulated clients, each sending transfers back to back. While it runs, it asks PostgreSQL what every busy session is **waiting on**.

### What happened

| | 1 suspense account | 16 shards |
|---|---|---|
| Plateau | ~32 transfers/s | ~58 transfers/s |
| p99 with 40 clients | 2.76 s | 1.43 s |
| Main wait | the suspense row lock | writing the WAL to disk |

**Reading a plateau.** Once throughput stops growing, extra clients only **queue**. Little's law makes that exact: *waiting time = clients ÷ throughput*. 40 ÷ 32.9 = 1.2 s, which is the measured p50 of 1.19 s.

**Finding the cause, not guessing it.** I predicted the suspense account in Bit 12. The database confirmed it: **1,905 of 1,905** queued row-lock samples were on `suspense:transfers`. Every transfer passes through it, and PostgreSQL lets one transaction at a time hold its lock.

**The fix: sharding (ADR-0016).** 16 suspense accounts, chosen by transfer ID. `complete` and `reverse` find the shard **from the ledger itself** (the reserve entry's postings), not by recomputing it, so changing the shard count can never strand money.

**The experiment.** I made `complete` recompute the shard, and a test changed the shard count mid-flight. The ledger ended with **+3,000 in shard 08 and −3,000 in shard 00**. The **total was still 0**, so my first version of the test would have passed. The test now checks every shard individually. *A sum of zero can hide two wrongs.*

**The bottleneck moved:** now it's PostgreSQL's write-ahead log. Every commit must be on disk before we say "done", and each transfer makes about 4 commits. That's the right place to stop: the next steps are hardware, or redesigning internal transfers. The one thing **never** to do is `synchronous_commit = off`. It's faster *because* it acknowledges transfers a crash can forget.

**Was the money right?** After 9,855 transfers: `verify_ledger` passed all invariants, with zero 5xx errors and an empty outbox. A fast system that loses money is worthless.

## 4. Smaller lessons from this bit

- **The HTTPS redirect would have broken health checks and Prometheus.** Internal callers use plain HTTP, so `/health/` and `/metrics` are exempt.
- **Django logs each 4xx a second time, after our middleware has finished,** so without a request ID. Our own line already has the status, so Django's logger now only reports 5xx.
- **Grafana downloaded plugins from the internet at every start.** A monitoring stack shouldn't depend on the internet, so that's disabled.
- **A Bit 12 CI step had lost its line break,** because a script edit turned `\` + newline into spaces. I fixed it with the editor and validated the YAML, and found the same trap with a regex in this bit. Multi-line edits are fragile in scripts.

---

## Check your understanding

1. Why does one image serve eight different processes? What does the multi-stage build keep out of the final image, and why does it run as a non-root user?
2. What's the difference between `docker compose up -d` and `docker compose --profile app up -d`? Why does the stack have its own database?
3. Why must metric labels have a small, fixed set of values? What did the experiment show?
4. Why do business metrics come from the database, rather than from counters inside each worker?
5. Follow a request ID from the API to the payout consumer. Where is it stored, and where is it restored? Why reject unusual caller-supplied IDs?
6. Explain the plateau using Little's law. With 20 clients at 57.5 transfers per second, what p50 do you expect? Check it in the table.
7. Why do `complete` and `reverse` read the shard from the reserve entry instead of recomputing it? What did the experiment show, and why did the test have to check each shard separately?
8. The bottleneck is now WAL writes. Name two acceptable ways to raise throughput further, and explain why `synchronous_commit = off` is not acceptable for a ledger.
