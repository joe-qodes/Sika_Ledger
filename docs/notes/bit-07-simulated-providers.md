# Bit 7: Simulated providers, failure injection and the three outcomes

**Goal:** build the "outside world", a simulated wallet operator or bank that we can make fail on purpose. Then build the client that talks to it and correctly reports **what we know and what we don't**.

Code: `provider_sim/` (the simulator, a separate FastAPI service), `providers/client.py` (our side). Tests: `tests/test_providers.py`. Report: `manage.py chaos_credits`.

---

## 1. Why simulate a provider?

A real switch sends credits to other companies' systems: mobile-money operators, banks. We can't use real ones, and even if we could, we couldn't make them fail on demand. A **simulator** gives us two things a real provider never would:

1. **Failure on demand**, with a seeded random generator, so a failure run can be repeated exactly.
2. **The truth.** Tests can look inside the simulator and see whether a credit *really* happened. That's how we can check that our client never lies.

### It's a separate service

The simulator is its own web service, written in **FastAPI** rather than Django. Sika Ledger reaches it **only over HTTP**: no shared database, no shared code. That's how it is with a real bank. Tests start it on a real localhost port in a background thread, so **timeouts and connection errors are real**, not faked with mocks. You can also run it on its own:

```powershell
.venv\Scripts\python -m provider_sim.server --name volta-wallet --port 9001
# then open http://127.0.0.1:9001/docs for its interactive API page
```

## 2. The provider's API

| Endpoint | Purpose |
|---|---|
| `POST /credits` | Credit a customer: `{reference, account_number, amount, currency}` |
| `GET /credits/{reference}` | **Status check:** "did you receive this credit, and what happened?" |
| `PUT /_chaos`, `POST /_accounts` | Test-only controls; a real provider has nothing like these |

**The provider is idempotent by `reference`.** The same reference is never credited twice; a repeat gets the original answer back. Real providers require this for exactly the reason we used idempotency keys in Bit 5. We'll use our **transfer id** as the reference.

## 3. Three ways to fail, and the one question that matters

| Mode | What the provider does | Credited? | What we see |
|---|---|---|---|
| `fail_before` | Returns 503 straight away | **No** | an error (5xx) |
| `fail_after` | Credits the customer, *then* returns 500 | **Yes** | an error (5xx) |
| `slow` | Waits, then credits and answers, after we've stopped waiting | **Yes** | a timeout |

Look at the first two rows. **From our side they're identical**: both are a 5xx error. But in one the money was delivered and in the other it wasn't. Nothing in the response can tell them apart. This is the timeout problem from Bit 0, now running on your machine.

## 4. Three outcomes, not two

The client (`providers/client.py`) turns every possible ending into exactly one of:

| Outcome | Meaning | Examples |
|---|---|---|
| **ACCEPTED** | definitely credited | `201` with `"status": "accepted"` |
| **REJECTED** | definitely **not** credited | `422` `account_not_found`, `account_blocked`; other 4xx |
| **UNKNOWN** | we can't tell | timeout, connection failure, 5xx, `408`, `429`, a `2xx` with a body we can't read |

**The rule:** call something REJECTED only when the provider *clearly said no*. Everything else is UNKNOWN.

Why so strict? Because of what happens next (Bit 9). A rejected transfer is **reversed**: the sender gets the money back. If we wrongly called a `fail_after` "rejected", Kofi would keep the money *and* Ama would be refunded. The system would have paid twice, and nobody would notice until reconciliation. **Mistaking UNKNOWN for REJECTED is how payment systems lose money.**

Some details:

- **408 and 429 are 4xx, but UNKNOWN.** "Request Timeout" and "Too Many Requests" mean "not processed, try later", not "no".
- **A 2xx with an unreadable body is UNKNOWN.** A success code alone isn't proof, if we can't read what was accepted.
- **Not all network failures are equal.** The client records *when* it failed:
  - `not_connected`: the connection was never made, so the request **certainly** never arrived;
  - `timeout`: it was sent, and the provider may have done it;
  - `network_error`: the connection broke mid-way.

  All are UNKNOWN for now, but Bit 9 can use the difference.

