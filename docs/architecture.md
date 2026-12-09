# Sika Ledger architecture

This is the starting point for a new engineer. It explains what each part does, how money and events flow, and which rules hold everywhere. The **why** behind each choice is in the [ADRs](adr/). The **how it was learned**, step by step, is in the [notes](notes/).

## 1. The big picture

```mermaid
flowchart LR
    Client[Client app] -- "HTTPS + API key\nIdempotency-Key" --> API
    Browser[Customer's browser] -- "HTTPS + session\nform token" --> Web
    Staff[Staff browser] -- "HTTPS + staff session" --> Ops
    subgraph Sika Ledger
        API[API<br/>Django + DRF<br/>gunicorn] --> DB[(PostgreSQL<br/>ledger, transfers,<br/>outbox, audit)]
        Web[Web app /app/<br/>same process] --> DB
        Ops[Operations dashboard /ops/<br/>same process] --> DB
        Relay[relay_outbox] -- polls outbox --> DB
        Relay -- publishes --> K[[Redpanda<br/>transfer-events]]
        K --> Pay[consume_payouts]
        K --> Notif[consume_notifications]
        K --> WhE[consume_webhooks]
        Pay --> DB
        Notif --> DB
        WhE --> DB
        WhS[send_webhooks] --> DB
        Rec[recover_transfers<br/>every 30 s] --> DB
        Recon[reconcile<br/>daily] --> DB
    end
    Pay -- "credit, status check" --> Prov[Providers<br/>simulated]
    Rec -- status check / resend --> Prov
    Recon -- settlement report CSV --> Prov
    WhS -- "signed webhook (HMAC)" --> ClientURL[Client's webhook URL]
    Prom[Prometheus] -- scrapes /metrics --> API
    Graf[Grafana] --> Prom
```

**One image, many processes.** Every box inside "Sika Ledger" is the same container image, started with a different command. PostgreSQL is the **only** source of truth. Redpanda carries notifications *about* changes, never the changes themselves.

## 2. Components

| Component | Code | Job | Key decision |
|---|---|---|---|
| Ledger | `ledger/` | Accounts, journal entries, postings; the one posting service | [0001](adr/0001-double-entry-append-only-ledger.md), [0004](adr/0004-enforce-invariants-in-the-database.md), [0005](adr/0005-single-posting-service.md), [0006](adr/0006-row-locks-and-cached-balances.md) |
| Transfers | `transfers/` | The state machine: initiated → reserved → completed / reversed / failed; suspense shards; velocity rules | [0008](adr/0008-transfer-state-machine.md), [0016](adr/0016-sharded-suspense-account.md), [0017](adr/0017-velocity-rules.md) |
| API | `api/` | REST endpoints, API-key auth, idempotency keys | [0007](adr/0007-idempotency-keys.md) |
| Providers | `providers/`, `provider_sim/` | The client for other providers (3 outcomes), payouts, recovery job; the simulator | [0009](adr/0009-provider-integration-and-outcome-classification.md), [0011](adr/0011-payouts-status-checks-and-recovery.md) |
| Messaging | `messaging/` | Transactional outbox, relay, idempotent consumers (inbox), clean shutdown | [0010](adr/0010-transactional-outbox-and-idempotent-consumers.md) |
| Notifications | `notifications/` | Customer messages from events | — |
| Reconciliation | `reconciliation/` | Compare our ledger with providers' settlement reports | [0012](adr/0012-reconciliation-by-reference.md) |
| Webhooks | `webhooks/` | Signed, retried deliveries to client URLs; SSRF guard | [0013](adr/0013-signed-webhooks.md) |
| Security | `security/` | Encrypted secrets, rate limits, hash-chained audit log | [0014](adr/0014-security-hardening.md) |
| Observability | `observability/` | Metrics (one shared `snapshot()`), JSON logs, request IDs | [0015](adr/0015-containers-and-observability.md) |
| Customer web app | `customers/` | Sign-in, wallet ownership, send and cash out through the same services as the API | [0018](adr/0018-customer-web-app.md) |
| Operations dashboard | `operations/` | Staff view of health, what needs a person, search and each transfer's story; two audited actions | [0019](adr/0019-operations-dashboard.md) |

