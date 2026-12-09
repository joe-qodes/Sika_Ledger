# Bit 4: Concurrency, locks and cached balances

**Goal:** make the overdraft rule hold when many requests hit the same wallet at the same instant. Prove the bug exists, fix it, then prove each part of the fix is necessary.

Code: `ledger/services.py` (`_lock_accounts`), `ledger/migrations/0003_account_cached_balance.py`. Tests: `tests/test_concurrency.py`, plus new tests at the end of `tests/test_ledger_model.py`.

---

## 1. Step one: make the bug visible

Bit 3 ended with a race condition on paper (its notes, section 5). An engineer's first move is to **write a test that fails because of it**, before touching the code. A test that never failed proves nothing.

`test_concurrent_transfers_cannot_overdraw_a_wallet`:

- Ama has GHS 100.00. **Ten threads** each try to send GHS 30.00 at the same instant.
- Correct result: exactly 3 succeed (GHS 90.00), 7 are refused, and Ama is left with GHS 10.00.

Three techniques make the test reliable:

| Technique | What it does |
|---|---|
| **Real threads**, each with its own database connection | Behaves like separate web requests hitting the server at once |
| `threading.Barrier` | Holds every thread at the starting line, then releases them together |
| `slow_overdraft_check` fixture | Adds a 50 ms pause *after* the check and *before* the write. This **widens the race window**, so the bad interleaving happens on every run instead of by luck. Correct code still passes with the pause; that's the point |

**Result against the Bit 3 code:** all **10** transfers succeeded. GHS 300 left a wallet that held GHS 100, so Ama ended at **−GHS 200**. The bug was real and reproducible.

## 2. Why the database didn't stop it on its own

PostgreSQL's default isolation level is **READ COMMITTED**: each statement sees the data committed *before it started*. Two transactions can both run `SELECT SUM(...)`, both see 10,000, and both go on to insert postings. Neither did anything illegal on its own; the problem is the **gap between reading and writing**. This pattern is called **check-then-act**.

There are four standard fixes:

| Approach | How it works | Trade-off |
|---|---|---|
| **Pessimistic locking**: `SELECT … FOR UPDATE` | Lock the row while checking; others wait their turn | Simple, correct; waiting under heavy contention |
| **Optimistic locking**: version column | Write only if the row hasn't changed since you read it; otherwise retry | No waiting, but retries under contention |
| **SERIALIZABLE isolation** | PostgreSQL detects conflicting transactions and aborts one | Very general, but every caller needs retry logic |
| **Conditional update**: `UPDATE … SET balance = balance - 30 WHERE balance >= 30` | Check and change in one atomic statement | Fast, but only fits single-account rules |

We chose **pessimistic locking**, plus a database constraint as a backstop. [ADR-0006](../adr/0006-row-locks-and-cached-balances.md) records the reasoning.

## 3. The fix, part 1: a cached balance column

To lock "Ama's balance", there must be **one row** that holds it. A sum over many postings can't be locked. So `ledger_account` gained a `balance` column. It also makes reading a balance one row lookup instead of summing every posting, which fixes the slow-balance cost noted in Bit 3.

A cached value is dangerous if it can **drift** from the truth, so PostgreSQL maintains and guards it:

1. **A trigger updates it.** After every `INSERT` into `ledger_posting`, a trigger adds the inserted amounts to the accounts' balances.
2. **Per statement, not per row.** The trigger uses a **transition table** (`REFERENCING NEW TABLE AS new_postings`): one temporary table holding *all* rows inserted by that statement. It groups them by account and applies the **net** change. Why that matters: an entry moving −500 then +500 through an empty wallet would, row by row, briefly hit −500 and be wrongly rejected. `post_entry` writes all postings with one `bulk_create` (one `INSERT`), so each entry is applied as a whole.
3. **Nobody else may touch it.** A second trigger refuses any direct change to `balance`, and any new account that doesn't start at 0. It distinguishes the legitimate update with `pg_trigger_depth()`:
   - **Depth 1:** a statement sent by application code. Refused.
   - **Depth 2:** the `UPDATE` issued from inside the posting trigger. Allowed.
4. **INV-3 in the database:** a `CHECK` constraint, `kind <> 'customer_wallet' OR balance >= 0`. PostgreSQL itself now refuses any wallet overdraft, from any code path.
5. **A drift detector:** `find_balance_mismatches()` compares every cached balance with the sum of its postings, and should always return `[]`. Reconciliation (Bit 10) will run it.

