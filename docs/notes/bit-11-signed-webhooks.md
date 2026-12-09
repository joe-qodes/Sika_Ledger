# Bit 11: Signed webhooks

**Goal:** when a transfer reaches a final state, **tell the client's server** with an HTTP POST, instead of making it ask over and over. The webhook must be **signed**, so the client can prove it came from us; **reliable**, so it's retried until accepted; and **safe for us to send**, so it can't be turned against our own network.

Code: `webhooks/` (`signing.py`, `urls_guard.py`, `services.py`, models, commands), `api/views.py` (endpoint API), `api/representations.py`, `provider_sim/client_app.py` (a simulated client). Tests: `tests/test_webhooks.py`, plus one in `tests/test_kafka.py`.

---

## 1. Polling vs. webhooks

After Bit 9, a payout returns `202` and finishes later. The client's options:

- **Polling:** `GET /v1/transfers/<id>` every few seconds. It's wasteful, slow to notice, and multiplies our load by the number of waiting clients.
- **Webhooks:** the client registers a URL once, and **we** call it when something happens.

```
POST /v1/webhook-endpoints {"url": "https://shop.example/hooks"}
  ← 201 {"id": 1, "url": "...", "secret": "whsec_..."}   ← the secret is shown ONCE
```

We send webhooks for **final** states: `transfer.completed`, `transfer.failed` and `transfer.reversed`. Each carries the **same JSON as `GET /v1/transfers/<id>`** (`api/representations.py` is shared by both), so clients parse one format.

## 2. Why sign them?

The client's webhook URL isn't secret: it's in their code, their logs, maybe their documentation. Without a signature, **anyone** could POST `{"type": "transfer.completed", "amount": 99999900}` to it, and a careless shop would ship goods for a payment that never happened.

### HMAC-SHA256

When the endpoint is registered, we generate a random **secret** known only to us and the client. For every webhook:

```
Sika-Signature: t=1796790322,v1=5257a869e7ec...

v1 = hex( HMAC-SHA256( key = secret, message = "1796790322." + raw body ) )
```

**HMAC** is a hash mixed with a secret key. Without the key you can't produce a matching value, and changing one byte of the message changes the whole result. The receiver recomputes it with its copy of the secret and compares. That gives:

| Property | Because |
|---|---|
| **Authenticity:** it came from us | only holders of the secret can compute `v1` |
| **Integrity:** nothing was changed | any change to the body breaks the match |
| **Freshness:** it isn't an old message replayed | the timestamp is **inside** the signed message, and receivers refuse anything over 5 minutes old |

Three details that are easy to get wrong:

1. **Sign the timestamp, not just the body.** Otherwise an attacker takes a captured webhook, writes a fresh `t=`, and resends it. (Experiment 1.)
2. **Verify the raw bytes, then parse.** If the receiver parses the JSON and re-serialises it before checking, spacing or key order may differ, and the signature fails.
3. **Compare with `hmac.compare_digest`, not `==`.** `==` stops at the first wrong character, so the time it takes reveals how much of a guess was right. Repeated many times, that **timing attack** recovers a valid signature character by character. `compare_digest` always takes the same time.

**Rotating a secret:** a header may carry several `v1=` values. During a rotation we sign with both the old and new secret, so the receiver accepts either while it switches over (`test_two_signatures_allow_rotating_the_secret`).

**Why not store the secret hashed, like API keys (Bit 5)?** An API key is only ever *checked*, and a hash is enough for that. A webhook secret must be *used* to compute signatures, so we need the real value. It should be **encrypted** at rest, which is part of Bit 12's secrets handling.

## 3. Reliable delivery

```
transfer event ─► consume_webhooks ─► WebhookDelivery rows (one per endpoint)
                    (inbox, Bit 8)           │
                                  send_webhooks: sign, POST, record result
                                     2xx ─► delivered
                                     else ─► retry after 1 m, 5 m, 30 m, 2 h, 6 h, 12 h, 24 h
                                     8 failures (~2 days) ─► failed
```

- **A delivery is a row,** like an outbox message, so a crash loses nothing.
- **Unique (endpoint, event id):** a redelivered event never creates a second delivery.
- **Backoff:** a client that's down for an hour isn't hammered, and still gets everything when it's back.
- **Two senders never send the same delivery:** `FOR UPDATE SKIP LOCKED`, as in Bit 8's relay. The lock is held during the HTTP call, but it covers only that delivery row, which nothing else needs.

### At least once, again

