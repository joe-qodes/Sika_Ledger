# ADR-0019: A staff operations dashboard with two roles, two safe actions and one source of numbers

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

Staff had three places to look: the Django admin (raw tables, one at a time), Grafana (numbers over time) and the logs. None answered the questions a support or operations person actually asks:
- *Is the system healthy right now?*
- *What needs a person?*
- *A customer says their money is missing: what happened to it?*

Some situations already wait for a person by design: payouts in `needs_review` (Bit 9), reconciliation breaks (Bit 10) and webhook deliveries that gave up (Bit 11). Nothing showed them in one place.

## Decision

1. **A server-rendered `operations` app at `/ops/`**, styled separately from the customer app. Staff sign in through the existing Django admin sign-in.
2. **Two roles (least privilege).**
   - **Viewers** (`is_staff`) can see everything.
   - **Operators** (`is_staff` plus the `operations.act` permission) can also take actions.
   - The permission belongs to an unmanaged model with no table, so it can be granted in the admin like any other.
   - Action buttons are hidden from viewers, *and* the action URLs return `403` to them. Hiding a button is not access control.
3. **One source of numbers.** The queries behind `/metrics` moved into `observability/snapshot.py`. Prometheus and the overview page both call `snapshot()`, so they can never disagree.
4. **Pages:**
   - **Overview:** invariants INV-2 and INV-7, money in flight, transfers, payouts, relay lag, webhooks and reconciliation.
   - **Needs attention:** payouts in review, payouts unknown for over an hour, transfers unfinished after 5 minutes (INV-6), critical breaks in each provider's latest run, and failed webhooks.
   - **Search:** by transfer ID, request ID (Bit 13), customer phone or account code.
   - **Transfer story:** state history, journal postings, payout, outbox events, request IDs, webhook deliveries and messages, all on one page.
   - **Audit log:** the latest events, with a button to verify the hash chain.
5. **Only two actions, both safe to repeat:**
   - **"Ask the provider now"** for UNKNOWN / needs-review payouts. It calls the same `providers.payouts.check` as the recovery job, so the provider's answer decides the outcome.
   - **"Retry once"** for a failed webhook delivery. It sets the delivery back to pending *without* resetting its attempt count, so one more failure gives up again.
   - There is deliberately **no "mark paid" or "refund" button**: deciding a payout without the provider's answer is the mistake Bit 9 measured.
6. **Every action is a POST with a CSRF token, and is audited** with who, what, and the before/after state.
7. **Looking is audited too.** Searches (`ops.searched`) and transfer views (`ops.transfer_viewed`) are recorded, because staff reading a customer's money is itself sensitive. Opening the empty search page is not recorded.

## Consequences

- **Support can trace a complaint end to end** from a phone number or a request ID, without database access.
- **The things that wait for a person are visible**, with counts on the overview.
- **Tested on purpose-broken code.**
  - Without the permission check, a viewer could act: two tests failed.
  - With a retry that resets attempts to 0, the "one retry, not eight" test failed.
- **Staff sign-in is the Django admin's,** without the per-phone lockout the customer app has. Real deployments put staff behind SSO with MFA or a VPN. This is recorded in the threat model (R7, widened to cover `/ops/`).
- **The overview runs about ten queries per load and refreshes every 15 s.** That's fine for a handful of staff, but not something to show on a public screen.

## Alternatives considered

- **Customise the Django admin:** cheap, but the admin is organised around tables, not questions. A transfer's story spans eight tables.
- **Grafana only:** excellent for trends, but it can't search for a customer or take an audited action.
- **More actions** (manual reversal, editing balances): every one would be a way to move money around the rules the ledger enforces. These stay as code changes or ledger corrections with review.
