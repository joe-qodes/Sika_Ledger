# Bit 6: The transfer state machine

**Goal:** turn a transfer from "one ledger entry" into a **Transfer with a life cycle**. It moves through saved states, one committed step at a time, so a crash at any point leaves it somewhere well-defined, and it can always be carried on from there.

Code: the new `transfers` app (`transfers/models.py`, `transfers/services.py`, `transfers/migrations/0002_transfer_database_rules.py`). Tests: `tests/test_transfers.py`, plus new tests in `tests/test_api.py`.

---

## 1. Why Bit 5's design couldn't last

In Bit 5, a whole transfer happened inside **one database transaction**: check, write the entry, save the idempotency record, commit. That's only safe because everything was local and took milliseconds.

From Bit 7 on, transfers will go to **external** providers: another wallet operator, a bank. Those calls take seconds, sometimes time out, and can't be part of our database transaction. Two things follow:

- **We can't hold a transaction (and its row locks) open during a network call.** Every other request touching those accounts would wait for a slow bank.
- **Work must be saved in steps.** If we crash after taking Ama's money but before the bank confirms, we must know exactly where things stand when we restart.

The standard tool for this is a **state machine** whose state is saved in the database after each step.

## 2. The states

```
    INITIATED ──reserve──► RESERVED ──complete──► COMPLETED
        │                      │
        └──refused──► FAILED   └──reverse───► REVERSED
```

| State | Meaning | Where the money is | Final? |
|---|---|---|---|
| `initiated` | The request is accepted and recorded | Still with the sender | No |
| `reserved` | Money taken from the sender, not yet delivered | **Suspense account** | No |
| `completed` | Delivered | With the receiver | Yes |
| `reversed` | Delivery failed, money returned | Back with the sender | Yes |
| `failed` | Couldn't reserve (insufficient funds) | Never moved | Yes |

**Every state matches a position of the money in the ledger.** That's the key design idea: the state is never just a label. It can be checked against the ledger, so a bug that confuses the two is detectable.

### The suspense account

Where is money that has left Ama but hasn't reached Kofi? It must be *somewhere*, because the ledger must balance at every step. It goes to `suspense:transfers`, a new account kind (`suspense`) for money in flight:

| Step | Ledger entry | Ama | Suspense | Kofi |
|---|---|---|---|---|
| start | | 100 | 0 | 0 |
| reserve | Ama −30, Suspense +30 | 70 | 30 | 0 |
| complete | Suspense −30, Kofi +30 | 70 | 0 | 30 |
| *or* reverse | Suspense −30, Ama +30 | 100 | 0 | 0 |

That gives a new invariant, **INV-7: the suspense balance equals the total of all `reserved` transfers.** `find_suspense_mismatch()` checks it. A mismatch would mean money got stuck or vanished in flight. Reconciliation (Bit 10) will run it.

## 3. One committed step at a time

Each transition (`reserve`, `complete`, `reverse`) is its own function with its own **durable transaction**:

1. lock the transfer row;
2. check the current state allows this step;
3. write the ledger entry (`record_entry`);
4. update the state and record a `TransferEvent`;
5. commit.

Each commit is a **recovery point**. Crash between steps 1 and 5, and the whole step rolls back: the transfer is still in its previous state. Crash *between* two steps, and the transfer is in a well-defined intermediate state, with the money accounted for.

### Every step is idempotent

Calling `complete()` on a transfer that is already `completed` does nothing and returns it. Calling it on a `failed` one raises `InvalidTransition`. That makes `process_internal_transfer()` **resumable**: it runs `reserve` then `complete`, skipping whatever's already done. Call it once or ten times, from any state; the money moves once.

`test_crash_between_reserve_and_complete_can_be_resumed` makes `complete` crash, checks the transfer is `reserved` with the money in suspense, then calls `process_internal_transfer` again and checks it finishes.

## 4. The database enforces the state machine

As in Bits 2 and 4, the rules live in PostgreSQL too, so no code path can break them.

**A CHECK constraint ties state to ledger entries** (`transfer_state_matches_ledger`). For example, a `reserved` transfer *must* have a reserve entry and *must not* have a settle entry. Setting the state without writing the entry is impossible.

