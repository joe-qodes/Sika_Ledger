# ADR-0002: Store money as integer minor units (pesewas)

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

Binary floating-point cannot represent most decimal fractions exactly (`0.1 + 0.2 != 0.3`). Rounding errors accumulate across many transactions.

## Decision

All amounts are stored and calculated as **integers in pesewas** (`BIGINT` in PostgreSQL, `int` in Python). GHS 20.50 is `2050`. Converting to a decimal string happens only at the API boundary, for display. The API accepts and returns amounts as integer pesewas, plus a currency code.

## Consequences

- **Good:** addition and subtraction are exact, and the zero-sum check (INV-1) is an exact integer comparison.
- **Cost:** percentage fees need an explicit rounding rule (to be decided when fees are added, recorded in a new ADR).
- **Cost:** API users must remember amounts are in minor units; the API documentation must say so clearly.

## Alternatives considered

- **`float`:** rejected (inexact).
- **`Decimal` / `NUMERIC(18,2)`:** exact and acceptable, but slower, and it lets fractional pesewas creep in through division. Integers make the smallest unit explicit.
