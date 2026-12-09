# Engineering journal

One entry per bit, newest at the bottom. Each entry records what was built, why, what was learned, and open questions. Write the "My understanding" parts yourself: they're the raw material for interviews.

---

## Bit 0: Foundations (2026-12-08)

**Built:** no code. Requirements (`requirements.md`), invariants, ADR-0001 (double-entry, append-only ledger), ADR-0002 (money as integer pesewas), and the bit roadmap (`../README.md`).

**Why:** the invariants decide the data model, and the data model decides almost everything else. Changing them after writing code is expensive.

**My understanding:** *(answer the five questions at the end of `notes/bit-00-foundations.md` here)*

1.
2.
3.
4.
5.

**Open questions:**
-

---

## Bit 1: Project setup (2026-12-08)

**Built:**
- **Project:** a Django 6.1 project (`config/`) with a `ledger` app.
- **Configuration:** settings read from environment variables. Startup fails if the secret key is missing with `DEBUG` off.
- **Database:** PostgreSQL 17 in Docker Compose (host port 5433).
- **Health check:** a `GET /health/` endpoint that returns 503 when the database is unreachable.
- **Tests:** 12 pytest tests, all passing against real PostgreSQL.
- **Tooling:** pinned dependencies, ruff linting and formatting, and a GitHub Actions CI workflow.
- **Decision:** ADR-0003 (PostgreSQL everywhere, including tests).

**Why:** every later bit needs a reproducible environment, a real database and automated tests from day one.

**Verified:** `pytest` → 12 passed. `ruff check` and `ruff format --check` → clean. `manage.py check` → no issues. Also passed with `DJANGO_DEBUG=false`, as CI runs it.

**Decisions made along the way:**
- **Python 3.15:** kept the installed version. Django 6.1.4, psycopg 3.3.10 and DRF 3.18.3 all install and pass the tests on it.
- **App on the host for now:** the Django app runs directly on Windows for fast feedback, and only PostgreSQL runs in Docker. The app gets a container in a later bit.

**My understanding:** *(answer the six questions at the end of `notes/bit-01-setup.md` here)*

1.
2.
3.
4.
5.
6.

**Open questions:**
-

---

## Bit 2: Ledger data model (2026-12-09)

**Built:**
- **Models:** `Account` (code, name, kind, currency), `JournalEntry` and `Posting` (entry, account, signed amount in pesewas).
- **Migration 0001:** the tables, plus CHECK constraints for nonzero amounts, valid account kinds and the currency format.
- **Migration 0002:** PostgreSQL triggers that make entries and postings append-only, freeze each account's currency and kind, and check every entry's balance at commit (≥ 2 postings, sum = 0, one currency).
- **Admin:** read-only pages for inspecting the ledger.
- **Tests:** 22 new tests in `tests/test_ledger_model.py`, 34 in total, all passing.
- **Decision:** ADR-0004 (enforce invariants in the database).

**Why:** Python-level checks can be bypassed (`queryset.update()`, raw SQL, other services). The database is the one place every write must go through.

**Verified:**
- `pytest`: 34 passed.
- Lint and format: clean.
- Migration check: no missing migrations.
- Migration 0002 tested in both directions: applied, reversed and re-applied cleanly.

**Problems hit and what they taught:**
- **Teardown failure:** `test_posting_amount_cannot_be_zero` failed at teardown. Django runs all deferred checks at the end of every test, and the test had left an entry with no postings. Fixed by giving that entry valid postings. The deferred balance check caught a sloppy test.
- **Wrong error type:** the currency value `GHS1` raised `DataError`, not `IntegrityError`, because the column is `VARCHAR(3)` and rejects it first. Moved it into its own test that expects the right error.

**Local setup note:** `.env` now points to my own database, user and password. It's git-ignored; CI uses its own values.

**My understanding:** *(answer the six questions at the end of `notes/bit-02-data-model.md` here)*

1.
2.
3.
4.
5.
6.

**Open questions:**
-

---

## Bit 3: Posting service and transactions (2026-12-09)

**Built:**
- **Posting service:** `ledger/services.py`, with `post_entry()` as the single way money moves.
  - It validates the lines, loads all accounts in one query, enforces a single currency, and checks for overdrafts using each account's net change.
  - It writes inside `transaction.atomic(durable=True)`.
- **Typed errors:** `InvalidEntry`, `UnknownAccount`, `CurrencyMismatch` and `InsufficientFunds`, all subclasses of `LedgerError`.
- **Read functions:** `get_balance()`, `get_history()` (avoids N+1 queries) and `get_total_of_all_balances()` (the INV-2 check).
- **Demo command:** `seed_demo` creates demo accounts and entries.
- **Tests:** 20 new tests in `tests/test_services.py`, 54 in total, all passing.
- **Decision:** ADR-0005 (single posting service).

**Why:** one entry point means the rules are written, tested and reviewed once. Typed errors let the API (Bit 5) give precise responses.

**Verified:**
- `pytest`: 54 passed. Lint, format and migration checks are clean.
- `seed_demo`: final balances sum to exactly 0, and the overdraft attempt was refused. Running it a second time adds nothing.

