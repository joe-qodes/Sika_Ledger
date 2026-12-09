# Bit 12: Security hardening

**Goal:** make the system harder to attack, and **write down** how it can be attacked and what stops each attack.

Code: the new `security` app (`crypto.py`, `fields.py`, `ratelimit.py`, `audit.py`, commands), production settings in `config/settings.py`, CI security steps. Tests: `tests/test_security.py`. Document: **[the threat model](../security/threat-model.md)**. Read it alongside this note.

---

## 1. Hashing vs. encrypting secrets

| | Hashing (API keys, passwords) | Encrypting (webhook secrets) |
|---|---|---|
| Can you get the original back? | No | Yes, with the key |
| When to use | You only need to **check** a value | You need to **use** the value |
| A stolen database reveals | nothing usable | nothing, **if the key isn't stolen too** |

We sign webhooks with the secret, so we need the real value. That means encrypting it, and keeping the **key somewhere other than the database**: an environment variable now, a secrets manager in production (Bit 13).

**Fernet** (from the `cryptography` library) is *authenticated encryption*: AES for secrecy, plus an HMAC so a ciphertext that was changed **fails to decrypt** instead of producing garbage. Each encryption is randomised, so equal secrets don't look equal in the database.

`EncryptedTextField` makes this invisible to the rest of the code: Python sees `whsec_...`, and the database holds `fernet:gAAAA...`. A migration encrypted the secret already stored in your development database, and rolling it back decrypts it again.

### Key rotation

`FIELD_ENCRYPTION_KEYS` is a **list**: the first key encrypts, and all of them can decrypt. To replace a key without downtime:
1. Put the new key first, and keep the old one after it.
2. Run `manage.py rotate_encryption_keys` to re-encrypt everything with the new key.
3. Remove the old key.

`test_key_rotation` does exactly this.

## 2. Rate limiting

A client in a retry loop, or an attacker with a stolen key, shouldn't be able to flood us or drain wallets at machine speed. Each API client gets:
- **60 transfer creations per minute;**
- **600 other requests per minute.**

Beyond that, the API answers `429 Too Many Requests` with a `Retry-After` header. One client hitting its limit doesn't affect any other.

The counter lives in PostgreSQL, so every server process shares it:

```sql
INSERT ... ON CONFLICT (key, window_start) DO UPDATE SET count = count + 1 RETURNING count
```

**One statement both counts and reads.** The experiment replaced it with "read the count, then write count + 1", and 10 simultaneous requests were counted as `1, 1, 1, 1, 1, 2…`. That's Bit 4's lost-update race again, in a new place.

**Trade-offs (known):**
- A fixed window allows a burst of up to 2× the limit at a window boundary.
- There's one database write per request. High-volume systems do this in Redis, or at the API gateway.

## 3. A tamper-evident audit log

An **audit log** answers "who did what, when, from where" for sensitive actions:
- API clients created;
- webhook endpoints added or removed;
- failed logins;
- rate-limit breaches;
- key rotations;
- payouts sent to human review.

It never contains secrets, not even part of a key.

**Append-only** (a trigger) stops our *application* from changing history. But a database administrator can switch triggers off. So each event also stores:

```
hash = SHA-256(previous event's hash + this event's contents)
```

That's a **hash chain**: the same idea as a blockchain, without the rest. Change one event, and its hash no longer matches its contents. Delete one, and the next event's "previous hash" points at nothing. `manage.py verify_audit_log` recomputes the whole chain. `test_tampering_by_someone_who_bypasses_the_trigger_is_detected` plays the DBA: it disables the trigger, edits one event and deletes another, and both changes are caught.

**Writers take turns.** Two events written at the same instant could both link to the same "previous" event and fork the chain. A PostgreSQL **advisory lock** (`pg_advisory_xact_lock`) makes writers queue. The experiment without it forked the chain on all 3 runs.

**What the chain can't prove:** that nothing was cut off the *end*. The fix is **anchoring**: regularly copying the latest hash somewhere the DBA can't change (threat model, R5).

## 4. Deployment settings

`manage.py check --deploy` is Django's own security checklist. Before this bit it reported 4 warnings: no HSTS, no HTTPS redirect, and two cookies allowed over plain HTTP. Now, with `DEBUG` off:
- **http is redirected to https;**
- **HSTS** tells browsers to use only https for this site, for a year;
- **cookies** are sent only over https;
- the proxy header is trusted **only** when `DJANGO_BEHIND_TLS_PROXY` says a proxy sets it. Trusting it otherwise would let anyone claim "this was https".

HSTS **preload** is left off on purpose: it's months to undo, so it's the domain owner's call. The warning is silenced only while preload is off, with the reason in the code.

CI now runs `check --deploy --fail-level WARNING` with a random, production-strength secret key.

**A lesson from this:** turning HTTPS redirects on would have broken **35 API tests in CI**, where `DEBUG` is off and the test client speaks http. We ran the tests with CI's settings *before* pushing, and found the failures on this machine. The tests now switch off only the redirect; `check --deploy` makes sure production keeps it.

## 5. Automated scanning

- **Ruff's Bandit rules (`S`)** run on every lint. Three findings in our code, all "standard random isn't for cryptography": the simulator's chaos dice (two) and retry jitter (one). Each is marked with the reason. Everything security-relevant already uses `secrets`.
- **`pip-audit`** checks our pinned dependencies against known-vulnerability databases, in CI. Result today: none found.

## 6. The threat model

Read **[docs/security/threat-model.md](../security/threat-model.md)**. It lists, per component, each STRIDE threat, its mitigation and the test proving it, and then the **residual risks**. The most important:

> **R1: any API client can debit any wallet it names.** The API is safe today only because it's meant for one trusted operator. Opening it to third parties would first need account ownership checks and customer authorisation (PIN/OTP).

Writing down what is *not* protected is as important as listing what is. An honest threat model is worth more to a reviewer than a long list of features.

---

## Check your understanding

1. Why are API keys hashed but webhook secrets encrypted? What does a stolen backup reveal in each case?
2. What does "authenticated" encryption add, and what happens when someone edits a ciphertext?
3. Describe the three steps of key rotation. Why must the old key stay until step 2 is done?
4. Why does the rate limiter use one `INSERT ... ON CONFLICT ... RETURNING` instead of reading, then writing? Which earlier bit had the same race?
5. How does a hash chain detect an edited event? A deleted one? What can't it detect?
6. Why do audit writers need an advisory lock? What happened without it?
7. What does HSTS do? Why is trusting `X-Forwarded-Proto` dangerous unless a proxy sets it?
8. Read the threat model. Pick one residual risk (R1–R8) and write a short plan to fix it: what you'd build, and how you'd test it.
