# Bit 8: Reliable events with the transactional outbox

**Goal:** whenever a transfer changes state, other parts of the system (notifications now, provider calls and reconciliation later) must hear about it. They must hear about it **exactly in effect once**: no lost messages, no invented ones, and duplicates made harmless, even when things crash at the worst moment.

Code: `messaging/` (outbox, relay, inbox), `notifications/` (the first consumer), `transfers/services.py` (`_record_history`). Tests: `tests/test_outbox.py` (no broker), `tests/test_kafka.py` (real Redpanda).

---

## 1. Why events, and why a broker?

When Ama's transfer completes, several things should follow: SMS notifications, a provider call (Bit 9), a reconciliation record (Bit 10). We *could* call them all directly from `complete()`, but then:

- `complete()` would need to know about every one of them, and grow forever;
- one slow or broken SMS gateway would slow down or break transfers.

Instead, `complete()` simply **announces** "transfer X completed". Anyone interested **subscribes**. A **message broker** sits in between: it stores the announcements and hands them to subscribers at their own pace. If the notifications service is down for an hour, the messages wait for it.

We use **Redpanda**, which speaks the same protocol as **Apache Kafka**, the industry standard. Key Kafka ideas:

| Term | Meaning |
|---|---|
| **Topic** | A named stream of messages, e.g. `transfer-events` |
| **Partition** | A topic is split into partitions; order is guaranteed *within* a partition |
| **Key** | Messages with the same key always go to the same partition. We use the transfer id, so **one transfer's events stay in order** |
| **Consumer group** | A named reader, e.g. `notifications`. The broker remembers how far each group has read (its **offset**) |
| **Offset commit** | The consumer saying "I'm done with everything up to here" |

## 2. The dual-write problem

The obvious code is wrong:

```python
transfer.save()            # commit to PostgreSQL
producer.send(event)       # send to Redpanda
```

These are **two different systems**, and no transaction covers both:

| Crash or failure | Result |
|---|---|
| After saving, before sending | Transfer completed, **nobody is told**. Lost message |
| Send first, then the save rolls back | Everyone is told about a transfer that **never happened**. Invented message |

Swapping the order just swaps which bug you get. This is called the **dual-write problem**, and it's one of the most common bugs in distributed systems.

## 3. The fix: the transactional outbox

Don't write to two systems. **Write the message into the same database, in the same transaction**, as the state change:

```
BEGIN
  UPDATE transfers_transfer SET state = 'completed' ...
  INSERT INTO transfers_transferevent ...
  INSERT INTO messaging_outboxmessage (type = 'transfer.completed', ...)   <- the outbox
COMMIT
```

Now the change and its message are **atomic**: both exist, or neither does. That's `_record_history()` in `transfers/services.py`, called at every state change.

Then a separate process, the **relay** (`manage.py relay_outbox`), repeatedly:

1. picks the oldest unpublished outbox rows (`FOR UPDATE SKIP LOCKED`);
2. sends them to Redpanda and **waits for the broker's confirmation** (`acks=all`);
3. marks them `published_at = now()` and commits.

## 4. At-least-once, and why duplicates are unavoidable

What if the relay crashes **after step 2 but before step 3**? Redpanda has the messages, but the outbox still says "unpublished", so the relay sends them **again**.

Could we mark them first, then send? Then a crash after marking but before sending loses them forever. **Experiment 1 below** shows exactly that.

So there are only two choices:

| Delivery | Risk |
|---|---|
| **At-most-once** (mark, then send) | messages can be **lost** |
| **At-least-once** (send, then mark) | messages can be **duplicated** |

"Exactly-once delivery" between two separate systems isn't possible in general. For payments, loss is unacceptable, so we choose **at-least-once**, and make duplicates harmless on the receiving side.

## 5. The inbox: idempotent consumers

Every message carries a unique `event_id`. The consumer keeps an **inbox** table: "consumer X has handled event Y", with a unique constraint. For each message (`handle_once()`), in **one** transaction:

1. `INSERT ... ON CONFLICT DO NOTHING` into the inbox (the same trick as Bit 5's idempotency keys);
2. if the row already existed, it's a duplicate: **skip** it;
3. otherwise do the work (create notifications) and commit both together.

Then, **only after that commit**, tell Redpanda "done" (commit the offset). A crash in between means Redpanda redelivers, and the inbox skips it.

> **at-least-once delivery + idempotent consumer = each effect happens exactly once**

That's what people usually mean by "exactly-once processing".

## 6. Ordering, and the one-relay rule

- **Within one transfer:** each step locks the transfer row (Bit 6), so step 2's outbox row is inserted only after step 1 committed. It therefore gets a higher id. The relay sends in id order, and the key (the transfer id) keeps them in one partition. **Order is preserved.**
- **Two relays:** `SKIP LOCKED` means they never send the same message (Experiment 2 shows what happens without locks). But they work on different batches at the same time, so a transfer's later event could overtake an earlier one. So: **run one relay**. A standby can take over if it dies.

## 7. Experiments

| Experiment | Result |
|---|---|
| Relay **marks published before sending** (at-most-once), broker down | All 3 messages marked published and **lost forever**. 3 tests failed |
| Relay **without row locks**, two relays running together | **36 messages sent for 18**: every message twice |
| Relay crashes after Redpanda confirmed (real broker) | All 3 events sent twice; the consumer received 6, **handled 3, skipped 3**; 2 notifications, not 4 |
| Live demo: one completed and one failed transfer | Relay sent 5; consumer handled 5 and created 3 SMS texts; a second consumer run received 0 (its offset was committed) |

## 8. Running it yourself

Three terminals, all in the project folder:

```powershell
docker compose up -d                                       # PostgreSQL + Redpanda
.venv\Scripts\python manage.py relay_outbox                # terminal 1: outbox -> Redpanda
.venv\Scripts\python manage.py consume_notifications       # terminal 2: Redpanda -> notifications
.venv\Scripts\python manage.py runserver                   # terminal 3: the API
```

Make a transfer through the API and watch it travel through terminals 1 and 2. See the results in the admin under **Notifications**, **Outbox messages** and **Inbox messages**. You can look inside Redpanda too:

```powershell
docker compose exec redpanda rpk topic consume transfer-events --num 3
```

## 9. Lessons and known gaps

- **Always wait for Kafka admin requests to finish.** A topic deletion that was never waited on left a background thread running, and the program couldn't exit. A temporary `AdminClient` object was freed before its answer arrived ("handle destroyed"). Keep a reference, and wait with `.result()`.
- **The outbox grows forever.** Published rows should be deleted after a while (e.g. 7 days). There's no clean-up job yet.
- **No schema for events.** Producer and consumer agree on the payload informally. Real systems version it (`"type": "transfer.completed.v1"`) or use a schema registry.
- **Development mode only.** Redpanda runs as one node in `dev-container` mode. Production needs three or more nodes, replication factor 3, and authentication.

---

## Check your understanding

1. What is the dual-write problem? Give both failure orders and what each one breaks.
2. How does writing the message to the outbox table fix it?
3. Why does the relay produce duplicates, and why can't we fix that by marking messages published first?
4. Explain "at-least-once delivery + idempotent consumer". Where in the code is each half?
5. Why must the consumer commit its database work *before* committing the offset to Redpanda? What goes wrong the other way round?
6. Why are one transfer's events delivered in order? Why could two relays break that?
7. What does `FOR UPDATE SKIP LOCKED` do differently from plain `FOR UPDATE`?
8. **Try it:** start the relay and the consumer, then make a transfer through the API. Stop the consumer, make two more transfers, then start it again. What happens to the messages sent while it was down? Explain using the word "offset".
