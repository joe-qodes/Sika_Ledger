# Bit 16: The operations dashboard

**Goal:** give staff one place to see whether the system is healthy, what needs a person, and what happened to any transfer, with a few safe, audited actions.

Code: the `operations` app (`models.py` for the permission, `services.py`, `views.py`, `urls.py`, templates, `ops.css`), plus `observability/snapshot.py`, which `/metrics` now uses too. Tests: `tests/test_operations.py`. Decision: ADR-0019.

---

## 1. Dashboards answer questions, not tables

The Django admin shows one table at a time. A support person's question ("Ama says her GHS 30 never arrived") touches eight tables: transfer, state history, journal entries, postings, payout, outbox events, webhook deliveries and notifications. The **transfer story** page joins them, so the answer is on one screen.

Design starts from the questions:
- **Overview:** is it healthy?
- **Needs attention:** what is waiting for me?
- **Search:** where is this customer's money?
- **Audit log:** who did what?

## 2. One source of truth for numbers

The `/metrics` queries moved into `snapshot()`, and both Prometheus and the overview call it. If they had separate queries, one day someone would fix one and not the other. Then the dashboard would say "0 stuck" while an alert fires, and nobody would trust either.

The rule: **compute a number in one place, and show it in many.**

## 3. Two roles: looking vs. acting

- **Viewers** (`is_staff`) see everything.
- **Operators** also have the `operations.act` permission.

The permission belongs to an unmanaged model (`managed = False`, so it has no table) only so the admin can grant it.

There are **two** guards, and both matter:
- The template hides the buttons from viewers. That's convenience.
- The view returns `403` when a viewer POSTs anyway. That's security: anyone can send a POST to a URL without a button.

Experiment 1 removed the second guard, and two tests failed.

## 4. Only safe actions

Each action had to pass one test: *could pressing it twice, or by mistake, lose money?*
- **"Ask the provider now"** runs the recovery job's own check. The provider's answer decides, so pressing it twice just asks twice.
- **"Retry once"** puts a failed webhook back in the queue but **keeps its attempt count**. One more failure means it gives up again, instead of hammering a broken client 8 more times. Experiment 2 reset the count, and the test caught it.
- **No "mark as paid" or "refund" button.** A person guessing is what Bit 9 showed loses money.

## 5. Auditing staff, including what they look at

Every action records who did it, the target, and the state before and after. Searches and transfer views are recorded as well. Staff reading a customer's transactions is a privacy event: if a staff member snoops on a neighbour's wallet, the audit log shows it. Opening the empty search page records nothing, so the log stays meaningful.

## 6. Small things that weren't small

- **`divmod` and negative money.** `divmod(-1250, 100)` is `(-13, 50)`, because Python rounds towards minus infinity. The old money filter would show a debit of GHS 12.50 as **"GHS -13.50"**. The customer app never showed negatives; the ledger postings on the transfer page do. The filter now formats the absolute value and adds the sign.
- **An included template doesn't inherit `{% load %}`.** The payout table partial needs its own `{% load sika %}`. A test of the "needs attention" page caught this.
- **Git Bash path conversion.** In a manual check, `curl --data-urlencode next=/ops/` sent `next=C:/Program Files/Git/ops/`. Django's open-redirect guard refused that address and fell back to `/app/`. The app was right. The shell rewrote the argument (`MSYS_NO_PATHCONV=1` turns that off).

## 7. Also in this bit

- **The overview refreshes itself every 15 s** with a meta tag: no JavaScript.
- **Smoke test on the container stack:** a staff account signed in through `/admin/`, and the overview showed the invariants holding and "view only". Search found 50 load-test transfers by account. The demo account was deleted afterwards.

---

## Check your understanding

1. Why do Prometheus and the overview page share `snapshot()`? What goes wrong over time if each has its own queries?
2. A viewer can't see the "Ask the provider now" button. Why is that not enough, and what actually stops them?
3. What is least privilege? Why separate "can look" from "can act" for support staff?
4. Why is "ask the provider again" safe to press twice, when "mark as paid" would not be?
5. Why does retrying a failed webhook keep its attempt count? What would happen with a broken client if it reset to 0?
6. Why are searches and transfer views audited, not only actions? Why not audit opening the empty search page?
7. Why does `divmod(-1250, 100)` give `(-13, 50)`? How did that become a display bug, and how is it fixed?
8. The transfer story joins eight tables. Name them, and say which one question each answers in a "my money is missing" call.
