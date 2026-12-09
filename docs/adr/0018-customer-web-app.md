# ADR-0018: A server-rendered customer web app, with wallet ownership, phone + password sign-in and form-token idempotency

- **Status:** Accepted (moves "a customer-facing frontend" from out of scope into scope)
- **Date:** 2026-12-09

## Context

Until now, the product was an API for client apps. Nothing tied a wallet to a person: any API client could debit any wallet it named (threat model R1). The project owner asked for a simple frontend for customers, and chose:
- Django templates over a separate React app;
- phone + password sign-in over phone + PIN.

## Decision

1. **Server-rendered pages** in a new `customers` app (`/app/`): sign in, wallet home (balance, recent activity, messages), send money, cash out, transfer status. There's no JavaScript: a page for a transfer still in progress refreshes itself every 3 s.
2. **Ownership.**
   - `Customer` links one Django user (the username is the phone number) to exactly one wallet.
   - Every action takes the source wallet **from the signed-in customer**, never from the form.
   - A transfer page is shown only to its sender or recipient. Anyone else gets `404`, the same as a transfer that doesn't exist.
   - Staff users have no wallet and can't use the app.
3. **The same money path as the API:** `create_transfer` / `create_payout_transfer`, then `advance_transfer`. The web app inherits the state machine, velocity rules, payout worker and recovery.
4. **Form-token idempotency.** Each form carries a random token. `CustomerRequest(customer, token)` is unique, and is committed in the same transaction as the transfer. A resubmission finds the first transfer.
5. **Two-step sending.**
   - The confirm page shows the recipient as "Kofi B." (first name, last initial).
   - Confirm **re-validates everything**, because its hidden fields come back from the browser.
6. **Sign-in protection.**
   - Failures are limited per phone (5) and per IP (20) per 15 minutes, using the Bit 12 counter (with a new read-only `peek`).
   - Messages are identical for unknown phones and wrong passwords. Failures and lockouts are audited, never with the password.
   - Django's password validators are on (minimum 10 characters, not common, not all digits).
   - Sessions end after 15 minutes idle. Sign-out is a POST. CSRF is required on every form.
7. **Registration and cash-in are operator commands** (`register_customer`, `cash_in`), as at a mobile-money agent. There is no self-service sign-up.

## Consequences

- **R1 is closed for the web channel.** The API keeps its "one trusted operator" model, now stated explicitly in the threat model.
- **Tested, including on purpose-broken code.** Without the ownership filter, another customer got `200` instead of `404`. Without the form token, a double submit sent twice.
- **A known trade-off:** an attacker can lock a victim out for 15 minutes by failing sign-ins on their phone number. Real systems add device checks or one-time codes.
- **Showing "Kofi B." on the confirm page reveals that a number has a wallet** to a signed-in customer. This is accepted deliberately: it prevents misdirected payments. Velocity rules and audit limit abuse.
- **No password reset flow:** an agent re-registers the customer.

## Alternatives considered

- **React SPA + JSON API:** more frontend experience on show, but a second toolchain, CORS and token storage to secure, and about twice the work. Declined by the owner.
- **Phone + 4-digit PIN:** familiar from mobile money, but 10,000 possibilities needs much stricter lockouts.
- **Reusing the API's `IdempotencyRecord`:** it's tied to API clients. A small model keyed by customer is clearer.
