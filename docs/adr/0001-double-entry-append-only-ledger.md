# ADR-0001: Use a double-entry, append-only ledger

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

The system must never lose or create money, and must explain every balance. Storing a mutable `balance` column per account and updating it in place is simple. However, a crash between the two updates of a transfer silently loses money, and there is no history to audit.

## Decision

Money is recorded as **entries**, each made of **postings** (account, signed amount in pesewas). The postings of every entry must sum to zero. Postings are never updated or deleted; corrections are new reversing entries. An account's balance is the sum of its postings.

## Consequences

- **Good:** conservation of money is enforced structurally (INV-1, INV-2), and there is a full audit trail.
- **Good:** bugs leave visible evidence instead of silently corrupting balances.
- **Cost:** computing a balance by summing every posting gets slower as history grows. We accept this for now and plan a cached balance column, updated in the same transaction, when measurements show it's needed (Bit 4 or Bit 13).
- **Cost:** reversals are more work than edits, but that's intentional.

## Alternatives considered

- **Mutable balance only:** rejected for the reasons above.
- **Event sourcing with a separate event store:** more powerful, but adds infrastructure without teaching anything the ledger doesn't already teach at this stage.