**A Django detail:** `Account.save()` normally writes *every* column. An account loaded before a transfer still holds the old balance in memory, so saving its new name would write that stale balance back, and the trigger would refuse. `Account.save()` is overridden to leave `balance` out of updates. The test `test_saving_an_account_with_a_stale_balance_does_not_overwrite_it` covers this.

## 4. The fix, part 2: lock, then check

```python
locked = Account.objects.select_for_update().filter(code__in=codes).order_by("id")
```

This becomes `SELECT … FROM ledger_account WHERE code IN (…) ORDER BY id FOR UPDATE`:

- `FOR UPDATE` **locks each returned row until COMMIT**. Another transaction asking for the same row waits.
- When the waiting transaction gets the row, PostgreSQL gives it the **latest committed** version, so it sees the balance *after* the first transfer.

The race timeline from Bit 3 now looks like this:

| Time | Request A | Request B | Ama's balance |
|---|---|---|---|
| t1 | locks Ama's row, reads 100 | | 100 |
| t2 | | asks for Ama's row → **waits** | 100 |
| t3 | 100 − 80 ≥ 0 ✓, writes, commits, releases lock | | 20 |
| t4 | | gets the row, reads **20** | 20 |
| t5 | | 20 − 80 < 0 → `InsufficientFunds` | 20 |

## 5. Deadlocks and why lock order matters

Suppose Ama pays Kofi while Kofi pays Ama, and each request locks accounts **in the order its lines are written**:

| Time | Request A (Ama → Kofi) | Request B (Kofi → Ama) |
|---|---|---|
| t1 | locks Ama | locks Kofi |
| t2 | wants Kofi → waits for B | wants Ama → waits for A |
| t3 | **both wait forever** | |

This is a **deadlock**. PostgreSQL detects it after about one second and aborts one transaction with `deadlock detected`. The fix is simple and universal: **every request locks rows in the same global order.** We sort by `id`, so both requests try Ama's row (or Kofi's, whichever has the lower id) first. One gets it, the other waits, and nobody waits in a circle.

`test_opposite_transfers_at_the_same_time_do_not_deadlock` runs five Ama→Kofi and five Kofi→Ama transfers simultaneously, and requires all ten to succeed.

## 6. Proving each part is necessary

A fix is only understood if you know what each part does. Each part was removed temporarily, the tests were run, and the original code was restored:

| Experiment | Result |
|---|---|
| Bit 3 code (no lock, no constraint) | **10 of 10** transfers succeeded; Ama at **−GHS 200** |
| Remove `select_for_update()` (constraint still in place) | 3 succeeded and 1 was refused cleanly; the other **6 hit the database's `wallet_balance_non_negative` constraint** as raw `IntegrityError`s. Money stayed safe, but callers got generic database errors instead of "insufficient funds" |
| Lock accounts one by one in line order (not id order) | **`deadlock detected`**: PostgreSQL aborted a transfer |
| Full fix | All 62 tests pass |

The second row shows **defence in depth** working. Even with the application's lock removed, the database refused to let money go negative. The lock is what turns those refusals into correct, friendly answers.

## 7. Costs and what to watch

- **Contention on hot accounts.** Every cash-in touches `settlement:agent-network`, so every cash-in locks that one row, and cash-ins now happen one at a time. A popular merchant's wallet has the same problem. This is the classic **hot account** problem in payment systems. We'll measure it in Bit 13 before optimising; common fixes include splitting one hot account into several sub-accounts.
- **Lock hold time.** Locks are held until COMMIT, so nothing slow (network calls to a provider, SMS) may ever happen inside `post_entry`. That will shape the design of Bits 7–9.

---

## Check your understanding

1. Why must you see a test fail *before* fixing a bug? What would a test that only ever passed prove?
2. What does the 50 ms pause in `slow_overdraft_check` do, and why is it legitimate in a test?
3. In the "no lock" experiment, money stayed safe. So why isn't the database constraint alone a good enough fix?
4. Explain, with a two-request timeline, how locking rows in `id` order prevents a deadlock.
5. Why does the balance trigger work per **statement**, not per row? Give the example that would break row by row.
6. What does `pg_trigger_depth()` let the protection trigger tell apart?
7. Why must no network call (to a bank, or to send an SMS) ever happen inside `post_entry`?
8. **Try it:** in `_lock_accounts`, delete `.select_for_update()` and run `.venv\Scripts\python -m pytest tests\test_concurrency.py`. Read the error. Restore it and run again.
