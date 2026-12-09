# Bit 2: The ledger data model

**Goal:** turn the ideas from Bit 0 into database tables, and make **PostgreSQL itself** enforce the invariants, so no bug in Python code can break them.

---

## 1. The three tables

```
┌──────────────────────┐        ┌──────────────────────┐        ┌──────────────────────┐
│ ledger_account       │        │ ledger_posting       │        │ ledger_journalentry  │
├──────────────────────┤        ├──────────────────────┤        ├──────────────────────┤
│ id          PK       │◄───────│ account_id  FK       │        │ id          PK       │
│ code        UNIQUE   │   1..* │ entry_id    FK       │───────►│ description          │
│ name                 │        │ amount      BIGINT   │  *..1  │ created_at           │
│ kind                 │        │             (≠ 0)    │        └──────────────────────┘
│ currency    'GHS'    │        │ id          PK       │
│ created_at           │        └──────────────────────┘
└──────────────────────┘
```

Reading it: **one entry has many postings, and each posting belongs to one account.** "Ama pays Kofi 30 plus a 1 cedi fee" is one row in `ledger_journalentry` and three rows in `ledger_posting`:

| entry_id | account | amount (pesewas) |
|---|---|---|
| 7 | wallet:ama | −3100 |
| 7 | wallet:kofi | +3000 |
| 7 | fees:transfer | +100 |
| | **sum** | **0** |

**Why split entries and postings into two tables?** An entry can have any number of lines (2 for a simple transfer, 3 with a fee, more for a split payment). One row per line, with a link to its entry, handles every case with the same structure. This is called **normalisation**.

### Account kinds

| Kind | Example | May go negative? | Why |
|---|---|---|---|
| `customer_wallet` | `wallet:ama` | **No** (INV-3) | A customer can't spend money they don't have |
| `settlement` | `settlement:agent-network` | Yes | Mirrors money that entered from outside (see Bit 0, section 1) |
| `fee_revenue` | `fees:transfer` | Yes | The operator's income account |

The model records which kinds may go negative (`Account.may_go_negative`). Actually **refusing** an overdraft is Bit 3 and 4's job, because it depends on the balance at the moment of the transfer. That makes it a concurrency problem, not a single-row rule.

## 2. Two layers of protection

| Layer | Example | Who can bypass it? |
|---|---|---|
| Python / Django | `on_delete=PROTECT`, model validation, admin permissions | Any code using `queryset.update()`, raw SQL, a database console, a future service in another language |
| **PostgreSQL** | `CHECK` constraints, triggers | Nobody without database-owner rights |

Django's checks give friendly errors early. The database rules are the **last line of defence** that holds even when application code is wrong. [ADR-0004](../adr/0004-enforce-invariants-in-the-database.md) records this decision.

## 3. Rules on a single row: CHECK constraints

Django can express these itself (`Meta.constraints` in `models.py`). It generates the SQL in migration 0001:

- `posting_amount_nonzero`: `amount <> 0`. A zero posting is meaningless and usually signals a bug.
- `account_kind_valid`: `kind IN ('customer_wallet', 'settlement', 'fee_revenue')`.
- `account_currency_iso4217_format`: three capital letters. The column is also `VARCHAR(3)`, so a longer value is rejected even earlier, with a different error (`DataError`).

## 4. Rules Django can't express: triggers