We learned the last point from a failing test. On Windows, connecting to a closed localhost port doesn't fail instantly. Windows retries for a while, so our 1-second limit expired first. The test expected "connection refused" and got "timeout". That timeout happens while *connecting*, which means the request never left. So the client now distinguishes it.

## 5. Retries with backoff

UNKNOWN outcomes are retried, up to `max_attempts`, with the **same reference**.

**Why is retrying safe?** Only because the provider is idempotent by reference. To prove it, we temporarily removed the provider's deduplication and ran the tests. With `fail_after`, Kofi was credited **three times** (GHS 90 instead of 30), once per attempt. **Retries are only safe when the other side is idempotent.**

**Exponential backoff with jitter.** Between attempts the client waits a random time between 0 and `base × 2^(attempt−1)`, capped at `backoff_cap`:

- **Exponential:** each wait is longer, so a struggling provider gets room to recover instead of being hammered.
- **Jitter (randomness):** if a provider blips and 10,000 clients fail at the same moment, waiting a *fixed* time would make them all retry at the same moment too, knocking it over again. This is called a "thundering herd". Random waits spread them out.

A clear REJECTED is **never** retried: asking again won't change a "no".

## 6. The chaos run

`manage.py chaos_credits` sends 300 credits to a misbehaving simulator, then compares what we were told with what really happened. With 10% `fail_before`, 10% `fail_after`, 5% `slow`, seed 1:

| We were told | No retries: credited | not credited | 3 attempts: credited | not credited |
|---|---|---|---|---|
| accepted | 229 | 0 | 298 | 0 |
| rejected | 0 | 0 | 0 | 0 |
| unknown | **37** | **34** | **2** | 0 |
| *double credits* | | 0 | | 0 |

What it shows:

1. **The client never lies.** Every ACCEPTED really was credited.
2. **UNKNOWN really is unknown.** Without retries, 71 credits ended UNKNOWN, and they split almost evenly between credited and not. Any guess would be wrong about half the time.
3. **Retries shrink the problem but never remove it.** With retries, 2 credits stayed UNKNOWN (both had `fail_after` on every attempt). Something must still resolve them. That's the **status check** (`check_credit`), and it's Bit 9's job.
4. **No double credits**, thanks to the provider's idempotency.

Try it with your own settings, e.g. `--fail-after 0.3 --attempts 1 --seed 7`.

## 7. What's not done yet

- **Nothing calls the provider from a real transfer yet.** Bit 8 adds reliable messaging (the outbox), and Bit 9 wires external transfers through the state machine: reserve, send credit, then complete on ACCEPTED, reverse on REJECTED, and on UNKNOWN wait and resolve with a status check.
- **No authentication between us and the provider.** Real integrations sign requests (HMAC) or use mutual TLS; signed webhooks come in Bit 11.
- **The simulator keeps its state in memory**, so restarting it forgets everything. That's fine for its purpose.

---

## Check your understanding

1. `fail_before` and `fail_after` both return a 5xx. Why can't our client tell them apart, and why does it matter?
2. Why is it dangerous to treat UNKNOWN as REJECTED? Describe exactly who ends up with what money.
3. Why are `408` and `429` classified as UNKNOWN, while `422` is REJECTED?
4. What makes it safe to retry a credit? What happened when the provider stopped deduplicating?
5. What problem does jitter solve that plain exponential backoff doesn't?
6. Why is a `not_connected` failure "more certain" than a `timeout`?
7. In the chaos run without retries, 71 credits ended UNKNOWN. If you had to guess for all of them, how many would you get wrong? What does that tell you about guessing?
8. **Try it:** run `.venv\Scripts\python manage.py chaos_credits --fail-after 0.3 --attempts 1`, then again with `--attempts 5`. Record both tables and explain the difference.
