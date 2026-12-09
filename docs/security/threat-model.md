# Sika Ledger threat model

- **Last reviewed:** 2026-12-09 (Bit 15: customer web app added)
- **Method:** STRIDE per component, then a ranked list of residual risks.

A threat model answers four questions:
1. What are we building?
2. What can go wrong?
3. What are we doing about it?
4. Did we do a good job?

Every mitigation below points to the code or test that implements it, so the answer to question 4 can be checked rather than believed.

---

## 1. What we are building

```
 Client apps ──HTTPS──► API (Django/DRF) ──► PostgreSQL (ledger, transfers, outbox, audit)
     ▲                       │                        │
     │ signed webhooks       │                 outbox relay
     │                       │                        ▼
 send_webhooks ◄── consume_webhooks ◄────────── Redpanda ──► consume_payouts ──HTTP──► Providers
                                                          └► consume_notifications
 recover_transfers, reconcile (scheduled jobs) ◄──────── Provider settlement reports
```

**What we protect, most valuable first:**
1. **Money:** customer balances, and money in flight in suspense.
2. **Ledger integrity:** the record of who owns what.
3. **Secrets:** API keys, webhook secrets, encryption keys, `SECRET_KEY`.
4. **Personal data:** names, phone numbers, transaction history.
5. **Availability:** people depend on mobile money for daily payments.

**Trust boundaries:**
- the internet → our API;
- our system → providers (they are other companies);
- our system → client webhook URLs (chosen by clients);
- operators and DBAs → production data.

## 2. STRIDE

STRIDE is a checklist of six kinds of attack: **S**poofing, **T**ampering, **R**epudiation, **I**nformation disclosure, **D**enial of service, **E**levation of privilege.

### API (client → us)

| Threat | Example | Mitigation | Evidence |
|---|---|---|---|
| **S**poofing | Calling the API as another client | 256-bit random API keys, stored only as SHA-256 hashes; Bearer auth | `api/models.py`; `test_api.py` auth tests |
| **S**poofing | Guessing API keys | 2²⁵⁶ possibilities makes guessing infeasible; failed attempts are audited with the IP | `test_failed_logins_are_audited_without_the_key` |
| **T**ampering | Altering amount or account in transit | HTTPS only in production (redirect + HSTS) | `check --deploy` in CI |
| **T**ampering | `amount: "30.00"`, `true`, negatives | Strict integer pesewas field | `api/serializers.py`; validation tests |
| **R**epudiation | "I never sent that transfer" | Every transfer records `created_by`; idempotency records keep the request fingerprint | `api/idempotency.py` |
| **I**nfo disclosure | Reading other clients' transfers | Lookups scoped to `created_by`; 404, not 403 | `test_client_cannot_see_another_clients_transfer` |
| **D**oS | A client in a retry loop, or a stolen key draining a wallet | Per-client rate limits (60 transfers/min, 600 requests/min), 429 with `Retry-After` | `test_too_many_transfers_get_429_with_retry_after` |
| **T**ampering / fraud | A stolen phone, PIN or client key used to empty a wallet quickly | **Velocity rules** per wallet (GHS 20,000 per 24 h, 30 transfers per hour), checked under the wallet's row lock; blocks are audited | `test_velocity.py` (Bit 14) |
| **E**levation | Moving money from someone else's wallet | **Web app:** the source is always the signed-in customer's own wallet (Bit 15). **API:** ⚠ any client may name any source account. See R1 | `test_nobody_else_can_see_a_transfer`; R1 |

### Ledger and database

| Threat | Mitigation | Evidence |
|---|---|---|
| **T**ampering by application bugs | Balanced entries, non-negative wallets and allowed transitions are enforced **in PostgreSQL** (constraints, triggers) | Bits 2, 4, 6 and 9 tests |
| **T**ampering with history | Ledger, transfer events, payouts, reports and audit are append-only (triggers) | append-only tests |
| **T**ampering by a DBA who disables triggers | **Audit log hash chain** detects changes and removals | `test_tampering_by_someone_who_bypasses_the_trigger_is_detected` |
| **I**nfo disclosure from a stolen backup | API keys hashed; **webhook secrets encrypted** (Fernet), keys kept outside the database | `test_the_database_holds_only_ciphertext`, `test_without_the_key_a_stolen_backup_is_useless` |
| **T**ampering with encrypted values | Authenticated encryption: altered values fail to decrypt | `test_altered_ciphertext_is_refused_not_misread` |