A **trigger** is a function PostgreSQL runs automatically when a row is inserted, updated or deleted. Ours are in `ledger/migrations/0002_ledger_database_rules.py`, written in PL/pgSQL (PostgreSQL's procedural language).

### 4a. Append-only (INV-4)

```sql
CREATE TRIGGER posting_append_only
    BEFORE UPDATE OR DELETE ON ledger_posting
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();
```

`BEFORE UPDATE OR DELETE` means "run this before any row is changed or removed". The function simply raises an error, so the change never happens. The same trigger protects `ledger_journalentry`.

The test `test_posting_cannot_be_updated_in_bulk` shows why the database must do this. `Posting.objects.update(...)` sends one SQL `UPDATE` directly and skips all Django model code, so only the trigger stops it.

### 4b. An account's identity is fixed

An account's `currency` and `kind` can't change once created. If `wallet:ama` switched from GHS to USD, all its past postings would suddenly mean something different. Its display `name` can still change.

### 4c. Every entry balances (INV-1): a *deferred* check

This rule raises a puzzle: **an entry is unbalanced while it's being written.** Its postings are inserted one at a time, so right after the first posting (−3100), the entry sums to −3100. Checking after every insert would reject every valid entry.

The solution is a **deferred constraint trigger**:

```sql
CREATE CONSTRAINT TRIGGER posting_entry_balanced
    AFTER INSERT ON ledger_posting
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_check_entry_balanced();
```

`INITIALLY DEFERRED` means: **don't check now; queue the check and run it just before the transaction COMMITs.** By then, all postings are in place. At commit, the function checks that the entry has:

- at least 2 postings,
- that sum to exactly 0,
- in a single currency.

If any check fails, PostgreSQL aborts the **whole transaction**: the entry and every posting vanish together. `test_unbalanced_entry_is_rolled_back_completely` proves nothing is left behind.

A second trigger fires on `ledger_journalentry` inserts, so an entry with **no** postings at all is caught too.

> **Cost:** the check runs once per posting, and each run sums that entry's postings. For an entry with k postings that's about k² row reads. With k = 2 or 3 that's negligible; we'll measure it in Bit 13.

## 5. Transactions, briefly

A **transaction** groups several SQL statements so they succeed or fail **as one unit**. That property is **atomicity**, the A in ACID. In Django:

```python
with transaction.atomic():
    entry = JournalEntry.objects.create(...)
    Posting.objects.create(...)   # -3100
    Posting.objects.create(...)   # +3000
    Posting.objects.create(...)   # +100
# ← COMMIT happens here; the deferred balance check runs now
```

Bit 3 is entirely about this, so for now just note where the commit happens.

## 6. Testing lessons from this bit

- **Two kinds of database test.** `@pytest.mark.django_db` wraps each test in a transaction that's **rolled back, never committed**. That's fast, but deferred checks never run at commit. `@pytest.mark.django_db(transaction=True)` really commits, so it's used for the balance tests. The cost is that it's slower, because the tables are emptied after each such test.
- **Django runs deferred checks at test teardown.** At the end of every rolled-back test, Django runs `SET CONSTRAINTS ALL IMMEDIATE`, which forces all queued deferred checks to run. Our first version of `test_posting_amount_cannot_be_zero` left an entry with no postings, and **the teardown check rejected it**. The safety net caught a sloppy test, which is a good sign it works.
- **Errors have types.** A value too long for its column raises `DataError`; a broken rule raises `IntegrityError`. Tests should expect the specific error, not "any exception". Otherwise they can pass for the wrong reason.
- **Each failing test names the rule it expects** (`match="append-only"`), so a test can't accidentally pass because a *different* rule fired.

## 7. The admin

`ledger/admin.py` registers read-only admin pages. Entries and postings have no add, edit or delete buttons. Account currency and kind are read-only after creation. Money will only ever move through the posting service (Bit 3).

To look around:

```powershell
.venv\Scripts\python manage.py createsuperuser
.venv\Scripts\python manage.py runserver     # then open http://127.0.0.1:8000/admin/
```

---

## Check your understanding

1. Why does the "entry must balance" check have to be deferred until COMMIT, while the "amount ≠ 0" check can run immediately?
2. `Posting.objects.filter(...).update(amount=1)` doesn't call any model method. Which layer stops it, and how?
3. Why can a settlement account go negative, but a customer wallet can't? Why isn't "a wallet can't go negative" enforced in this bit?
4. Why are an account's currency and kind frozen, but not its name?
5. What would go wrong if the tests for the balance rule used plain `@pytest.mark.django_db` instead of `transaction=True`?
6. **Try it (mutation test):** in `0002_ledger_database_rules.py`, comment out the `CREATE TRIGGER posting_append_only` statement (all three lines) and run `.venv\Scripts\python -m pytest`. Which tests fail, and why? Then undo your change and confirm everything passes again. This shows the tests really depend on the trigger.
