# Bit 0: Foundations (concepts before code)

*Sika* is Twi for money. This project is a ledger and transfer switch that moves money between simulated mobile-money wallets and banks, without ever losing or duplicating a pesewa.

Read this before any code is written. Every later bit builds on these ideas.

---

## 1. What a ledger is

A **ledger** is the authoritative record of every movement of money. A banking app's "balance" screen is only a summary; the ledger is the truth underneath it.

There are two ways to keep one.

**Single-entry** (how most beginners do it):

| account | balance |
|---|---|
| Ama | 100.00 |
| Kofi | 50.00 |

To move 20 from Ama to Kofi you run two updates: `Ama -= 20`, `Kofi += 20`. If the program crashes between the two updates, 20 cedis have vanished, and **nothing in the data shows it**. You also can't answer "why is Ama's balance 80?" because there's no history.

**Double-entry** (what every bank has used for about 500 years):

You never edit a balance. You record **entries**, and every entry has **postings** that sum to zero.

```
Entry #1  "Ama pays Kofi"            
  posting: Ama   -20.00
  posting: Kofi  +20.00
  ----------------------
  sum            0.00   ← must always be zero
```

A balance is just the **sum of all postings** for that account. This gives us:

- **Conservation:** money is never created or destroyed by accident, because every entry is balanced. The sum of *all* balances in the system is constant.
- **Audit trail:** every balance can be explained, entry by entry.
- **Atomicity is checkable:** an entry with postings that don't sum to zero is a bug that can be detected immediately.

> In real accounting, "debit" and "credit" have meanings that depend on the account type (asset or liability). We use the simpler, equivalent convention: **signed amounts that must sum to zero.** It's what modern ledgers such as TigerBeetle and Formance effectively do.

### Where does money come *from*?

If every entry sums to zero, how does a customer's wallet ever get money? Through **system accounts** that represent the outside world:

```
Entry #2  "Ama cashes in 100 at an agent"
  posting: settlement:agent-network   -100.00
  posting: wallet:ama                 +100.00
```

The settlement account goes negative. That's correct: it represents money that the outside world (the agent network) has handed into our system. Only some accounts are allowed to go negative, and customer wallets never are.

## 2. Money is stored as whole numbers (integers)

Try this in Python:

```python
>>> 0.1 + 0.2
0.30000000000000004
```

Computers store floating-point numbers in binary, and most decimal fractions (like 0.1) can't be represented exactly. Over millions of transactions, tiny errors add up to real money.

**Rule:** we store money as an integer count of the smallest unit, **pesewas** (1 GHS = 100 pesewas). GHS 20.50 is stored as `2050`. Conversion to "20.50" happens only when displaying it.

This decision is recorded in [ADR-0002](../adr/0002-money-as-integer-minor-units.md).

## 3. The ledger is append-only

Postings are **never updated or deleted**. A mistake is corrected with a new **reversing entry**:

```
Entry #3  "Reverse #1 (sent to wrong person)"
  posting: Kofi  -20.00
  posting: Ama   +20.00
```

Why bother? Because history you can rewrite is history you can't trust. Auditors and regulators (in Ghana, the Bank of Ghana) require the full record. Immutable records also make bugs easier to find, since the mistaken entry and its correction both remain visible.

## 4. Invariants: rules that must never break

An **invariant** is a statement that must be true at every moment, no matter what happens. We write them *before* the code, then design the code and tests around them.

| ID | Invariant |
|---|---|
| INV-1 | Every entry's postings sum to exactly zero |
| INV-2 | The sum of all account balances in the system is zero |
| INV-3 | A customer wallet's balance is never negative |
| INV-4 | Postings are never modified or deleted |
| INV-5 | Each client request (identified by its idempotency key) changes money at most once |
| INV-6 | Every transfer eventually reaches a final state: completed or reversed |
| INV-7 | Money in suspense equals the total of transfers in flight *(added in Bit 6)* |

INV-2 follows from INV-1, but we test it separately because it's a cheap, powerful health check of the whole system.

## 5. The hardest problem (a preview of later bits)

Suppose our switch asks a bank to credit Kofi's account, and the request **times out**. Did the bank credit him or not?

- If we assume "no" and retry, Kofi might be paid twice.
- If we assume "yes" and do nothing, Kofi might never be paid.

You **cannot** know from the timeout alone. Real payment systems handle this with three tools, each of which gets its own bit:

1. **Idempotency keys:** retries are safe because the bank recognises the repeated request.
2. **A transfer state machine:** an "unknown" state that is resolved by asking the bank to check the status.
3. **Reconciliation:** comparing records with the bank's statement and fixing differences.

This problem is the real engineering content of this project. A CRUD app never has to face it.

---

## Check your understanding

Write your answers in your own words in `docs/journal.md` under Bit 0. If you can't answer one, reread the section or ask me.

1. Ama has 100 in her wallet. Write the entry (postings) for Ama sending 30 to Kofi and paying a 1 cedi fee to the operator. Does it sum to zero?
2. Why can the `settlement:agent-network` account be negative, but `wallet:ama` cannot?
3. Write GHS 1,234.05 as it would be stored.
4. An operator mistakenly debited Kofi 50 cedis. Why must they not simply `DELETE` that entry?
5. In your own words: why can't the switch tell from a timeout whether a bank credit happened?
