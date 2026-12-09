# Requirements

Status: **final review (Bit 14, 2026-12-09)**. Each requirement is marked met or not met, with its evidence. Written in Bit 0; changes are noted in `journal.md`.

## Problem

Ghana's payment providers are interconnected through a national switch, so a customer can send money from one wallet to another provider's wallet or a bank. Every hop can fail, time out or be retried. A switch must record each transfer **exactly once**, never lose or create money, and be able to prove it.

Sika Ledger is a small, well-tested version of such a system. It is a learning and portfolio project, not production software. All providers are **simulated**, and it imitates no real company.

## Actors

| Actor | Description |
|---|---|
| Client app | Calls the API to initiate transfers (stands in for a wallet app or merchant) |
| Simulated provider | A fake wallet operator or bank with configurable delay and failure rate |
| Operator | An administrator who views transfers and handles reconciliation exceptions |

## Functional requirements

| ID | Requirement | Bit | Status | Evidence |
|---|---|---|---|---|
| FR-1 | Create accounts (customer wallets and system accounts) in GHS | 2 | ✅ Met | `test_ledger_model.py` |
| FR-2 | Post balanced entries atomically (all postings or none) | 3 | ✅ Met | `test_services.py`; database trigger |
| FR-3 | Report an account's balance and its posting history | 3 | ✅ Met | `test_services.py`; `/v1/accounts/<code>` |
| FR-4 | Reject any transfer that would make a customer wallet negative | 4 | ✅ Met | `test_concurrency.py`; property test; DB constraint |
| FR-5 | Accept transfer requests over a REST API with an `Idempotency-Key` header | 5 | ✅ Met | `test_api.py` |
| FR-6 | Track each transfer through a state machine with a final state | 6 | ✅ Met | `test_transfers.py`; DB trigger |
| FR-7 | Route transfers to simulated external providers | 7 | ✅ Met | `test_providers.py`, `test_payouts.py` |
| FR-8 | Publish transfer events reliably (transactional outbox) | 8 | ✅ Met | `test_outbox.py`, `test_kafka.py` |
| FR-9 | Reverse a transfer automatically when the destination fails | 9 | ✅ Met: on a definite rejection only; UNKNOWN is never reversed (ADR-0011) | `test_payouts.py` |
| FR-10 | Reconcile the ledger against provider statements and report mismatches | 10 | ✅ Met | `test_reconciliation.py`; chaos run |
| FR-11 | Apply velocity (fraud) rules and per-client rate limits | 12, 14 | ✅ Met. Rate limits in Bit 12; velocity rules were **missed until the Bit 14 review** | `test_security.py`, `test_velocity.py` |
| FR-12 | Send signed (HMAC) webhooks when a transfer completes | 11 | ✅ Met | `test_webhooks.py` |
| FR-13 | Customers sign in to a web app to see their wallet, send money and cash out, and can only ever act on their own wallet *(added in Bit 15)* | 15 | ✅ Met | `test_customers.py`; ADR-0018 |
| FR-14 | Staff see system health, what needs a person, and any transfer's full story; operators can re-ask a provider or retry a webhook, with every action audited *(added in Bit 16)* | 16 | ✅ Met | `test_operations.py`; ADR-0019 |

## Non-functional requirements

These targets were **hypotheses** set in Bit 0, before anything was measured. They are reported as measured, whether or not they were met.

| ID | Category | Target | Status | Evidence |
|---|---|---|---|---|
| NFR-1 | Correctness | Zero invariant violations across all property and chaos tests (see `notes/bit-00-foundations.md`, section 4) | ✅ Met | `test_properties.py` (property tests added in Bit 14, when the review found none existed); chaos run; `verify_ledger` after 9,855 load-test transfers |
| NFR-2 | Correctness | Zero duplicate money movements under client retries | ✅ Met | `test_api.py` idempotency tests; chaos run: 40 payouts for 40 retried requests |
| NFR-3 | Performance | p99 latency of a single internal transfer < 100 ms at 100 requests/s | ❌ **Not met.** The system never reached 100/s. At 5 clients (~70/s), p99 was 129 ms | `loadtest/README.md` |
| NFR-4 | Performance | Sustain ≥ 200 internal transfers/s on one machine | ❌ **Not met.** ~58/s sustained (~32/s before sharding suspense); limited by disk commits on Docker Desktop | `loadtest/README.md`, ADR-0016 |
| NFR-5 | Reliability | Killing any single service mid-transfer leaves no transfer stuck permanently | ✅ Met | `loadtest/chaos.py`: API, payout consumer, relay and database each SIGKILLed under load; 0 unfinished after 74 s |
| NFR-6 | Security | Every API call is authenticated; webhooks are signed; secrets are never committed | ✅ Met | `test_api.py`, `test_webhooks.py`; git history scanned in Bit 14: no secrets |
| NFR-7 | Operability | Every transfer can be traced end to end with a single ID | ✅ Met | Request IDs carried through events (Bit 13): one ID seen in 4 containers |
| NFR-8 | Maintainability | Automated tests run in CI on every push | ✅ Met | `.github/workflows/ci.yml`: lint, 280 tests, coverage ≥ 90%, deploy check, pip-audit, image build |

**About NFR-3 and NFR-4:** the targets were guesses made before any measurement, and the gap is explained rather than hidden. Each transfer makes about 4 durable commits, and Docker Desktop's virtual disk is slow to flush them. The levers, in order, are listed in `loadtest/README.md`. Lowering durability (`synchronous_commit = off`) would meet the numbers, and is ruled out: it acknowledges transfers that a crash can forget.

## Out of scope

- Real money, real provider integrations, or real customer data.
- Currencies other than GHS (the design should not prevent adding them later).
- ~~A customer-facing frontend.~~ *Moved into scope in Bit 15 (FR-13): a simple server-rendered web app. Self-service sign-up and password reset remain out of scope; an agent registers customers.*
- KYC/AML compliance processes beyond the simple velocity rules in FR-11.
