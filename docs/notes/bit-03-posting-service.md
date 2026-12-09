# Bit 3: The posting service and transactions

**Goal:** one function, `post_entry()`, becomes the **only** way money moves. It checks the rules, writes an entry atomically and reports clear errors. Plus functions to read balances and history.

Code: `ledger/services.py`. Tests: `tests/test_services.py`.

---

## 1. A single entry point

Every future feature (API transfers, fees, reversals, cross-provider sagas) will end in exactly one call:

```python
post_entry("Ama pays Kofi GHS 30.00 (fee 1.00)", [
    Line("wallet:ama",   -3_100),
    Line("wallet:kofi",   3_000),
    Line("fees:transfer",   100),
])
```

**Why one function?** If money could move through five different code paths, each would need the rules checked, and one day one of them would forget. With one path, the rules are written, tested and reviewed once. This pattern is called a **service layer**: business rules live in plain functions, separate from web views and database models. Views (Bit 5) will just translate HTTP into calls to it.

`ADR-0005` records this decision.

## 2. What post_entry checks, in order

| Step | Check | Error raised |
|---|---|---|
| 1 | At least 2 lines; each amount is a non-zero **integer**; lines sum to 0 | `InvalidEntry` |
| 2 | Every account code exists (one database query for all of them) | `UnknownAccount` |
| 3 | All accounts use the same currency | `CurrencyMismatch` |
| 4 | No customer wallet's balance would go below zero | `InsufficientFunds` |
| 5 | Write the entry and its postings, then COMMIT | (database backstop) |

Steps 1–3 duplicate rules the database already enforces (Bit 2). This is deliberate:

- **Python errors are specific and friendly.** `InsufficientFunds` carries the balance and the attempted change, so the API can return a clear "insufficient funds" response. A database error is a generic `IntegrityError` with a message meant for developers.
- **Checking early is cheaper.** A bad request is rejected before any database write.
- **The database is still the backstop** for anything that slips past, or any code that bypasses the service.

All errors inherit from `LedgerError`, so callers can catch every rule violation with one `except`.

### The sneaky amount cases

`test_amount_must_be_a_nonzero_integer` checks five bad values: `0`, `10.5`, `"100"`, `None` and `True`. The last is the subtle one. In Python, `True` *is* the integer `1` (`isinstance(True, int)` is `True`), so a careless check would accept it as one pesewa. The code rejects `bool` explicitly.

### Net change per account

The overdraft check looks at each account's **net** change across the whole entry, not line by line. An entry with `wallet:ama −500` and `wallet:ama +500` doesn't touch Ama's balance, so it's allowed even if she has 0.

## 3. Transactions: atomic and durable

```python
with transaction.atomic(durable=True):
    ...checks...
    entry = JournalEntry.objects.create(...)
    Posting.objects.bulk_create(...)     # all postings in one INSERT
# COMMIT happens here
```

**Atomic:** everything inside the block is saved together, or not at all. `test_crash_halfway_through_leaves_nothing_behind` simulates the program crashing after the entry row is written but before its postings are. The whole transaction is rolled back, and the database is left exactly as before.

**Durable:** `durable=True` makes Django **refuse** to run this block inside another transaction. Why does that matter? Without it:

```python
with transaction.atomic():             # someone else's outer transaction
    post_entry(...)                    # returns "successfully"...
    send_sms("You received GHS 30")    # ...SMS sent...
    raise SomeError()                  # ...outer block rolls back: the money never moved!
```

With `durable=True`, a return from `post_entry` **guarantees the entry is committed**. `test_post_entry_refuses_to_run_inside_another_transaction` checks this. (Django's ordinary rolled-back test transactions are exempt from the durable check, which is why most tests still work normally.)

## 4. Reading balances and history

- `get_balance(account)` runs `SELECT SUM(amount) FROM ledger_posting WHERE account_id = …`. `Coalesce(…, 0)` turns "no postings" (SQL `NULL`) into 0.
- `get_history(account)` returns postings oldest-first. `select_related("entry")` fetches each posting's entry in the **same query** (a SQL `JOIN`). Without it, Django would run one extra query per posting, a classic performance bug called the **N+1 query problem**.
- `get_total_of_all_balances()` sums every posting in the ledger. **INV-2 says it is always 0**, which makes it a one-line health check for the whole system.

**Cost to remember:** summing all postings gets slower as an account's history grows. A busy merchant with a million postings would be slow to check. A cached balance is the usual fix, and Bit 4 will need one anyway.

## 5. The bug we know about: the race condition

The overdraft check has a flaw that **no test in this bit can catch**, because every test runs one request at a time. Here is what happens when Ama (balance GHS 100) sends GHS 80 twice, at the same moment, from two phones:

| Time | Request A | Request B | Ama's real balance |
|---|---|---|---|
| t1 | reads balance: 100 | | 100 |
| t2 | | reads balance: 100 | 100 |
| t3 | 100 − 80 ≥ 0 ✓ | | 100 |
| t4 | | 100 − 80 ≥ 0 ✓ | 100 |
| t5 | writes −80, commits | | 20 |
| t6 | | writes −80, commits | **−60** |

Both requests read the balance **before either one wrote**. Each made a correct decision based on stale information, and together they broke INV-3. This is a **race condition**, also called a "check-then-act" bug. The database's balance rule doesn't help, because each entry on its own *does* balance.

Real systems face this constantly: double-tapped "Send" buttons, retries, many agents serving the same merchant. **Bit 4** writes a test that reproduces this with real threads, watches it fail, then fixes it with row locks.

## 6. The demo command

```powershell
.venv\Scripts\python manage.py seed_demo
```

This creates five demo accounts and four transactions. The last one is refused for insufficient funds. It then prints the balances. Run `manage.py runserver` and open `/admin/` to browse the entries and postings. The command is safe to run twice: it won't duplicate entries.

---

## Check your understanding

1. Why have a single `post_entry` function instead of letting each feature write postings directly?
2. The database already rejects unbalanced entries. Why does `post_entry` check the balance in Python too?
3. Why is `True` a dangerous value for `amount`, and how does the code catch it?
4. Explain in your own words what `durable=True` guarantees, and describe a bug it prevents.
5. What is the N+1 query problem, and which line in `services.py` avoids it?
6. Draw (or describe) the race-condition timeline from section 5 for **three** simultaneous GHS 50 transfers from a balance of GHS 100. What's the worst final balance?
7. **Try it:** run `seed_demo`, then add up all the balances it prints. What do you get, and which invariant does that confirm?
