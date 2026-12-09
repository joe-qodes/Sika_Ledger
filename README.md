# Sika Ledger

A double-entry ledger and interoperable payment switch that moves money between simulated mobile-money wallets and banks, without ever losing or duplicating a pesewa, even when parts of the system fail mid-transfer.

> **Status:** Bit 16 (operations dashboard); the original 14 bits are complete. Learning and portfolio project; all providers are simulated, and it imitates no real company.

**Start here:** [the case study](docs/case-study.md) (the story and the evidence, 5 minutes) · [architecture](docs/architecture.md) · [requirements, each marked met or not](docs/requirements.md)

## At a glance

| | |
|---|---|
| **What** | A double-entry ledger + payment switch: internal transfers, payouts to other providers, events, reconciliation, signed webhooks |
| **Stack** | Python 3.15, Django 6 + DRF, PostgreSQL 17, Redpanda (Kafka), Docker, Prometheus, Grafana |
| **Correctness** | 7 invariants enforced **in PostgreSQL** as well as in code; 280 tests (92% coverage, enforced in CI), including property-based and concurrency tests |
| **Proven under failure** | API, consumer, relay and **database** SIGKILLed under load: 0 transfers lost or stuck, 0 duplicate payouts, reconciliation clean ([chaos test](loadtest/README.md#chaos-experiment-bit-14)) |
| **Measured** | ~58 transfers/s on a laptop after finding and fixing a hot-row bottleneck (it was ~32/s); **below the 200/s target**, and [explained](docs/requirements.md) rather than hidden |
| **Security** | Hashed API keys, encrypted secrets, rate limits, velocity rules, hash-chained audit log, SSRF guard, [threat model](docs/security/threat-model.md) |
| **Decisions** | [17 ADRs](docs/adr/), each with context, consequences and alternatives |

## Quickstart (Windows, PowerShell)

Requires Python 3.15 (what CI and the image use), and Docker Desktop running.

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

## The customer web app

Sika Wallet is a simple web app for customers: sign in with a phone number and password, see your balance and activity, send money to another wallet (with a confirmation that shows the recipient's name), cash out to another provider, and follow a transfer until it finishes.

```powershell
.venv\Scripts\python manage.py register_customer 0241234567 "Ama Mensah"   # asks for a password
.venv\Scripts\python manage.py cash_in 0241234567 200                     # an agent deposits GHS 200
.venv\Scripts\python manage.py runserver                                  # open http://127.0.0.1:8000/
```

Customers can only ever move money out of their own wallet. See [ADR-0018](docs/adr/0018-customer-web-app.md) for how sign-in, double clicks and edited forms are handled.

## The operations dashboard

Staff open `http://127.0.0.1:8000/ops/` and sign in with their staff account. It has five pages:
- **Overview:** are the ledger invariants holding? How much money is in flight? How far behind is the event relay?
- **Needs attention:** payouts in review, stuck transfers, reconciliation breaks and failed webhooks.
- **Search:** by transfer ID, request ID, phone number or account code.
- **Transfer story:** everything that happened to one transfer.
- **Audit log:** the latest events, with a button that verifies the hash chain.

```powershell
.venv\Scripts\python manage.py createsuperuser   # a superuser can do everything
```

Any staff user can **look**. To let someone **act** (ask a provider again about an unknown payout, or retry a failed webhook), give them the permission *"Can take actions in the operations dashboard"* in `/admin/` → Users. Every action, search and transfer view is recorded in the audit log. See [ADR-0019](docs/adr/0019-operations-dashboard.md).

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

The project was built in small **bits**. Each bit introduced one concept, with code, tests, an experiment that breaks it on purpose, a concept note, an ADR and a journal entry. The table shows what was actually built; it differs from the Bit 0 plan where the project taught me something.

| Bit | Topic | Key concept |
|---|---|---|
| 0 | Foundations | Double-entry, invariants, integer money |
| 1 | Project setup | Django + PostgreSQL in Docker, pytest, CI |
| 2 | Ledger data model | Accounts, entries, postings, database constraints |
| 3 | Posting entries | Database transactions and atomicity |
| 4 | Concurrency | Race conditions, row locks, lock ordering |
| 5 | Transfer API | REST design, API keys, idempotency keys |
| 6 | Transfer lifecycle | State machine, suspense account, resumable steps |
| 7 | Simulated providers | Failure injection, timeouts, the three outcomes |
| 8 | Reliable events | Transactional outbox, Redpanda, idempotent consumers |
| 9 | Payouts | Status checks, never refunding a guess, the recovery job |
| 10 | Reconciliation | Matching settlement reports, breaks, append-only evidence |
| 11 | Webhooks | HMAC signatures, replay protection, retries, SSRF |
| 12 | Security hardening | Encryption at rest, rate limits, audit log, threat model |
| 13 | Deploy, observe, load | Containers, metrics, logs, request IDs; a hot-row bottleneck found and fixed |
| 14 | Final review | Requirements audit, velocity rules, property and chaos tests, write-up |
| 15 | Customer web app | Wallet ownership, sessions, CSRF, sign-in throttling, form-token idempotency |
| 16 | Operations dashboard | Least privilege, safe and audited actions, one source of numbers |

**Planned but not built:** an OpenAPI (Swagger) description of the API. The endpoints are documented in this README instead.

## Documentation

- [Case study](docs/case-study.md)
- [Architecture](docs/architecture.md)
- [Requirements](docs/requirements.md), each marked met or not met
- [Threat model](docs/security/threat-model.md)
- [Load and chaos tests](loadtest/README.md)
- [Engineering journal](docs/journal.md)
- [Architecture decisions](docs/adr/)
- [Concept notes per bit](docs/notes/)