### Providers (us → them, and their reports)

| Threat | Mitigation | Evidence |
|---|---|---|
| Paying twice on retries | Provider idempotency by reference; decided payouts are immutable | Bits 7 and 9 tests |
| Refunding a payment that was made | UNKNOWN never reversed; needs_review after 24 h | Bit 9 experiment (20% loss without it) |
| A provider's mistakes, fees or fraud | Daily reconciliation, line by line | Bit 10 tests |
| A forged or corrupted settlement report | Strict parser; whole-file rejection; SHA-256 stored | Bit 10 tests. ⚠ Report authenticity: see R4 |

### Customer web app (Bit 15)

| Threat | Mitigation | Evidence |
|---|---|---|
| **S**poofing: password guessing | Limits per phone (5) and per IP (20) in 15 min; password validators (≥ 10 characters, not common, not all digits); slow password hashing | `test_repeated_failures_lock_the_phone_even_with_the_right_password`, `test_one_address_trying_many_phones_is_stopped`, `test_weak_passwords_are_refused` |
| **I**nfo disclosure: "does this number have a wallet?" from the sign-in form | The same message for unknown phones and wrong passwords | `test_the_form_does_not_reveal_who_has_a_wallet` |
| **I**nfo disclosure: reading other people's transfers by ID (IDOR) | Lookups filtered by the customer's wallet; `404`, not `403` | `test_nobody_else_can_see_a_transfer` (fails if the filter is removed) |
| **T**ampering: cross-site request forgery | CSRF token on every form; sign-out is POST only | `test_forms_need_the_csrf_token`, `test_sign_out_needs_a_post` |
| **T**ampering: editing the confirm page's hidden fields | The confirm step re-validates everything; the source wallet never comes from the form | `test_the_confirm_step_checks_everything_again` |
| Double payment from a double click or refresh | Form token, unique per customer, committed with the transfer | `test_a_double_submitted_form_sends_once` (fails without it) |
| Session theft / a shared phone left signed in | 15-minute idle timeout; secure, HTTP-only cookies in production; clickjacking blocked (`X-Frame-Options: DENY`) | `test_sessions_expire_after_15_idle_minutes` |
| **D**oS: locking a victim out by failing their sign-ins | ⚠ Accepted: 15-minute lockout. See R10 | — |

### Operations dashboard (Bit 16)

| Threat | Mitigation | Evidence |
|---|---|---|
| **E**levation: customers or strangers reaching `/ops/` | `staff_member_required` on every page; customers are never staff | `test_signed_out_visitors_are_sent_to_the_staff_sign_in`, `test_customers_are_not_staff` |
| **E**levation: a viewer taking actions by POSTing to the URL | The `operations.act` permission is checked in the view, not only by hiding the button | `test_a_viewer_sees_but_cannot_act`, `test_a_viewer_cannot_retry_webhooks` (both fail without the check) |
| **T**ampering: an action that moves money on a person's guess | Only two actions, both safe to repeat: re-ask the provider (its answer decides), and retry a webhook once (attempts kept) | `test_an_operator_asks_the_provider_and_its_answer_decides`, `test_an_operator_retries_a_failed_webhook_once` |
| **T**ampering: cross-site request forgery against staff | Actions are POST + CSRF; GET gets `405` | `test_actions_need_the_csrf_token`, `test_actions_need_a_post` |
| **R**epudiation / insider snooping on customers | Actions audited with before/after; searches and transfer views audited too | `test_searches_and_views_are_audited_but_opening_the_page_is_not` |
| **S**poofing: guessing a staff password | ⚠ Django admin sign-in only, without lockout or MFA. See R7 | — |

### Webhooks (us → client URLs)

| Threat | Mitigation | Evidence |
|---|---|---|
| **S**poofing: fake webhooks to a client | HMAC-SHA256 over timestamp + raw body | `test_webhooks.py` signing tests |
| Replay of a captured webhook | Signed timestamp, 5-minute tolerance | `test_a_replayed_webhook_cannot_be_made_fresh_by_editing_its_timestamp` |
| **SSRF**: using our server to reach internal systems | https only; public addresses only, checked at registration and at every delivery; no redirects | `test_dangerous_urls_are_refused`, `test_delivery_rechecks_the_address`; the redirect experiment |
| **I**nfo disclosure of secrets in logs or audit | The secret is shown once; never logged or audited | `test_webhook_endpoint_changes_are_audited_without_the_secret` |