If the client processes the webhook but answers too slowly, we record a timeout and **send it again**. `test_a_slow_client_gets_the_event_twice_and_processes_it_once` shows this: received twice, processed once, because the client **deduplicates by `Sika-Event-Id`**. This is Bit 8's lesson from the other side: now **our clients** must be idempotent consumers, and our documentation must tell them so.

Order isn't guaranteed either. A retried webhook can arrive after a later one. Clients should treat `GET /v1/transfers/<id>` as the source of truth.

## 4. SSRF: when the URL is chosen by someone else

Our server makes requests to **URLs that clients choose**. That's dangerous. An attacker could register:

| URL | What it would reach |
|---|---|
| `http://169.254.169.254/latest/meta-data/` | the cloud provider's metadata service, which hands out **credentials** |
| `http://localhost:5432/` | our own database |
| `http://10.0.0.7/admin` | internal services that trust anything inside the network |

This is **SSRF (server-side request forgery)**: using *our* server to make requests the attacker can't make. It has caused real breaches, including Capital One's in 2019. Our defences (`webhooks/urls_guard.py`):

1. **https only** (plain http only when `WEBHOOK_ALLOW_HTTP`, i.e. in development).
2. **Resolve the host name, and refuse it if any address is not public:** private, loopback, link-local, reserved. A name like `localhost` is resolved first, so it can't hide behind a friendly name.
3. **Check at registration *and* before every delivery.** A name that resolved to a public address yesterday may resolve to `10.0.0.7` today ("DNS rebinding").
4. **Never follow redirects.** A public URL could answer `302 → http://10.0.0.7/`. (Experiment 2: with redirects followed, our server **really tried to connect to 10.0.0.7**.)
5. **No credentials in URLs.**

**Known limit:** there's a tiny gap between our DNS check and httpx's own lookup. Closing it fully means connecting to the IP address we checked, or sending all webhooks through an **egress proxy** that enforces these rules. That's the usual production setup.

## 5. Evidence

| Test or experiment | Result |
|---|---|
| Signature checks | changed body, wrong secret, too old, from the future, malformed: all refused |
| Old webhook with an edited `t=` | refused |
| SSRF guard | http, ftp, 127.0.0.1, localhost, 169.254.169.254, 10.x, 192.168.x, `[::1]` and user:pw URLs refused; a public https IP allowed |
| Completed transfer | 1 delivery, verified by the client, payload = `GET /v1/transfers/<id>` |
| Client answers 500, then recovers | retried after about 1 minute, delivered on attempt 2 |
| Client too slow | sent twice, processed once (by event id) |
| Client down for good | `failed` after 8 attempts |
| Client has the wrong secret | it refuses us with 400; we keep retrying |
| Address blocked at delivery time | the client is never contacted |
| Two senders at once | 6 deliveries, 6 requests, no duplicates |
| **Experiment 1:** timestamp not signed | the replay test failed |
| **Experiment 2:** follow redirects | our server tried to reach **10.0.0.7** |
| Live, separate processes | API → relay → Redpanda → `consume_webhooks` → `send_webhooks` → client verified it. A forged webhook got **HTTP 400** |

## 6. Known gaps

- **Secrets are stored unencrypted** (Bit 12).
- **No endpoint auto-disable:** a dead endpoint costs 8 attempts per event, forever. Real platforms disable endpoints that keep failing, and email the owner.
- **No way to replay deliveries:** no "resend failed webhooks" API for clients.
- **Only transfer final states are announced.** No event filtering per endpoint.

---

## Check your understanding

1. Why are webhooks better than polling, for us and for the client?
2. What three things does verifying `Sika-Signature` prove? Which part of the header protects which one?
3. Why must the timestamp be inside the signed message? Describe the attack if it weren't.
4. Why `hmac.compare_digest` instead of `==`? Explain a timing attack in your own words.
5. Why can't the webhook secret be stored as a hash, like an API key?
6. Our client app received one webhook twice. Why is that unavoidable, and what must clients do about it?
7. What is SSRF? Name three addresses an attacker might target, and our five defences.
8. **Try it:** start the server, create an API key, register `http://127.0.0.1:9100/webhooks`, and start `python -m provider_sim.client_app --port 9100 --secret <your secret>`. Make a transfer, then run `relay_outbox --once`, `consume_webhooks --idle 5` and `send_webhooks --once`. Then stop the client app, make another transfer, run the commands again, and look at the delivery in the admin. What happens when you restart the client app?
