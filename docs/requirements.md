# Requirements

Status: draft (Bit 0). Requirements are revised as the project teaches us more; each change is noted in `journal.md`.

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

| ID | Requirement | Bit |
|---|---|---|
| FR-1 | Create accounts (customer wallets and system accounts) in GHS | 2 |
| FR-2 | Post balanced entries atomically (all postings or none) | 3 |
| FR-3 | Report an account's balance and its posting history | 3 |
| FR-4 | Reject any transfer that would make a customer wallet negative | 4 |
| FR-5 | Accept transfer requests over a REST API with an `Idempotency-Key` header | 5 |
| FR-6 | Track each transfer through a state machine with a final state | 6 |
| FR-7 | Route transfers to simulated external providers | 7 |
| FR-8 | Publish transfer events reliably (transactional outbox) | 8 |
| FR-9 | Reverse a transfer automatically when the destination fails | 9 |
| FR-10 | Reconcile the ledger against provider statements and report mismatches | 10 |
| FR-11 | Apply velocity (fraud) rules and per-client rate limits | 11 |
| FR-12 | Send signed (HMAC) webhooks when a transfer completes | 11 |

## Non-functional requirements

These targets are **hypotheses**. Bit 13 measures them on this laptop and records the real numbers, whether or not they are met.

| ID | Category | Target |
|---|---|---|
| NFR-1 | Correctness | Zero invariant violations across all property and chaos tests (see `notes/bit-00-foundations.md`, section 4) |
| NFR-2 | Correctness | Zero duplicate money movements under client retries |
| NFR-3 | Performance | p99 latency of a single internal transfer < 100 ms at 100 requests/s |
| NFR-4 | Performance | Sustain ≥ 200 internal transfers/s on one machine |
| NFR-5 | Reliability | Killing any single service mid-transfer leaves no transfer stuck permanently |
| NFR-6 | Security | Every API call is authenticated; webhooks are signed; secrets are never committed |
| NFR-7 | Operability | Every transfer can be traced end to end with a single ID |
| NFR-8 | Maintainability | Automated tests run in CI on every push |

## Out of scope

- Real money, real provider integrations, or real customer data.
- Currencies other than GHS (the design should not prevent adding them later).
- A customer-facing frontend. An API plus documentation is the product.
- KYC/AML compliance processes beyond the simple velocity rules in FR-11.