**A trigger allows only the arrows in the diagram.** A CHECK constraint sees one version of a row, so it can't express a *transition*. That needs the old and new values together, which only a `BEFORE UPDATE` trigger has (`OLD.state`, `NEW.state`). The trigger also refuses changes to the amount, the accounts or the currency, and replacing a ledger entry once linked.

**History is permanent:** transfers can't be deleted, and `TransferEvent` rows are append-only. `transfer.events` is a full audit trail: who moved when, from what to what, and why.

`test_transfers_and_their_events_are_permanent` shows the two layers separately. Django's `on_delete=PROTECT` refuses a delete before the database is even asked. A raw SQL `DELETE` bypasses Django, and the trigger still refuses.

## 5. Locks and their order

`_lock()` runs `SELECT … FOR UPDATE OF transfers_transfer`, which locks the **transfer row only**. Two workers can't advance the same transfer at once: the second waits, then sees the new state and skips the step.

Then `record_entry` locks the **account rows**, in id order (Bit 4). So the global lock order is always **transfer first, then accounts by id**. One consistent order everywhere means no deadlocks.

## 6. What changed in the API

| | Bit 5 | Bit 6 |
|---|---|---|
| Transfer id | ledger entry number (1, 2, 3…) | **UUID**, not guessable |
| Insufficient funds | `422` error | **`201`** with `"status": "failed", "failure_reason": "insufficient_funds"` |
| Unknown account / wrong currency | `422` | `422` (no transfer is created) |
| Retry with the same key | replays stored text | looks up the transfer, **resumes it if unfinished**, returns its current state |
| Look a transfer up | — | `GET /v1/transfers/<id>`, only by the client that created it |

Why `201` for a failed transfer? A transfer record now exists either way, so the request did create something; its outcome is in `status`. Payment APIs such as Paystack's report transfer outcomes the same way. A `422` still means "nothing was created".

Why **404**, not 403, for someone else's transfer? 403 would confirm that the id exists. 404 reveals nothing.

**A retry now resumes.** `test_retry_resumes_a_transfer_the_crashed_attempt_left_unfinished` crashes the server after reserving. The phone's retry, with the same key, finishes the same transfer instead of creating another.

## 7. Experiments

| Experiment | Result |
|---|---|
| Remove the transfer row lock; 5 workers advance one transfer at once | A worker with a stale copy tried to move a **completed** transfer back to `reserved`. **The database trigger refused** (`transition completed -> reserved is not allowed`). Money stayed safe, but the worker crashed |
| Real code | All 5 workers return `completed`; Ama debited once; 3 events recorded |

The same pattern as Bits 4 and 5: the database rule is the safety net, and the lock makes the normal path correct and quiet.

## 8. Known gaps

- **Nobody finishes abandoned transfers yet.** If the server crashes and the phone *never* retries, a transfer stays `reserved` forever, with money stuck in suspense. INV-6 ("every transfer ends in a final state") isn't guaranteed until a **recovery job** sweeps unfinished transfers (Bit 9).
- **The suspense account is a hot account.** Every transfer locks it twice. That's fine at our scale; to be measured in Bit 13.
- **Two ledger entries per transfer** instead of one. That's the price of being able to stop halfway; it's what makes reversal possible.

---

## Check your understanding

1. Why can't a transfer to an external bank happen inside one database transaction?
2. For each of the five states, where is the money? Why does the suspense account exist?
3. What is a recovery point? Where are they in `transfers/services.py`?
4. What makes `process_internal_transfer()` safe to call many times? Show what happens when it's called on a `reserved` transfer.
5. Why does the "only these transitions" rule need a trigger, when the "state matches the entries" rule works as a CHECK constraint?
6. What is the lock order, and why must it be the same everywhere?
7. Why is insufficient funds now `201 failed` instead of `422`? Do you agree with this choice? Argue one side.
8. **Try it:** create a transfer with `POST /v1/transfers`, then open it in the admin (`/admin/transfers/transfer/`) and read its event history. Then, in `manage.py shell`, try `Transfer.objects.filter(pk=...).update(state="reserved")` on it, and write down the error.
