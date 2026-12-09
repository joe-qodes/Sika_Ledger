# ADR-0004: Enforce ledger invariants in the database, not only in application code

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

INV-1 (entries balance) and INV-4 (append-only) could be enforced in Python alone, in model methods or a service layer. But Python-level checks are easy to bypass: `queryset.update()` and `queryset.delete()` skip model methods, as do raw SQL, a database console, data migrations and any future service written in another language. A single bypass in a payment system loses or creates money.

## Decision

Invariants that can be expressed in the database are enforced there, in addition to friendly checks in Python:

- `CHECK` constraints for single-row rules (amount ≠ 0, valid account kind, currency format).
- `BEFORE UPDATE OR DELETE` triggers that make entries and postings append-only.
- A `BEFORE UPDATE` trigger that freezes an account's currency and kind.
- `DEFERRABLE INITIALLY DEFERRED` constraint triggers that check, at commit, that every entry has ≥ 2 postings, sums to zero and uses one currency.

All of these are created and reversed by migration `0002_ledger_database_rules`.

## Consequences

- **Good:** the invariants hold regardless of which code path, tool or bug writes to the database.
- **Good:** violations fail the whole transaction, so partial entries never persist.
- **Cost:** some logic lives in SQL/PL-pgSQL, which is less familiar than Python and must be tested through the database (34 tests at time of writing).
- **Cost:** ties the project to PostgreSQL (already accepted in ADR-0003).
- **Cost:** the balance check runs per posting and sums that entry's postings: O(k²) row reads for k postings. Negligible at k ≤ 3; to be measured in Bit 13.
- **Limitation:** `TRUNCATE` isn't blocked, because Django's test framework uses it to reset tables. In production, the application's database user would be denied `TRUNCATE`, `UPDATE` and `DELETE` privileges on these tables, so the triggers become a second layer behind permissions.

## Alternatives considered

- **Python-only validation:** rejected (bypassable, as above).
- **Database permissions only (no triggers):** stronger against outsiders, but gives no protection against the application's own bugs. Planned as an additional layer at deployment.
- **Checking balance in a single `INSERT ... SELECT` statement:** would avoid the deferred trigger, but every caller would have to use that statement. The trigger protects all callers.
