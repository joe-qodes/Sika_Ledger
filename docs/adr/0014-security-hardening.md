# ADR-0014: Encrypted secrets, per-client rate limits, a hash-chained audit log, and security checks in CI

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Webhook secrets were stored in plaintext (ADR-0013). There was no protection against API abuse, no record of sensitive actions, production transport settings were incomplete (`check --deploy`: 4 warnings), and there was no automated security scanning. There was also no written threat model.

## Decision

1. **Encryption at rest.** Secrets that must be used (webhook secrets) are stored with `EncryptedTextField` (Fernet, prefixed `fernet:`). Keys come from `FIELD_ENCRYPTION_KEYS`, which is required in production; the first key encrypts, all decrypt. `rotate_encryption_keys` re-encrypts. A migration encrypted existing values.
2. **Rate limiting.** DRF throttle `ApiClientRateThrottle`: per-client fixed windows in PostgreSQL via one atomic upsert. 60 transfer creations and 600 other requests per minute (configurable). Answers 429 with `Retry-After`. The first refusal per window is audited. `prune_rate_limits` cleans up.
3. **Audit log.**
   - `AuditEvent`: append-only (trigger) and hash-chained (SHA-256 over canonical JSON plus the previous hash);
   - writers serialised with a PostgreSQL advisory lock;
   - `verify_audit_log` checks the chain;
   - events: auth failures, API client creation, webhook endpoint changes, rate-limit breaches, key rotation, payouts sent to review. Never secrets.
4. **Transport.** With `DEBUG` off:
   - SSL redirect, HSTS for a year with subdomains, secure cookies;
   - the proxy SSL header is trusted only if `DJANGO_BEHIND_TLS_PROXY` is set;
   - HSTS preload is opt-in (W021 silenced only while it's off).
5. **CI.** `check --deploy --fail-level WARNING`, `pip-audit`, and Ruff Bandit rules (`S`) on all non-test code.
6. **Threat model** in `docs/security/threat-model.md` (STRIDE plus ranked residual risks).

## Consequences

- **Good:** a stolen database backup no longer reveals usable secrets.
- **Good:** abuse by one client is contained; a tampered audit log is detectable.
- **Good:** insecure settings and vulnerable dependencies fail CI.
- **Cost:** one extra database write per API request (rate limiting); serialised audit writes.
- **Cost:** keys in environment variables (a secrets manager is planned).
- **Known risks,** documented: no account ownership check (R1), unauthenticated settlement reports (R4), audit tail truncation (R5), and others.

## Alternatives considered

- **Redis for rate limits:** faster, but adds infrastructure. PostgreSQL is enough at our scale, and the code shows the atomic-upsert technique.
- **Token bucket or sliding window:** smoother than a fixed window; a later refinement.
- **Database-level encryption (TDE) only:** protects disks, not backups or SQL access by anyone with credentials.
- **External audit services or WORM storage:** stronger against a DBA, and the anchoring step for R5. The hash chain is the in-database first layer.
