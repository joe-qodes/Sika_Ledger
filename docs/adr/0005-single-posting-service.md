# ADR-0005: All money movement goes through a single posting service

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Many features will move money: cash-ins, transfers, fees, reversals, and cross-provider settlements. If each wrote `JournalEntry` and `Posting` rows directly, the business rules (overdraft, currency, amount validation) would be repeated in each place, and eventually one would miss a rule.

## Decision

`ledger.services.post_entry(description, lines)` is the only function that creates entries and postings. It:

- validates the lines in Python and raises specific `LedgerError` subclasses (`InvalidEntry`, `UnknownAccount`, `CurrencyMismatch`, `InsufficientFunds`);
- runs inside `transaction.atomic(durable=True)`, so a successful return means the entry is committed, and any failure writes nothing;
- relies on the database rules (ADR-0004) as a backstop.

Views, API endpoints and background jobs call this service; they never write ledger rows themselves.

## Consequences

- **Good:** rules are implemented and tested once.
- **Good:** errors are typed, so the API can map them to precise HTTP responses (Bit 5).
- **Good:** `durable=True` prevents "returned success but rolled back later" bugs.
- **Cost:** `post_entry` can't be composed inside a larger transaction. Features that need several steps (e.g. the transfer state machine) must be designed as separate committed steps. That's intended, and is the basis of the saga design in Bit 9.
- **Known gap:** the overdraft check is vulnerable to a race between concurrent requests. Fixed in Bit 4.
