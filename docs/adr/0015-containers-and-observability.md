# ADR-0015: One container image, Compose for the whole system, and Prometheus metrics, JSON logs and request IDs

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Every process (API, relay, three consumers, webhook sender, recovery job, provider simulator) ran by hand on a developer machine, with `runserver`. Nothing measured what the system was doing: no metrics, no structured logs, no way to follow one request across processes. There was no evidence of how much load the system could take, or what would fail first.

## Decision

1. **One image for every process.**
   - A multi-stage `Dockerfile` (build wheels, then a slim runtime);
   - it runs as an unprivileged user (uid 10001), with static files collected at build time and served by WhiteNoise;
   - Gunicorn (gthread, 3 processes × 4 threads) runs the API.
   - Each Compose service runs the same image with a different command. CI builds the image and checks it doesn't run as root.
2. **Compose profiles.**
   - `docker compose up -d` still starts only infrastructure, so development and CI are unchanged.
   - `--profile app` adds the whole system, with its **own** database (`stack-db`) and topic (`stack.transfer-events`).
   - A one-shot `migrate` service runs before the others.
   - Secrets for the local stack come from `deploy/make_local_env.py` (git-ignored).
3. **Metrics** (`prometheus_client`) at `/metrics`, protected by a bearer token (`METRICS_TOKEN`).
   - **HTTP metrics** are labelled by **route pattern**, never raw path. Gunicorn's processes are combined with multiprocess mode.
   - **Business metrics** are read from the database when Prometheus scrapes: transfers by state, payouts, outbox lag, webhook backlog, suspense balance, open breaks. Worker processes need no metrics endpoints.
   - Prometheus (v3.16.0) has 5 alert rules; Grafana (13.4.0) gets a dashboard from the repository.
4. **Logs:** one JSON object per line in containers (`LOG_FORMAT=json`).
5. **Request IDs.**
   - A request ID comes from `X-Request-ID`, but only if the value is safe; otherwise a new one is generated. It is returned in the response.
   - It's stored in every outbox event, and consumers restore it while handling the event, so one ID follows a request across containers.
6. `/health/` and `/metrics` are exempt from the HTTPS redirect: internal callers use plain HTTP on the private network.
7. **`verify_ledger`** checks the invariants after load tests, migrations or incidents.

## Consequences

- **Good:** one command starts the whole system. The image is tested in CI.
- **Good:** "what is happening, and is the money right?" is answerable from a dashboard. One customer complaint can be traced by its request ID.
- **Cost:** a few database queries per scrape (every 5 s).
- **Cost:** consumer lag in Kafka itself isn't measured yet; the outbox lag stands in for it.
- **Compose is not production orchestration:** no rolling deploys, no multi-host. Kubernetes or a managed container service would replace it; the image and its health check carry over unchanged.

## Alternatives considered

- **One image per process:** more to build and scan, for no benefit, since they share all code.
- **Metrics endpoints in every worker:** more ports and scrape targets. The database already sees their work.
- **OpenTelemetry tracing:** richer (timings per step), and the request ID is the first step towards it. A later improvement.
- **Pushing metrics (StatsD):** Prometheus pulling makes "the target is down" itself visible.