## 3. The life of a payout

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API
    participant D as PostgreSQL
    participant R as Relay
    participant K as Redpanda
    participant P as Payout consumer
    participant V as Provider

    C->>A: POST /v1/transfers (payout, Idempotency-Key)
    A->>D: one transaction: transfer INITIATED + event in outbox
    A->>D: reserve: wallet → suspense shard (velocity checked under the wallet lock)
    A-->>C: 202 Accepted (status: reserved)
    R->>D: read unpublished events (FOR UPDATE SKIP LOCKED)
    R->>K: publish, wait for acks=all, then mark published
    K->>P: transfer.reserved
    P->>V: POST /credits (reference = transfer id)
    alt ACCEPTED
        P->>D: complete: suspense → provider settlement account
    else REJECTED
        P->>D: reverse: suspense → back to the wallet
    else UNKNOWN (timeout)
        P->>D: payout UNKNOWN, check later (never reverse a guess)
    end
    Note over D: recovery job: anything stale is pushed on;<br/>UNKNOWN for 24 h → needs_review (a human)
    Note over D,V: daily: reconcile our payouts against the provider's report
```

An **internal** transfer, between two of our own wallets, does steps 1–3, then completes in the same request (`201 Created`).

## 4. The rules that always hold

| | Invariant | Enforced by | Checked by |
|---|---|---|---|
| INV-1 | Every entry's postings sum to zero | DB trigger + posting service | tests, property test |
| INV-2 | All balances together sum to zero | follows from INV-1 | `verify_ledger` |
| INV-3 | A customer wallet never goes negative | row locks + DB constraint | concurrency tests, property test |
| INV-4 | Postings are never changed or deleted | DB triggers | tests |
| INV-5 | One request moves money at most once | idempotency keys; provider references | API tests, chaos run |
| INV-6 | Every transfer reaches a final state | recovery job | chaos run, recovery tests |
| INV-7 | Suspense equals the money in flight | state machine | `verify_ledger`, property test |

**Defence in depth:** the important rules are enforced **in PostgreSQL** as well as in Python, so a bug, a script or a manual fix can't break them silently.

**Lock order, always:** the transfer row, then account rows in a fixed order. The same order everywhere means no deadlocks.

## 5. Failure handling, in one table

| What fails | What happens | Why it's safe |
|---|---|---|
| A client retries | The same `Idempotency-Key` returns the stored answer | INV-5 |
| The API dies mid-request | The transfer stays `initiated`/`reserved`; a retry or the recovery job resumes it | every step is its own transaction |
| The relay dies after publishing, before marking | The event is published again | consumers deduplicate (inbox) |
| A consumer dies mid-event | The offset isn't committed; the event is redelivered | handlers are idempotent |
| The provider times out | The payout is UNKNOWN; status checks, never a guessed refund | ADR-0011 |
| The database dies | Workers crash, and Docker restarts them | crash-only design; nothing is acknowledged before commit |
| A provider's records disagree with ours | A reconciliation break; critical breaks exit 1 and alert | ADR-0012 |

All of the above was **demonstrated**, not only reasoned about: `loadtest/chaos.py` kills the API, a consumer, the relay and the database under load.

## 6. Running it

- **Development:** `docker compose up -d` (PostgreSQL + Redpanda), Django on your machine.
- **Whole system:** `docker compose --profile app up -d`. It has its own database, topic and consumer groups.
- **Production would need** a TLS proxy, a secrets manager, a managed PostgreSQL with backups, and a multi-node Kafka. The residual risks are in the [threat model](security/threat-model.md).
