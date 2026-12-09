# ADR-0006: Prevent concurrent overdrafts with row locks on a database-maintained cached balance

- **Status:** Accepted
- **Date:** 2026-12-09
- **Supersedes:** the "balance = SUM of postings at read time" approach from ADR-0001's consequences

## Context

The overdraft check in `post_entry` (Bit 3) read a balance and then wrote postings. Under PostgreSQL's default READ COMMITTED isolation, concurrent requests could all read the same old balance and together overdraw a wallet. `test_concurrent_transfers_cannot_overdraw_a_wallet` reproduced this: 10 of 10 GHS 30 transfers succeeded from a GHS 100 wallet, leaving −GHS 200.

Computing a balance by summing all postings also gets slower as history grows, and a sum can't be locked.

## Decision

1. **Cached balance:** `ledger_account.balance` holds each account's balance. It's maintained only by a statement-level `AFTER INSERT` trigger on `ledger_posting`, which applies each statement's net change per account. A `BEFORE INSERT OR UPDATE` trigger refuses any other change, using `pg_trigger_depth()` to allow only updates from the posting trigger.
2. **INV-3 in the database:** `CHECK (kind <> 'customer_wallet' OR balance >= 0)`.
3. **Pessimistic locking:** `post_entry` runs `SELECT … FOR UPDATE ORDER BY id` on all accounts in the entry before checking balances, and holds the locks until commit.
4. **Global lock order:** rows are always locked in ascending `id` order, which prevents deadlocks.
5. **Drift detection:** `find_balance_mismatches()` compares cached balances with posting sums.

## Consequences

- **Good:** concurrent overdrafts are impossible. The lock gives correct `InsufficientFunds` answers, and the constraint is a backstop for any code path. Both were shown by temporarily removing each.
- **Good:** reading a balance is a single-row lookup.
- **Cost:** requests touching the same account run one at a time. "Hot" accounts (settlement accounts, busy merchants) will limit throughput. To be measured in Bit 13 before optimising.
- **Cost:** nothing slow may run while locks are held, so external provider calls must happen outside `post_entry` (shapes Bits 7–9).
- **Cost:** all postings of an entry must be inserted in one statement (`bulk_create`), so that the trigger applies the entry's net change rather than intermediate states.

## Alternatives considered

- **SERIALIZABLE isolation with retries:** general and elegant, but every caller needs retry logic, and the failure mode (serialization errors under load) is harder to explain and test. Kept in mind for multi-account rules.
- **Optimistic locking (version column):** avoids waiting, but turns contention into retries; for a hot wallet, retries can starve requests.
- **Conditional single-statement update** (`UPDATE … WHERE balance >= amount`): fast, but it spreads the overdraft rule across SQL statements, and doesn't extend to entries with several debited accounts.
- **Application-level locks (e.g. Redis):** add a second system that can fail independently of the database that holds the money.
