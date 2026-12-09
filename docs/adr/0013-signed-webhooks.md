# ADR-0013: Webhooks are HMAC-signed with a timestamp, delivered at least once with backoff, and only to public https addresses

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Payouts complete asynchronously (ADR-0011). Clients need to learn of final transfer states without polling. Webhook URLs are public and chosen by clients. Unsigned webhooks could be forged. Our server calling arbitrary URLs creates an SSRF risk.

## Decision

1. **Endpoints.** Clients register endpoints via `POST /v1/webhook-endpoints`. We generate a `whsec_` secret and show it once. Endpoints are deactivated, not deleted.
2. **Events.** `transfer.completed`, `transfer.failed` and `transfer.reversed` produce one `WebhookDelivery` per active endpoint of the transfer's creator. They're created by the `webhooks` consumer through the inbox; unique per (endpoint, event id).
3. **Payload.** `{id, type, created, data}`, where `data` is the API's transfer representation (`api/representations.py`).
4. **Signature.** `Sika-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>." + raw body)>`. Receivers verify with constant-time comparison and a 300 s tolerance. Several `v1` values are allowed, for secret rotation. Headers `Sika-Event-Id` and `Sika-Event-Type` are included.
5. **Delivery.** `send_webhooks` locks one due delivery (`SKIP LOCKED`), posts with a 5 s timeout and no redirects, and marks it delivered on 2xx. Otherwise it retries after 1 m, 5 m, 30 m, 2 h, 6 h, 12 h and 24 h, then marks it failed. Delivery is at least once; order isn't guaranteed.
6. **SSRF guard.**
   - https only;
   - every resolved address must be public;
   - checked at registration and before every delivery;
   - no credentials in URLs.

   Development relaxes http and private-address rules via settings that default to `DEBUG`.

## Consequences

- **Good:** forged, altered and replayed webhooks are rejected by correct receivers (tests, plus a live forgery).
- **Good:** client downtime of up to about 2 days loses no events.
- **Cost:** clients must deduplicate by event id and tolerate reordering. Documented.
- **Cost:** secrets are stored in plaintext until Bit 12. A small DNS time-of-check/time-of-use gap remains (mitigation: an egress proxy).
- **Not done:** endpoint auto-disable, manual redelivery, per-endpoint event filters.

## Alternatives considered

- **Polling only:** simple, but wasteful and slow.
- **Signing the body only:** allows replay with an edited timestamp (shown by an experiment).
- **Asymmetric signatures (e.g. Ed25519):** clients would need only our public key, and no shared secret to protect. Stronger, but less familiar to most integrators. HMAC is the industry norm (Stripe, GitHub, Paystack).
- **Mutual TLS to client endpoints:** strong, but a heavy setup burden for clients.
