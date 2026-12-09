# Sika Ledger

A double-entry ledger and interoperable payment switch that moves money between simulated mobile-money wallets and banks, without ever losing or duplicating a pesewa, even when parts of the system fail mid-transfer.

> **Status:** Bit 13 of 14 (containers, observability, load testing). Learning and portfolio project; all providers are simulated.

## Quickstart (Windows, PowerShell)

Requires Python 3.13+, and Docker Desktop running.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
docker compose up -d --wait          # start PostgreSQL and Redpanda
.venv\Scripts\python manage.py migrate
.venv\Scripts\python -m pytest       # run the tests
.venv\Scripts\python manage.py seed_demo   # demo accounts and transfers
.venv\Scripts\python manage.py runserver   # then open http://127.0.0.1:8000/health/
```

## Using the API

```powershell
.venv\Scripts\python manage.py create_api_client "My app"   # prints a key once
```

```
POST /v1/transfers
Authorization: Bearer sk_...
Idempotency-Key: <unique per intended transfer; reuse only when retrying it>
Content-Type: application/json

{"source": "wallet:ama", "destination": "wallet:kofi", "amount": 3000, "currency": "GHS"}
```

Amounts are integers in pesewas (3000 = GHS 30.00). The response is the transfer, with a `status` of `completed` or `failed` (e.g. `failure_reason: insufficient_funds`). Retrying with the same key never moves money twice: it returns the same transfer (resuming it if an earlier attempt was interrupted), with `Idempotent-Replayed: true`.

```
initiated ──► reserved ──► completed
    │             └──────► reversed
    └──► failed
```

`GET /v1/transfers/<id>` returns a transfer you created; `GET /v1/accounts/<code>` returns an account's balance. Details: [Bit 5 notes](docs/notes/bit-05-transfer-api.md), [Bit 6 notes](docs/notes/bit-06-transfer-state-machine.md).

## Payouts to other providers

Send money to a customer of another provider by giving `payout` instead of `destination`:

```json
{"source": "wallet:ama", "payout": {"provider": "volta-wallet", "account_number": "0241234567"},
 "amount": 3000, "currency": "GHS"}
```

The answer is `202 Accepted` with `"status": "reserved"`; follow it with `GET /v1/transfers/<id>`. Besides the relay, run the provider simulator, the payout worker and the recovery job ([Bit 9 notes](docs/notes/bit-09-payouts-and-recovery.md)):

```powershell
.venv\Scripts\python -m provider_sim.server --port 9001
.venv\Scripts\python manage.py consume_payouts       # sends reserved payouts to providers
.venv\Scripts\python manage.py recover_transfers     # finishes anything left unfinished
```

## Security

See the **[threat model](docs/security/threat-model.md)** for what is protected, how, and what isn't yet. In short: API keys are hashed; webhook secrets are encrypted at rest; each API client is rate-limited; sensitive actions go to a hash-chained audit log; CI runs `check --deploy`, `pip-audit` and security lint rules.

```powershell
.venv\Scripts\python manage.py verify_audit_log          # is the audit log intact?
.venv\Scripts\python manage.py rotate_encryption_keys    # after putting a new key first
```

Production needs `DJANGO_SECRET_KEY` and `FIELD_ENCRYPTION_KEYS`; the server refuses to start without them.

## Webhooks

Register a URL to be told when your transfers finish ([Bit 11 notes](docs/notes/bit-11-signed-webhooks.md)):

```
POST /v1/webhook-endpoints   {"url": "https://your-app.example/webhooks"}
  -> {"id": 1, "url": "...", "secret": "whsec_..."}     (the secret is shown once)
```

Each webhook carries `Sika-Signature: t=<unix time>,v1=<HMAC-SHA256 of "<t>.<raw body>">`. Verify it before trusting the body, reject anything older than 5 minutes, and ignore repeats of the same `Sika-Event-Id`. Run `consume_webhooks` and `send_webhooks` alongside the relay.

## Reconciliation

Each day, compare our payouts with the provider's settlement report ([Bit 10 notes](docs/notes/bit-10-reconciliation.md)):

```powershell
.venv\Scripts\python manage.py reconcile --provider volta-wallet               # today (UTC)
.venv\Scripts\python manage.py reconcile --provider volta-wallet --date 2026-12-08
```

It lists every break (difference) and exits with status 1 if any is critical.

## Events

Every transfer state change is announced on the Redpanda topic `transfer-events` through a transactional outbox ([Bit 8 notes](docs/notes/bit-08-outbox-and-events.md)). Run the relay and the notifications consumer in their own terminals:

```powershell
.venv\Scripts\python manage.py relay_outbox             # outbox -> Redpanda
.venv\Scripts\python manage.py consume_notifications    # Redpanda -> customer notifications
```

Tests marked `kafka` need `docker compose up -d`; without a broker they are skipped locally (CI requires them).

## Simulated providers

External wallet operators and banks are simulated by a separate FastAPI service with failure injection:

```powershell
.venv\Scripts\python -m provider_sim.server --port 9001     # API docs at http://127.0.0.1:9001/docs
.venv\Scripts\python manage.py chaos_credits --count 300     # our outcomes vs. the provider's truth
```

## Running everything in containers

```powershell
.venv\Scripts\python deploy\make_local_env.py          # once: secrets for the local stack (git-ignored)
docker compose --profile app up -d --build --wait     # API, workers, simulator, Prometheus, Grafana
```

| What | Where |
|---|---|
| API | http://localhost:8000 (`/health/`, `/v1/...`) |
| Grafana dashboard | http://localhost:3000 ("Sika Ledger: overview") |
| Prometheus | http://localhost:9090 (alerts under *Alerts*) |

The stack has its own database (port 5434) and topic, separate from your development data. Logs are JSON, and every line from one request shares a `request_id`:

```powershell
docker compose logs -f api payouts
docker compose exec api python manage.py verify_ledger     # are all invariants intact?
docker compose --profile app down                          # stop (add -v to also delete the stack's data)
```

Load test results and how to rerun them: **[loadtest/README.md](loadtest/README.md)**.

## How this project is built

The project is built in small **bits**. Each bit introduces one concept, adds the code for it with tests, and ends with a journal entry in `docs/journal.md`.

| Bit | Topic | Key concept |
|---|---|---|
| 0 | Foundations | Double-entry, invariants, integer money |
| 1 | Project setup | Django + PostgreSQL in Docker, pytest, CI |
| 2 | Ledger data model | Accounts, entries, postings, database constraints |
| 3 | Posting entries | Database transactions and atomicity |
| 4 | Concurrency | Race conditions, row locks, isolation levels |
| 5 | Transfer API | REST design, idempotency keys |
| 6 | Transfer lifecycle | State machines |
| 7 | Simulated providers | Failure injection, timeouts |
| 8 | Reliable events | Transactional outbox, message queue (Redpanda) |
| 9 | Cross-provider transfers | Sagas, compensation, the timeout ambiguity |
| 10 | Reconciliation | Detecting and resolving mismatches |
| 11 | Protection | Velocity rules, rate limiting, signed webhooks |
| 12 | Breaking it on purpose | Property-based and chaos testing |
| 13 | Measuring it | Load testing (k6), tracing, metrics |
| 14 | Presentation | OpenAPI documentation, demo, write-up |

## Documentation

- [Requirements](docs/requirements.md)
- [Engineering journal](docs/journal.md)
- [Architecture decisions](docs/adr/)
- [Concept notes per bit](docs/notes/)