### Operations

| Threat | Mitigation | Evidence |
|---|---|---|
| Running production with development keys | `SECRET_KEY` and `FIELD_ENCRYPTION_KEYS` are required when `DEBUG` is off; empty values fail at start-up | `config/settings.py` |
| Insecure deployment settings | `check --deploy --fail-level WARNING` in CI | `.github/workflows/ci.yml` |
| Vulnerable dependencies | Exact pins; `pip-audit` in CI | CI |
| Common insecure code patterns | Ruff Bandit (`S`) rules on all code | `pyproject.toml` |
| Key compromise | Key rotation without downtime (`rotate_encryption_keys`) | `test_key_rotation` |
| A compromised process taking over its container | Containers run as an unprivileged user (uid 10001); build tools aren't in the image | `Dockerfile`; CI checks `id -u` is not 0 |
| Metrics revealing volumes and internal names | `/metrics` requires a bearer token (constant-time comparison) | `test_metrics_require_the_token` |
| Log injection through a caller's request ID | Only short, plain IDs are accepted; others are replaced | `test_unsafe_request_ids_are_replaced` |
| Silent abuse | Audit events for auth failures, rate-limit breaches, endpoint changes, key rotation and payouts sent to review | `security/audit.py` |

## 3. Residual risks, ranked

| # | Risk | Why it matters | Plan |
|---|---|---|---|
| **R1** | **No account ownership check in the API.** Any API client can debit any wallet it names. *(Closed for the web app in Bit 15: customers can only debit their own wallet.)* | The API is *server-to-server for one trusted operator*. Opening it to third parties would let one client move another's customers' money. | Before any multi-tenant API use: bind wallets to clients, plus customer authorisation (PIN/OTP) for debits. |
| R2 | Keys come from environment variables. | Visible to anyone with shell access on the server; easy to leak in logs or crash dumps. | A secrets manager or KMS at real deployment. *(Bit 13 deployed only locally: still open.)* |
| R3 | No limit on failed logins per IP. | Not a guessing risk (256-bit keys), but noisy traffic costs resources. | Rate limit by IP at the API gateway or proxy. *(Still open: needs a real gateway.)* |
| R4 | Settlement reports aren't authenticated. | A forged report could hide breaks. | Fetch over mutual TLS / SFTP with pinned host keys, or require signed reports. |
| R5 | The tail of the audit log can be truncated without detection. | The chain proves the middle is intact, not that nothing came after the last event. | Periodically publish the head hash outside the database (anchoring). |
| R6 | DNS check/use gap in webhook delivery. | A fast-rebinding DNS name could slip through. | Send webhooks through an egress proxy that enforces the address rules. |
| R7 | The admin site and the operations dashboard (`/ops/`, Bit 16) are protected only by Django passwords, without lockout or MFA. | A guessed or phished staff password reveals every customer's transactions; an operator's also allows the two (safe, audited) actions. | SSO with MFA for staff, and `/admin/` and `/ops/` behind a VPN or IP allow-list in deployment. |
| R9 | `/health/` and `/metrics` accept plain HTTP (Bit 13), and the metrics token travels unencrypted on the internal network. | Anyone who can listen on that network can read the token, then volumes and error rates. | Keep these ports off the internet (only the TLS proxy is public); use mTLS or a network policy between Prometheus and the API. |
| R10 | Anyone can lock a customer out for 15 minutes by failing sign-ins on their phone number (Bit 15). | A nuisance, not theft, but it denies access to money. | Device recognition or a one-time code to unlock, instead of a plain lockout. |
| R8 | No encryption of personal data columns (names, phone numbers). | A backup leak exposes customers. | Encrypt or tokenise personal-data columns where queries allow. |

## 4. Did we do a good job?

Each mitigation above has a test or a CI check. Five were shown to matter by **breaking them on purpose**:
- overdrafts without locks (Bit 4);
- double processing without idempotency (Bit 5);
- refunds on guesses (Bit 9);
- redirects reaching 10.0.0.7 (Bit 11);
- chain forks and miscounted rate limits without atomicity (Bit 12).

Review this document whenever a trust boundary changes, for example when a new provider, a new client type or a new deployment environment is added.