**Known gap:** the overdraft check is a check-then-act race. Two concurrent transfers can both read the old balance and overdraw a wallet. No current test catches it, because every test runs requests one at a time. Bit 4 reproduces it and fixes it.

**Tooling note:** ruff also formats Python code blocks inside Markdown files. It changed comment spacing in `bit-02-data-model.md`, and would have failed CI's format check on the aligned examples in the Bit 3 notes. Markdown is now excluded in `pyproject.toml`, so only `.py` files are linted and formatted.

**My understanding:** *(answer the seven questions at the end of `notes/bit-03-posting-service.md` here)*

1.
2.
3.
4.
5.
6.
7.

**Open questions:**
-

---

## Bit 4: Concurrency, locks and cached balances (2026-12-09)

**Built:**
- **Reproduction tests first:** `tests/test_concurrency.py` holds two tests that run 10 real threads. One races 10 transfers against a single wallet; the other sends transfers both ways between two wallets at once (the deadlock check).
- **Migration 0003:**
  - a cached `Account.balance` column, backfilled from existing postings;
  - a statement-level trigger that applies each INSERT's net change per account;
  - a protection trigger, using `pg_trigger_depth()`, that refuses any other balance change;
  - a CHECK constraint so customer wallets are never negative (INV-3 is now enforced in the database).
- **`post_entry` locking:** it now locks all accounts with `SELECT … FOR UPDATE ORDER BY id` before checking balances.
- **New read functions:** `get_balance()` reads the cached column; `compute_balance_from_postings()` recomputes from scratch; `find_balance_mismatches()` is the drift detector.
- **`Account.save()`:** never writes the balance column on updates.
- **Tests:** 8 new tests, 62 in total, all passing.
- **Decision:** ADR-0006.

**Why:** the Bit 3 overdraft check was a check-then-act race.

**Evidence (before and after):**

| Run | Result |
|---|---|
| Bit 3 code | 10 of 10 GHS 30 transfers succeeded from GHS 100. Ama ended at **−GHS 200** |
| Without `select_for_update()` | 3 ok, 1 refused cleanly, 6 stopped by the database constraint (raw `IntegrityError`). Money safe, errors unfriendly |
| Locking in line order instead of id order | `deadlock detected` |
| Final code | 62 passed |

**Problems hit:** three Bit 2 tests failed after the change. They debited Ama's *empty* wallet, which the new constraint correctly refuses. I changed them to debit a settlement account, so each still tests its original rule. The failure was the new rule doing its job.

**Known costs:** hot accounts (settlement accounts, busy merchants) now serialise requests, to be measured in Bit 13. And no slow work (network calls) may happen inside `post_entry`.

