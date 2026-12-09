# Bit 9: Payouts to other providers, status checks and the recovery job

**Goal:** let Ama send money to a customer of **another provider** (e.g. Kofi's number at `volta-wallet`). Our ledger and the provider must **always end up agreeing**, through crashes, lost events, timeouts and errors that hide what really happened.

Code: `providers/models.py` (`Payout`), `providers/payouts.py` (everything else), `providers/migrations/0002_payout_database_rules.py`. Commands: `consume_payouts`, `recover_transfers`. Tests: `tests/test_payouts.py`, plus one in `tests/test_kafka.py`.

This bit joins the three before it:
- **Bit 6:** the state machine holds the money safely in suspense;
- **Bit 7:** the client reports ACCEPTED, REJECTED or UNKNOWN;
- **Bit 8:** events trigger the provider call.

---

## 1. What a payout is in our ledger

Kofi isn't our customer, so he has no wallet with us. The money leaves our system. In our ledger, it goes to the provider's **settlement account**, `settlement:volta-wallet`. Its balance is what we owe volta-wallet, to be settled between the two companies later (Bit 10).

| Step | Ledger entry | Meaning |
|---|---|---|
| reserve | Ama −30, Suspense +30 | money taken, in flight |
| complete | Suspense −30, Settlement:volta +30 | volta-wallet paid Kofi; we owe volta-wallet 30 |
| *or* reverse | Suspense −30, Ama +30 | volta-wallet refused; Ama gets it back |

So a payout is an ordinary Transfer with the settlement account as its destination. A new `Payout` row stores what the ledger doesn't: **who** to credit at the provider, and **what we know** about that credit.

## 2. The flow

```
API request ─► create Transfer + Payout, reserve ─► 202 Accepted {"status": "reserved"}
                          │
                  outbox: transfer.reserved ─► relay ─► Redpanda
                                                          │
                                         payout worker (consume_payouts)
                                                          │
                                                 dispatch(): send credit
                                                          │
                ┌─────────────────────────┬───────────────┴──────────────┐
            ACCEPTED                   REJECTED                       UNKNOWN
         complete transfer          reverse transfer             wait; the recovery job
                                                                 asks the provider later
```

**Why does the API answer `202`, not `201`?** The provider call happens *after* the response, so the API answers quickly however slow the provider is. `202 Accepted` means "accepted for processing; not finished". The client follows the outcome with `GET /v1/transfers/<id>`, and in Bit 11 through a webhook.

## 3. The payout's own states

```
PENDING ──send──► ACCEPTED  (final)  → transfer COMPLETED
   ▲     ├──────► REJECTED  (final)  → transfer REVERSED
   │     └──────► UNKNOWN ──check──► ACCEPTED / REJECTED
   │                 │       └─ provider: "no record" ─► PENDING (send again)
   │                 └── unresolved for 24 h ──► NEEDS_REVIEW (a human decides)
```

The two most important rules:

1. **Only a definite "no" leads to a reversal.** UNKNOWN never does, however long it lasts. After 24 hours, an unresolved payout goes to **NEEDS_REVIEW**. The money stays in suspense, and a person looks into it with the provider. Payment companies have operations teams for exactly this.
2. **A decided payout never changes.** A PostgreSQL trigger forbids it. If "accepted" were flipped to "rejected", Ama would be refunded for money Kofi already has.

## 4. Why every step is safe to repeat

A payout can be handled twice: the event is redelivered, two workers race, or a crash is followed by recovery. That's safe because of three facts working together:

| Fact | From |
|---|---|
| The provider credits each **reference** (our transfer id) at most once | Bit 7, the provider's idempotency |
| A decided payout is never re-sent or overwritten (`record_result` checks under a row lock; a trigger backs it up) | this bit |
| `complete()` and `reverse()` do nothing if already done | Bit 6 |

That's why the payout worker doesn't need Bit 8's inbox. The inbox works by doing the work *inside* a database transaction, and `dispatch` can't run inside one, because it must never hold a transaction open while calling a provider. It's **idempotent by its state** instead. `test_four_workers_at_once_pay_once` runs four workers on one payout at the same instant: Kofi is paid once, and only one answer is recorded.

## 5. The recovery job (INV-6)

`recover_transfers` runs every 30 seconds. Each pass looks for work that something left behind, and leaves alone anything younger than 30 seconds, because the normal path may still be working on it:

| What it finds | Probably caused by | What it does |
|---|---|---|
| Transfer still `initiated` | crash before reserving | reserve it (and complete it, if internal) |
| Internal transfer still `reserved` | crash before completing | complete it |
| Payout decided, transfer still `reserved` | crash between recording and finishing | finish it |
| Payout `unknown`, check due | timeout, 5xx, network error | **status check** (`GET /credits/{ref}`) |
| Payout `pending` | event lost, worker crashed, or "not found" | send it (same reference) |
| Undecided for over 24 h | provider down, or something odd | **NEEDS_REVIEW**, never a reversal |

Status checks back off (30 s, 1 min, 2 min… at most every 30 min), so a provider that's down isn't hammered.

**Why is "not found" safe to re-send?** The provider says it has no record of our reference, so the credit didn't happen. If the original request is still on its way, the re-send uses the same reference, and the provider will credit it only once.

**Belt and braces:** even if Redpanda is down and no event ever arrives, the recovery job finds the `pending` payout and sends it. Events make payouts **fast**; recovery makes them **certain**.

## 6. Evidence

| Test or experiment | Result |
|---|---|
| Provider fails *after* crediting (`fail_after`) | UNKNOWN, money kept in suspense. The recovery check found the credit: completed, **1 send, 1 check, paid once** |
| Provider fails *before* crediting | The check said "not found", the payout was re-sent, then completed |
| Timeout | The check found the late credit: completed, paid once |
| Crash after the provider accepted, before we recorded it | Recovery re-sent; the provider recognised the reference: **paid once** |
| Unresolved for 25 h, provider unreachable | NEEDS_REVIEW; transfer still reserved, money still in suspense, **not refunded** |
| Chaos: 30 payouts (20% fail_before, 20% fail_after, 10% slow), then recovery | **every transfer final**; completed ⇔ provider credited, for each one; settlement = provider total; suspense 0 |
| **Experiment: treat UNKNOWN as REJECTED** (the "no answer means no" shortcut) | 6 of 30 transfers **reversed although Kofi was credited**. Ama paid 2,400, Kofi received 3,000: **20% of the money lost**. 6 tests failed |
| Live, separate processes | relay → Redpanda → payout worker → provider: completed. Then a `fail_after` payout: `unknown (http_500)`, and `recover_transfers` → `checked: 1` → completed, provider balance unchanged |

## 7. Known gaps

- **The payout worker calls providers one at a time.** A slow provider slows every payout behind it on that partition. Real systems use separate queues per provider and more workers.
- **NEEDS_REVIEW has no tools yet.** An operator can see these payouts in the admin, but there's no "resolve" action. That's later work (it would need an audited, two-person action).
- **The provider's money is never actually settled.** `settlement:volta-wallet` grows; settling it and checking it against the provider's own report is **reconciliation (Bit 10)**.
- **Requests to providers aren't signed.** Signing comes in Bit 11.

---

## Check your understanding

1. Where does the money go in our ledger when Ama pays Kofi at another provider? What does the settlement account's balance mean?
2. Why does the API return `202` for a payout? What should a client do next?
3. Why is UNKNOWN never turned into a reversal, even after 24 hours? Use the experiment's numbers.
4. "Not found at the provider" leads to a re-send. Why is that safe, even if the original request is still in flight?
5. Name the three facts that make it safe for four workers to dispatch the same payout at once.
6. Why doesn't the payout worker use the inbox from Bit 8?
7. List three different failures the recovery job repairs, and how.
8. **Try it:** start the provider (`python -m provider_sim.server --port 9001`), add Kofi with `POST /_accounts` on its `/docs` page, and set `fail_after_rate` to 1 with `PUT /_chaos`. Then make a payout through the API, run the relay and `consume_payouts`, and look at the payout in the admin. Wait 30 s, run `recover_transfers --once`, and explain each change you see.
