# Bit 14: The final review

**Goal:** check the finished system against **what it promised**, close the gaps honestly, and present it so a reviewer can understand it in five minutes and trust it in thirty.

Code: `transfers/services.py` (velocity rules), `messaging/shutdown.py`, `KAFKA_GROUP_PREFIX`, `loadtest/chaos.py`. Tests: `tests/test_velocity.py`, `tests/test_properties.py`, `tests/test_commands.py`, plus recovery and gap tests. Decisions: ADR-0017; amendments to ADR-0015. Documents: [case study](../case-study.md), [architecture](../architecture.md), [requirements with status](../requirements.md).

---

## 1. Review against the requirements, not against the code

Reviewing code finds bugs in what *was* built. Reviewing against the requirements finds what **wasn't** built. The Bit 0 requirements showed:

| Gap | Promised in | Fixed by |
|---|---|---|
| FR-11 asked for velocity rules *and* rate limits; only rate limits existed | Bit 0 (planned for Bit 11) | velocity rules (ADR-0017) |
| NFR-1 cited "property tests"; none existed | Bit 0 | `test_properties.py` |
| NFR-5 (kill any service) was argued, never shown | Bit 0 | `loadtest/chaos.py` |
| NFR-3/4 performance targets were missed, but never recorded | Bit 0 (measured in Bit 13) | marked ❌ with the reason |
| INV-7 was missing from the Bit 0 invariant table | added in Bit 6 | table updated |

**Why it happened:** each bit was planned from the *previous* bit, not from the requirements. Small gaps don't announce themselves. The fix is a checklist: every requirement gets a status and a piece of evidence.

## 2. Velocity rules

**Rate limits** protect *our service* from a client. **Velocity rules** protect *a customer* from a thief who has their phone, PIN or a client's API key. They cap how fast a wallet can be emptied: GHS 20,000 per 24 hours and 30 transfers per hour.

The design point is **where** the check runs. "Count recent transfers, then allow one more" is check-then-act, the same race as Bit 4's overdraft and Bit 12's counter. The check runs **after `record_entry` has locked the source wallet's row**, inside the same savepoint. A second transfer from that wallet waits for the lock, then sees the first. If a rule fails, the savepoint undoes the entry.

**The experiment:** with the check moved *before* the lock, **7, 10 and 7 of 10** simultaneous transfers got through a limit of 3. In its proper place, exactly 3 always do.

**And a surprise:** to test "transfers older than 24 hours don't count", I tried to backdate a transfer. **The Bit 6 trigger refused**: a transfer's recorded facts can't change, even from a test. The test moves the *clock* instead (`mock.patch` on `timezone.now`). History is immutable; time isn't.

## 3. Property-based testing

An example test checks one situation you thought of. A **property test** states a rule (*the ledger always agrees with a simple model, and every invariant holds*), and lets Hypothesis invent hundreds of situations: random cash-ins, transfers too large, transfers left in flight then completed or reversed.

**Testing the test.** I planted an off-by-one bug (a wallet may reach −1 pesewa), and **the property test passed**. Random amounts from 1 to 15,000 almost never land on exactly the balance + 1. **A property test only finds what its generators make likely.** Half the amounts are now "the balance ± 2". On the next run, Hypothesis found the bug, and **shrank** it to the smallest case:

```
operations=[('transfer', ['wallet:ama', 'wallet:kofi'], ('balance+', 0))]
```

That's *Ama, with GHS 0, sends 1 pesewa*. The Python check let it through; the **database constraint** stopped it. That's two layers of defence, seen in one test.

## 4. The chaos experiment (NFR-5)

`loadtest/chaos.py` runs 8 clients sending transfers, plus one sending 40 payouts. The payout client retries with the same idempotency key, like a real app. Meanwhile, the script **SIGKILLs** the API, the payout consumer, the relay and then **the database**, and restarts each.

| Check | Result |
|---|---|
| Unfinished transfers after 74 s | **0** |
| Acknowledged transfers missing | **0** of 816 |
| Payouts for 40 retried requests | **40** |
| Provider's balance vs. our accepted payouts | **equal** (40,000) |
| `verify_ledger`, reconciliation | **clean** |

**Don't trust a pass blindly.** I checked that the kills did real damage:
- the recovery job had to send **16 orphaned payouts**;
- **five workers crashed** when the database died, and Docker restarted them.

None of them has reconnection code, and none needs it. Every step is a transaction, and every handler is idempotent, so the simplest recovery (**crash and restart**) is always safe. That's called *crash-only design*.

## 5. Coverage: a map of what you haven't tested

Coverage was 92% overall. The useful part was the list of **untested lines**:
- **Two recovery paths for internal transfers** (a crash with no client retry). The chaos run didn't reach them either, because client retries finished those transfers first. They're now tested, and they were correct.
- **Every command was at 0%.** These are exactly what each container runs: a wrong argument would only appear in production. They're now tested, the Kafka ones against the real Redpanda.

CI now fails if coverage drops below 90%. That keeps the number honest, but doesn't make it a goal. A test exists to catch a specific bug, not to colour a line green.

## 6. A flaky test that found two production bugs

The new command tests passed, then failed, then passed. **A flaky test is a bug report you haven't read yet.**

1. **Shared consumer groups.** The stack had its own database and topic, but its Kafka consumer groups had the same names as development's, on the same broker. Every new consumer forced the other environment to rebalance. Fixed with `KAFKA_GROUP_PREFIX` (the stack uses `stack.`).
2. **SIGTERM ignored.** `docker stop` (and every deploy) sends SIGTERM. Python's default is to die immediately, **skipping `finally:`**, so consumers never left their group. After an ordinary restart, the group was **still stalled 20 seconds later**, with a ghost member and no events processed. Now SIGTERM takes the same exit path as Ctrl+C. The group is stable, with 1 member, within 2 seconds.

Neither bug would ever show in a unit test. Both would have hurt every deploy.

## 7. Presenting the work

- **The case study** tells the story with evidence, and includes what wasn't achieved (NFR-3/4) and why. An interviewer trusts a candidate who reports their own misses.
- **The architecture document** is a new engineer's map: components, the life of a payout, the invariants, and a failure table.
- **The requirements** say met or not met, with evidence for each.
- **While writing the case study, I misremembered two earlier experiment results.** I checked them against the journal before publishing. Write-ups drift from facts; check every number against the record.

---

## Check your understanding

1. Why did reviewing against the requirements find gaps that thirteen bits of careful work had missed? What habit would have caught them earlier?
2. What's the difference between rate limits and velocity rules? Who does each protect?
3. Why must the velocity check run after `record_entry`? Name the two earlier bits where the same race appeared.
4. Why did the first property test miss the planted bug? What changed, and what does "shrinking" give you?
5. In the chaos run, how did you know the kills actually hit in-flight work? Why don't the workers need reconnection code?
6. Coverage found two untested recovery paths that the chaos run also missed. Why did the chaos run miss them?
7. Explain how a SIGTERM without a handler leaves a "ghost" in a Kafka consumer group, and what that costs on every deploy.
8. NFR-3 and NFR-4 weren't met. How would you explain this in an interview, and what would you try first to improve it?