**My understanding:** *(answer the eight questions at the end of `notes/bit-04-concurrency.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 5: Transfer API and idempotency keys (2026-12-09)

**Built:**
- **`api` app:**
  - `ApiClient`: API keys stored only as SHA-256 hashes, plus a `create_api_client` command.
  - Bearer-token authentication, required on every endpoint.
  - `IdempotencyRecord`: unique per (client, key).
  - `run_once()`: claims the key with `INSERT … ON CONFLICT DO NOTHING RETURNING id`, then records the entry and saves the response in one durable transaction.
  - A strict pesewas field (rejects `"3000"`, `3000.0` and `true`).
  - One error format (`{"error": {"code", "message", "details"}}`).
- **Endpoints:** `POST /v1/transfers` and `GET /v1/accounts/<code>`.
- **Ledger:** new `record_entry()` writes inside a caller-owned transaction; `post_entry()` now wraps it.
- **Tests:** `tests/helpers.py` holds the shared `run_concurrently()`, and the Bit 4 tests now use it. 32 new tests in `tests/test_api.py`, 94 in total, all passing.
- **Decision:** ADR-0007.

**Evidence:**
- **Concurrent retries:** 10 identical requests at the same instant gave one transfer and ten identical 201s (9 replayed). Ama was debited once. Stable across 3 repeated runs.
- **Crash test:** a failure after the entry is written leaves no record and no money moved, and the retry then succeeds normally.
- **Experiment:** naive check-then-insert made 9 of 10 concurrent retries crash with `IntegrityError` (500s), so the clients never learned the outcome. Code restored afterwards.
- **Live server:** first request 201; same key again gave 201 with `Idempotent-Replayed: true` and the same transfer id; no API key gave 401. Ama's balance was GHS 144.00, as expected.

**Problems hit:** `GET /v1/accounts/<unknown>` crashed with `'Http404' object has no attribute 'get_codes'`. My error handler assumed every exception was a DRF exception, but Django's `Http404` isn't one. Fixed by converting `Http404` and `PermissionDenied` to their DRF equivalents first, and the test now checks the error code too.

**Noticed:** replayed bodies have reordered keys, because `jsonb` doesn't keep key order. The data is equal but not byte-identical. Documented as a limitation.

**My understanding:** *(answer the seven questions at the end of `notes/bit-05-transfer-api.md` here)*

1.
2.
3.
4.
5.
6.
7.

**Open questions:**
-

---

## Bit 6: Transfer state machine (2026-12-09)

**Built:**
- **`transfers` app:**
  - A `Transfer` model (UUID ids) with states `initiated → reserved → completed | reversed`, plus `initiated → failed`.
  - A `TransferEvent` audit trail.
  - Services `create_transfer`, `reserve`, `complete`, `reverse` and `process_internal_transfer`. Each step is its own durable transaction (a recovery point) and is idempotent.
- **Suspense account:** a new account kind, `suspense`, and the account `suspense:transfers` for money in flight. New invariant INV-7: suspense balance = total of reserved transfers (`find_suspense_mismatch()`).
- **Database rules:**
  - a CHECK constraint ties each state to its ledger entries;
  - a `BEFORE UPDATE` trigger allows only valid transitions and freezes the amount, accounts, currency and linked entries;
  - transfers are never deleted, and events are append-only.
- **API:**
  - `POST /v1/transfers` creates a transfer with the idempotency record, then drives it forward. A retry **resumes** an unfinished transfer.
  - Insufficient funds is now `201` with `status: failed`.
  - New `GET /v1/transfers/<uuid>`, visible only to the creating client (404 otherwise).
- **Tests:** 117 in total, all passing.
- **Decision:** ADR-0008.

**Why:** external providers (Bits 7–9) are slow and unreliable. A transfer must survive crashes between steps, and must never hold locks during a network call.

**Evidence:**
- **Crash after reserve:** the transfer is left `reserved` with the money in suspense, and resuming completes it. Through the API, the client's retry with the same key finishes the same transfer.
- **Concurrency:** 10 concurrent transfers of GHS 30 from GHS 100 gave 3 completed, 7 failed, and suspense back to 0. Five workers advancing one transfer moved the money once.
- **Experiment:** without the transfer row lock, a stale worker tried `completed -> reserved`. The **database trigger refused it**; money stayed safe, but the worker crashed. Code restored afterwards.
- **Live server:** a completed transfer with a UUID; fetching it back works; a too-large transfer gives `failed`/`insufficient_funds`; suspense balance 0.

**Problems hit:**
- **API contract change:** 3 existing API tests failed because insufficient funds is now `201 failed` (not 422), and a transfer now writes 2 ledger entries. Both are deliberate changes, recorded in ADR-0008, and the tests were updated.
- **Testing two layers:** testing "transfers can't be deleted" with the ORM only hit Django's `PROTECT` rule, never the database trigger. Split it into two checks: ORM delete (Django refuses) and raw SQL `DELETE` (PostgreSQL refuses).
- **A useless assertion:** while reviewing my own test, I found one that compared a value with itself, so it could never fail. Removed it.

**Known gap:** a transfer abandoned mid-way, with no client retry, stays non-final until the Bit 9 recovery job exists.

**My understanding:** *(answer the eight questions at the end of `notes/bit-06-transfer-state-machine.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 7: Simulated providers and failure injection (2026-12-09)

**Built:**
- **`provider_sim/`:** a simulated wallet operator, written as a separate FastAPI service.
  - Its own customer accounts; `POST /credits`, idempotent by reference; and `GET /credits/{ref}` for status checks.
  - Seeded failure injection: `fail_before`, `fail_after` and `slow`.
  - Runs as its own process (`python -m provider_sim.server`) or in a background thread on a real localhost port for tests.
- **`providers/client.py`:**
  - classifies every result as ACCEPTED, REJECTED or UNKNOWN (strict: REJECTED only on a clear "no");
  - retries UNKNOWN with the same reference, using exponential backoff with full jitter;
  - offers `check_credit()` for status checks;
  - records transport failures as `not_connected`, `timeout` or `network_error`.
- **`manage.py chaos_credits`:** compares our outcomes with the provider's truth.
- **Dependencies:** httpx, fastapi and uvicorn, all pinned.
- **Tests:** 17 new tests in `tests/test_providers.py`, against a real HTTP simulator. 134 in total, all passing; the provider tests were stable over 3 repeated runs.
- **Decision:** ADR-0009.

**Why:** external transfers (Bit 9) need a client that never mistakes "don't know" for "no", and a provider that can fail on demand.

**Evidence:**
- **Ambiguity, shown directly:** `fail_before` and `fail_after` both give UNKNOWN (5xx). The truth differs: 0 vs 3,000 pesewas credited.
- **Chaos run** (300 credits; 10% fail_before, 10% fail_after, 5% slow; seed 1):
  - No retries: 229 accepted, **71 unknown (37 credited, 34 not)**.
  - 3 attempts: 298 accepted, **2 unknown (both credited)**, attempts per credit {1: 231, 2: 51, 3: 18}.
  - Zero double credits in both.
- **Experiment:** with the simulator's deduplication removed, a `fail_after` credit was paid **3 times** (9,000 vs 3,000). Retries are only safe against an idempotent provider. Code restored afterwards.

**Problems hit:** `test_provider_down_is_unknown` expected a network error but got `timeout`. On Windows, connecting to a closed localhost port is retried by the OS, so the 1 s limit expires during *connecting*. That means the request never left, which is different from a timeout after sending. The client now reports `not_connected` for connect failures and connect timeouts.

**My understanding:** *(answer the eight questions at the end of `notes/bit-07-simulated-providers.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 8: Transactional outbox and reliable events (2026-12-09)

**Built:**
- **Infrastructure:** Redpanda (Kafka-compatible) in `compose.yaml`, pinned to v26.3.1, port 19092; `confluent-kafka` client.
- **`messaging` app:**
  - `OutboxMessage`, with a partial index on unpublished rows;
  - `InboxMessage`, unique per (consumer, event id);
  - `publish_event()`, which must run inside a transaction;
  - `relay_batch()` (`FOR UPDATE SKIP LOCKED`, send, wait for confirmation, then mark);
  - `KafkaPublisher` (`acks=all`, idempotent producer);
  - `handle_once()` (the inbox, via `ON CONFLICT DO NOTHING`);
  - `consume()`, with manual offset commits after the database commit.
- **Transfers:** every state change writes an outbox message in the same transaction (`_record_history`), keyed by transfer id.
- **`notifications` app:** the first consumer. It turns completed, failed and reversed events into SMS texts.
- **Commands:** `relay_outbox` and `consume_notifications`.
- **Tests:**
  - 16 without a broker (`test_outbox.py`, using a fake broker) and 2 against real Redpanda (`test_kafka.py`, marked `kafka`).
  - Without a broker, the `kafka` tests skip locally and fail in CI.
  - 152 in total, all passing.
- **Decision:** ADR-0010.

**Why:** notifications, provider calls (Bit 9) and reconciliation (Bit 10) must react to transfers without being called directly, and without lost or invented events (the dual-write problem).

**Evidence:**
- **Atomicity:** a rolled-back completion left no "completed" message.
- **Broker down:** nothing lost; sent once the broker returned.
- **Relay crash after confirmation:** each event sent twice. Real Redpanda: received 6, handled 3, skipped 3; 2 notifications, not 4.
- **Experiment 1:** marking published *before* sending, with the broker down, **lost all 3 messages**.
- **Experiment 2:** without row locks, two relays sent **36 messages for 18**. Code restored after both.
- **Live demo:** a completed and a failed transfer produced 5 events. The relay sent 5, and the consumer created 3 SMS texts. A second consumer run received 0, because the offset was committed.

**Problems hit:**
- **A Kafka script wouldn't exit:** a `delete_topics` request was never waited on, and its background thread blocked the exit. Fix: always wait with `.result()`.
- **"Handle destroyed" errors in test cleanup:** a temporary `AdminClient` was freed before its answer arrived. Fix: keep a reference while waiting.
- **The pytest marker wasn't registered:** my script checked for the word "markers", which `--strict-markers` already contained. Added the line explicitly.
- **Docker Desktop had stopped:** restarted it; PostgreSQL came back with its data.
- **Git Bash rewrote `/usr/bin/rpk` into a Windows path:** fixed with `MSYS_NO_PATHCONV=1`.

**Known gaps:**
- published outbox rows are never cleaned up;
- no event schema versioning;
- single-node development broker.

**My understanding:** *(answer the eight questions at the end of `notes/bit-08-outbox-and-events.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 9: Payouts, status checks and the recovery job (2026-12-09)

**Built:**
- **`Payout` model** (providers app): a one-to-one with `Transfer`, with statuses pending, unknown, accepted, rejected and needs_review. Database trigger: a decided payout never changes, its recipient never changes, and it is never deleted.
- **`providers/payouts.py`:**
  - `create_payout_transfer` (destination = `settlement:<provider>`);
  - `advance_transfer` (payouts stop at reserved);
  - `dispatch`, `record_result`, `finish` and `check`;
  - `recover` (INV-6) and `find_unfinished`;
  - `handle_payout_event`.
- **API:**
  - `POST /v1/transfers` accepts `payout: {provider, account_number}` instead of `destination`, and returns `202`;
  - responses include a `payout` object;
  - new error code `unknown_provider`.
- **Events and notifications:** events now carry payout details, and the SMS names the real recipient ("0241234567 (volta-wallet)").
- **`consume()`:** gained `use_inbox=False` for handlers that call providers.
- **Commands:** `consume_payouts` (the payout worker) and `recover_transfers` (the recovery job).
- **Tests:** 17 new in `test_payouts.py`, plus 1 Redpanda test. 170 in total, all passing; the payout tests were stable over 3 extra runs.
- **Decision:** ADR-0011.

**Why:** paying customers of other providers. The ledger must match what the provider really did, every time, including when we can't tell what it did.

**Evidence:**
- **`fail_after`:** UNKNOWN, then the status check found the credit and the transfer completed. 1 send, 1 check, paid once.
- **Crash after the provider accepted:** recovery re-sent with the same reference, and it was paid once.
- **Unresolved for 25 h:** needs_review, money still in suspense, not refunded.
- **Four workers at once:** paid once, and only one answer recorded.
- **Chaos run:** 30 payouts with 50% injected failures, then recovery. Every transfer final; for each one, completed ⇔ provider credited; settlement = provider total; suspense 0.
- **Experiment: UNKNOWN treated as REJECTED.** 6 of 30 reversed although credited. Ama paid 2,400, Kofi received 3,000: 20% lost. 6 tests failed. Code restored.
- **Live, separate processes:**
  - payout → relay → Redpanda → `consume_payouts` → provider → completed;
  - then a `fail_after` payout went `unknown (http_500)`, and `recover_transfers` → `checked: 1` → completed, provider balance unchanged.

**Problems hit:**
- **The measuring script printed nothing** the first time: it used the `volta` fixture without importing it. Fixed by moving the fixture to `conftest.py`.
- **A blocked file write:** a safety check timed out on writing `providers/models.py`, and the retry worked.
- **A "0" in recovery reports:** `needs_review: 0` showed up even when nothing changed. It now reports only non-zero counts.
- **A consumer reading old events:** the payout worker received 7 events in the live demo, because a new consumer group reads the topic from the start. It ignored the 5 that weren't payouts, which shows why handlers must ignore events they don't care about.

**My understanding:** *(answer the eight questions at the end of `notes/bit-09-payouts-and-recovery.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 10: Reconciliation (2026-12-09)

**Built:**
- **Simulator:**
  - each credit records its details and processing time;
  - `GET /reports/settlement?date=` returns a CSV settlement report;
  - test-only `PATCH /_credits/{ref}` (fee, lost record, other business day) and `POST /_credits/phantom` (a payment we never sent).
- **`reconciliation` app:**
  - models `SettlementReport`, `ReportLine`, `ReconciliationRun` and `Break`, all append-only (trigger);
  - `fetch_report`, `parse_report` (strict, whole-file) and `import_report` (SHA-256, versions);
  - `reconcile`, which matches by reference across all dates and checks totals and our own settlement balance.
- **Command:** `reconcile`, which exits 1 on critical breaks.
- **Tests:** 20 new in `test_reconciliation.py`. 190 in total, all passing.
- **Decision:** ADR-0012.

**Why:** every earlier safeguard checks our records against our own rules. Only a comparison with the provider's records catches fees, lost or extra payments, and our own bugs.

**Evidence:**
- **Clean day:** matched 3, breaks 0, our total = their total = settlement balance.
- **Each break kind reproduced:**
  - fee → amount_mismatch;
  - Bit 9's bug → paid_but_reversed (the money lost shows as the difference in totals);
  - phantom → unknown_to_us;
  - lost record → awaiting report, then missing_at_provider after 48 h;
  - manual adjustment → ledger_inconsistent;
  - duplicate lines → duplicate_in_report.
- **Offsetting errors:** totals equal, 2 critical breaks found.
- **Corrected report:** the break disappeared; both versions kept.
- **Bad files:** rejected whole, with the line number; nothing stored.
- **Experiment:** naive "in both lists = matched" made 6 tests fail. Code restored.
- **Live:**
  - a clean run, plus "awaiting report 2" for Bit 9 payouts the restarted simulator forgot;
  - after a fee and a phantom payment: 2 CRITICAL breaks, exit code 1.

**Problems hit:**
- **A broken string literal:** a script I used to edit the simulator turned `"\n"` into a real line break inside a string. Fixed by hand; ruff reported it as a syntax error.
- **A chain of commands stopped early** (on an unused import in the empty admin file), but a later line still printed "migrations round-trip ok". No migrations existed yet, so that "ok" proved nothing. Re-ran each step separately and checked with `showmigrations`. **Lesson: check the evidence, not the success message.**

**My understanding:** *(answer the eight questions at the end of `notes/bit-10-reconciliation.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 11: Signed webhooks (2026-12-09)

**Built:**
- **`webhooks` app:**
  - `WebhookEndpoint` (client, URL, `whsec_` secret, active flag) and `WebhookDelivery` (unique per endpoint and event; status pending, delivered or failed; attempts; next attempt);
  - `signing.py`: `sign`, `verify` (HMAC-SHA256 over `"<t>." + raw body`; 300 s tolerance; constant-time compare; several `v1` values for rotation);
  - `urls_guard.py`: the SSRF guard (https only; all resolved addresses must be public; no credentials in URLs);
  - `services.py`: `enqueue_for_event` and `deliver_due` (SKIP LOCKED, 5 s timeout, no redirects, 7-step backoff, failed after 8 attempts).
- **API:**
  - `POST/GET /v1/webhook-endpoints` (the secret is shown once) and `DELETE /v1/webhook-endpoints/<id>` (deactivates);
  - `api/representations.py` now holds the transfer JSON shared by API responses and webhooks.
- **Commands:** `consume_webhooks` (uses the inbox) and `send_webhooks`.
- **Simulators:**
  - `provider_sim/client_app.py`: a client that verifies signatures, deduplicates by event id, and can be told to misbehave;
  - `BackgroundServer` is now a generic runner.
- **Tests:** 35 in `test_webhooks.py`, plus 1 Redpanda end-to-end test. 226 in total, all passing; the webhook tests were stable over 3 runs.
- **Decision:** ADR-0013.

**Why:** payouts finish after the API has answered. Clients need to be told reliably, and must be able to tell our webhooks apart from forgeries. Our server must not be usable to reach internal addresses.

**Evidence:**
- **Forgery attempts:** a changed body, the wrong secret, an old or future timestamp, a malformed header, and an old webhook with an edited `t=` were all refused.
- **SSRF:** 127.0.0.1, localhost, 169.254.169.254, 10.x, 192.168.x and `[::1]` were refused.
- **Retries:** a client returning 500 got the webhook on attempt 2. A slow client received it twice and processed it once. A client down for good led to `failed` after 8 attempts.
- **Re-checking at delivery:** a blocked address was never contacted.
- **Two senders:** no duplicates.
- **Experiment 1:** with the timestamp left out of the signature, the replay test failed.
- **Experiment 2:** with redirects followed, our server tried to connect to **10.0.0.7**. Code restored after both.
- **Live, separate processes:** API → relay → Redpanda → consume_webhooks → send_webhooks → the client verified it and printed the transfer. A forged webhook got HTTP 400.

**Problems hit:**
- One test used the `api_key` fixture, which only exists in `test_api.py`.
- One line was too long for ruff.
- In the live demo, my `tail` picked up the newest log file, which was the demo's own output. Read the client app's log directly.
- The relay sent 16 messages, including undelivered events left over from earlier demos.

**My understanding:** *(answer the eight questions at the end of `notes/bit-11-signed-webhooks.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 12: Security hardening (2026-12-09)

**Built:**
- **`security` app:**
  - `crypto.py` + `EncryptedTextField` (Fernet; keys in `FIELD_ENCRYPTION_KEYS`; `rotate_encryption_keys`);
  - `ratelimit.py` (per-client fixed windows via one atomic upsert; 60 transfers and 600 requests per minute; 429 with `Retry-After`; `prune_rate_limits`);
  - `audit.py` + `AuditEvent` (append-only trigger, SHA-256 hash chain, advisory lock, `verify_audit_log`).
- **Webhook secrets encrypted at rest.** The migration encrypted the existing secret, and rolling it back decrypts it.
- **Audit events** for auth failures, API client creation, webhook endpoint changes, rate-limit breaches, key rotation, and payouts sent to review.
- **Production transport settings:** SSL redirect, HSTS, secure cookies, an opt-in trusted proxy header, opt-in HSTS preload. `check --deploy` went from 4 warnings to 0.
- **CI:** `check --deploy --fail-level WARNING`, `pip-audit`, Ruff Bandit rules (`S`).
- **Threat model:** `docs/security/threat-model.md`.
- **Tests:** 16 in `test_security.py`. 242 in total, passing locally and with CI's settings.
- **Decision:** ADR-0014.

**Why:** correctness isn't security. Secrets were in plaintext; nothing stopped API abuse; there was no record of sensitive actions; production settings were incomplete.

**Evidence:**
- **Encryption:** the database holds `fernet:gAAAA...`; a different key can't read it; an altered ciphertext is refused; rotation works.
- **Rate limiting:** 5 requests with a limit of 3 gave 201, 201, 201, 429, 429, with one audit event. Reads are unaffected, and other clients too. 10 simultaneous hits were counted 1 to 10 exactly.
- **Audit chain:** a DBA-style edit and delete (trigger disabled) were both detected.
- **Experiment 1:** without the advisory lock, the chain forked on 3 of 3 runs.
- **Experiment 2:** with read-then-write counting, 10 simultaneous requests were counted as 1, 1, 1, 1, 1, 2…. Code restored after both.
- **Scans:** `pip-audit` found no known vulnerabilities. Bandit found 3 non-cryptographic `random` uses, all deliberate (chaos, jitter) and annotated.

**Problems hit:**
- **CI would have broken:** the HTTPS redirect, on when `DEBUG` is off, would have failed 35 API tests, and a missing encryption key would have stopped settings loading. Both found by running the suite with CI's environment locally. Fixed with an autouse fixture and a CI-only key.
- **A trap in `.env.example`:** an empty `FIELD_ENCRYPTION_KEYS=` would have given an empty key list. Commented the line out, and empty values now fail at start-up.
- **A wrong citation:** the threat model cited a test name that doesn't exist. Found by checking every cited name against the test files.
- **Audit spam:** my first rate-limit audit code would have logged every refused request; it now logs the first per window.
- **`dbshell` needs `psql`, which isn't installed;** used a Django shell query instead.

**My understanding:** *(answer the eight questions at the end of `notes/bit-12-security-hardening.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 13: Containers, observability and load testing (2026-12-09)

**Built:**
- **Containers:**
  - one image for every process (multi-stage, non-root, Gunicorn, WhiteNoise);
  - `compose.yaml` with a `--profile app` stack: 11 long-running services, plus a one-shot `migrate`, with their own database and topic;
  - secrets generated per machine (`deploy/make_local_env.py`);
  - CI builds the image and checks it isn't root.
- **Observability** (`observability` app):
  - `/metrics` (token-protected): HTTP counts and a latency histogram by **route pattern**, plus business metrics read from the database;
  - Prometheus with 5 alerts; a Grafana dashboard provisioned from the repository;
  - JSON logs; request IDs carried through outbox events into every consumer.
- **`verify_ledger`:** checks every invariant on demand.
- **`loadtest/`:** a load generator that also samples what PostgreSQL is waiting on.
- **Sharded suspense** (16 accounts) after the load test found the bottleneck.
- **Tests:** 258 in total (+16), passing locally and with CI's settings.
- **Decisions:** ADR-0015, ADR-0016.

**Why:** to run the system as production would, see inside it, and learn its limits from evidence.

**Evidence:**
- **The demo payout** went through every container to the provider and completed. Its request ID (`demo-payout-1`) appeared in logs from 4 containers.
- **Load test, one suspense account:** a plateau at ~32 transfers per second; p99 2.76 s at 40 clients; **1,905 of 1,905 lock waits on `suspense:transfers`**.
- **Load test, 16 shards:** ~58 per second (1.8×); p99 1.43 s; the bottleneck moved to WAL disk writes.
- **After 9,855 transfers:** all invariants hold, zero 5xx errors, outbox empty, maximum relay lag 0.52 s.
- **Experiment 1:** `complete` recomputing the shard left +3,000 / −3,000 in two shards, a total of 0. The test now checks every shard. Code restored.
- **Experiment 2:** raw paths as metric labels; 1,000 requests gave 17,000 time series (17 with route patterns). Two tests failed. Code restored.

**Problems hit:**
- **The build failed in `collectstatic`:** the Bit 0 rule "no DB password with DEBUG off" did its job. Fixed with an explicit build-only placeholder.
- **The stack would have shared my development database** (and couldn't decrypt its webhook secret). Gave it its own database and topic.
- **Grafana downloaded plugins at every start;** disabled.
- **The HTTPS redirect would have blocked health checks and Prometheus;** exempted those two internal paths.
- **Django's duplicate 4xx warnings had no request ID;** set Django's request logger to ERROR.
- **My first sharding test checked only the total,** which would have hidden stranded money. Found by thinking through the experiment before running it.
- **A Bit 12 CI line had been merged into one line** by a script edit. Fixed with the editor and validated the YAML. A regex did the same thing again this bit.
- **A `manage.py shell` banner** leaked into a shell variable: Django 6 prints "N objects imported". Used the ID from the API response instead.
- **The threat model** promised R2/R3 "in Bit 13". Corrected to still open, and added R9 (plain-HTTP internal endpoints).

**My understanding:** *(answer the eight questions at the end of `notes/bit-13-deploy-observe-load.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

---

## Bit 14: The final review (2026-12-09)

**Built:**
- **Requirements audit:** every FR/NFR marked met or not met, with evidence.
- **Velocity rules (FR-11):** per customer wallet, checked under the wallet's row lock, audited when they block; an index on `(source, created_at)`.
- **Property-based test (NFR-1):** Hypothesis + a model of the ledger, with boundary-seeking amounts.
- **Chaos experiment (NFR-5):** `loadtest/chaos.py` kills 4 services under load and checks 7 claims.
- **Coverage enforced in CI (≥ 90%).** New tests for the commands (Kafka ones against Redpanda), 2 recovery paths and 5 smaller gaps.
- **Operational fixes:** consumer-group prefix per environment; clean exit on SIGTERM.
- **Documents:** case study, architecture, final notes, ADR-0017, ADR-0015 amendments, an updated threat model, a README with an at-a-glance table and the real bit history.
- **Tests:** 280 (+22). Coverage 92.4%.

**Why:** to check the finished system against its own promises, close gaps honestly, and present it.

**Evidence:**
- **Velocity:** exactly 3 of 10 simultaneous transfers pass a limit of 3. **Experiment:** checking before the lock let through 7, 10 and 7.
- **Property test:** passed 60 random scenarios. **Experiment:** a planted off-by-one was **missed** by uniform amounts, then found and shrunk to one operation once amounts targeted the balance ± 2.
- **Chaos:** 776 internal transfers + 40 payouts acknowledged; 0 unfinished after 74 s; 0 acknowledged transfers lost; 40 payouts for 40 requests; provider total = ours; invariants and reconciliation clean. The recovery job sent 16 orphaned payouts; 5 workers crashed and restarted when the database died.
- **SIGTERM:** before the fix, a restarted consumer group was still `PreparingRebalance` with 2 members 20 s later. After it, `Stable` with 1 member within 2 s.
- **Review:** no secrets in the git history; 0 broken document links; `pip-audit` clean on dev dependencies too.

**Problems hit:**
- **The requirements audit found** FR-11 half-built, no property tests, NFR-5 never demonstrated, NFR-3/4 unrecorded, and INV-7 missing from the Bit 0 table.
- **The Bit 6 trigger refused my test's backdating** of a transfer. The test now moves the clock instead.
- **The first property test missed a planted bug.** Its generators had to aim at boundaries.
- **Coverage showed** two untested internal-recovery paths, and every command at 0%.
- **A flaky command test** revealed two production bugs: consumer groups shared between environments, and SIGTERM skipping `consumer.close()`.
- **Two experiment figures in my case study draft were wrong** (Bits 4 and 8). Corrected against this journal.
- **The README claimed "Python 3.13+",** which was never tested. It now says 3.15.
- **Not done:** OpenAPI documentation (planned for this bit in Bit 0).

**My understanding:** *(answer the eight questions at the end of `notes/bit-14-final-review.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Looking back on the whole project:**
-

---

## Bit 15: A customer web app (2026-12-09)

**Built:**
- **The `customers` app**, with server-rendered pages at `/app/`: sign in, wallet home, send money (form → confirm), cash out, transfer status.
- **Models:** `Customer` (user ↔ one wallet) and `CustomerRequest` (form token → transfer, unique per customer).
- **Sign-in:** phone + password, limits per phone and per IP (with a new `peek` in the rate limiter), password validators, a 15-minute idle timeout, POST-only sign-out, audit events.
- **Commands:** `register_customer` (interactive password) and `cash_in` (an agent deposit).
- **Tests:** 38 in `test_customers.py` (318 in total). Coverage 92.4%.
- **Decision:** ADR-0018. The threat model, requirements (FR-13; the frontend moved into scope), README and architecture are updated.

**Why:** customers needed a way to use their wallets, and a customer app requires the wallet ownership the API never had (threat model R1).

**Evidence:**
- **The money path:** a send completes; a double submit sends once; six kinds of edited confirm data move nothing; insufficient funds is explained; a cash-out becomes a reserved payout, and its page keeps refreshing.
- **Access:** a recipient sees an incoming transfer; anyone else gets `404`; staff can't use the app; forms without CSRF tokens get `403`.
- **Sign-in:** 3 failures lock a phone even against the right password; one IP trying many phones is stopped; the error message is identical for known and unknown phones.
- **Experiment 1:** without the ownership filter, another customer saw the transfer (`200` instead of `404`).
- **Experiment 2:** without the form token, a double submit sent the money twice. Code restored after both.
- **The live stack:** signed in as a demo customer, and saw the name and balance; the CSS was served in production mode.

**Problems hit:**
- **Django accepted "1234" as a password:** `AUTH_PASSWORD_VALIDATORS` had never been configured. Caught by a test.
- **Customer tests took 50 s** because of deliberately slow password hashing. Tests now use a fast hasher (10 s); production is unchanged.
- **Catching every `IntegrityError`** as "already submitted" would have hidden other errors. It's narrowed to a duplicate token.
- **`Decimal("1e40").quantize()`** raises its own error. Caught and shown as a friendly message.
- **A script edit mangled a `\n`** in the Mermaid diagram (again). Used the editor.
- **The full suite went from ~93 s to ~160 s.** It wasn't the code: an unchanged file slowed 3×, and the database disk measured about 7 ms per synced write.

**My understanding:** *(answer the eight questions at the end of `notes/bit-15-customer-web-app.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-

## Bit 16: The operations dashboard (2026-12-09)

**Built:**
- **The `operations` app** at `/ops/` for staff: overview, needs attention, search, transfer story and audit log.
- **Two roles:** viewers (`is_staff`) and operators (with the new `operations.act` permission).
- **Two audited actions:** ask a provider again about an UNKNOWN / needs-review payout, and retry a failed webhook delivery once.
- **`observability/snapshot.py`:** one function for the system's numbers, now used by both `/metrics` and the overview.
- **Fixed:** the money filter showed negative amounts wrongly (`divmod` rounds down).
- **Tests:** 24 in `test_operations.py` (342 in total). Coverage 92.6%.
- **Decision:** ADR-0019. The threat model (new section; R7 widened to `/ops/`), requirements (FR-14), README and architecture are updated.

**Why:** some situations wait for a person by design (payouts in review, reconciliation breaks, failed webhooks), and support needs to trace a customer's complaint without database access.

**Evidence:**
- **Access:** signed-out visitors and customers are sent to the staff sign-in; a viewer gets `403` on actions; a GET on an action gets `405`; a POST without CSRF gets `403`.
- **Actions:** an operator's check turned a needs-review payout into accepted, and the transfer completed (not refunded). It was audited with before/after. A webhook retry kept `attempts = 8`.
- **Search:** finds transfers by transfer ID, request ID, account code and a customer's phone (typed with spaces). Searches and views are audited; opening the page is not.
- **Experiment 1:** without the permission check, a viewer could act: 2 tests failed.
- **Experiment 2:** with a retry that resets attempts, the "one retry" test failed (`0 == 8`). Code restored after both.
- **The live stack:** a staff sign-in reached the overview (invariants "Hold", view only), and search found 50 transfers for `wallet:load-001`.

**Problems hit:**
- **An included template lost the `sika` filters.** `{% include %}` doesn't inherit `{% load %}`.
- **`divmod(-1250, 100)` is `(-13, 50)`,** so a GHS 12.50 debit would have shown as "GHS -13.50".
- **A manual sign-in landed on `/app/` instead of `/ops/`.** Git Bash had rewritten `next=/ops/` into a Windows path, and Django's open-redirect guard rejected it. The app was right; the shell wasn't.
- **A settings probe failed because I guessed the dev database password.** I ran the same probe inside the stack container instead, rather than reading `.env`.

**My understanding:** *(answer the eight questions at the end of `notes/bit-16-operations-dashboard.md` here)*

1.
2.
3.
4.
5.
6.
7.
8.

**Open questions:**
-
