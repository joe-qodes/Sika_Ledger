# Bit 15: A customer web app

**Goal:** let customers use Sika Ledger themselves (sign in, see their wallet, send money, cash out), without weakening anything the API already guarantees.

Code: the `customers` app (`models.py`, `services.py`, `forms.py`, `views.py`, templates, `sika.css`, commands `register_customer` and `cash_in`), plus `peek` in `security/ratelimit.py` and password validators in settings. Tests: `tests/test_customers.py`. Decision: ADR-0018.

---

## 1. Server-rendered pages

The browser asks for a URL, Django runs a **view**, and the view fills an HTML **template** and sends it back. There's no JavaScript framework: every click is a normal request. It's the oldest way to build web apps, and still one of the safest, because the server decides everything and the browser only displays it.

You chose this over React. The trade-off: less frontend-framework experience on show, but one codebase, one deploy, Django's security defaults, and every page testable with `pytest`.

A transfer that's still in progress refreshes itself every 3 seconds (`<meta http-equiv="refresh">`). That's crude compared to live updates, but it needs no JavaScript and works on any phone.

## 2. Ownership: the rule that matters most

Until now, nothing tied a wallet to a person (threat model R1). Now:
- **`Customer`** links one Django user (the username is the phone number) to exactly one wallet.
- **The source wallet always comes from `request.user.customer`, never from the form.** If it came from the form, editing one hidden field would move someone else's money.
- **A transfer page is shown only to its sender or recipient.** Anyone else gets `404`, exactly what a non-existent transfer gives, so guessing IDs reveals nothing.

**The experiment** removed the ownership filter from the transfer lookup. Another customer then got the page (`200`) instead of `404`. This bug has a name, **IDOR** (insecure direct object reference), and it's one of the most common real-world web vulnerabilities. The test catches it.

## 3. Sessions, cookies and CSRF

After signing in, Django gives the browser a **session cookie**: a random ID that the server maps to "this is Ama". Three protections go with it:
- **HTTP-only and secure** (in production): page scripts can't read the cookie, and it's never sent over plain HTTP.
- **A 15-minute idle timeout:** a phone left signed in, or shared, doesn't stay a wallet for long.
- **CSRF protection.** A malicious site could make Ama's browser *post* a form to Sika, and the browser would attach her cookie. Every Sika form therefore includes a secret token that the other site can't know. The test sends a form without the token, and gets `403`. That's also why **sign-out is a POST**: a plain link, even one in an image tag, can't sign anyone out.

## 4. Signing in safely

- **Limits per phone (5) and per IP (20) in 15 minutes,** counted with the Bit 12 rate-limit table. The phone limit stops someone guessing one person's password. The IP limit stops one attacker trying "Password123" on many phones.
- **The limit is checked *before* the password.** Otherwise a locked account would still reveal when the attacker finally guessed right. That's why the counter needed `peek`: read without counting.
- **The same message for an unknown phone and a wrong password,** so the sign-in form doesn't reveal who has a wallet. A test compares the two error messages.
- **Password validators.** The first test run found that Django accepted "1234": the validators had never been configured, because nothing used passwords before. Now passwords need at least 10 characters, can't be common, and can't be all digits.
- **Failures and lockouts are audited, never with the password.**

**The trade-off (threat model R10):** anyone can lock a customer out for 15 minutes by failing on their number. Real systems add device checks or one-time codes.

## 5. Sending money: two steps, and nothing trusted twice

1. **The form:** phone, amount, note. On submit, nothing moves; the next page asks *"Send GHS 30.00 to **Kofi B.**?"* A wrong digit in a phone number is the commonest way people lose money on mobile money. The name is shown, but shortened.
2. **Confirm:** the confirm page carries the values in **hidden fields**. Hidden isn't secret, and isn't safe: the browser sends them back, and anyone can edit them. So confirm **checks everything again**. Six tests send edited values (to yourself, an unknown number, −5, 1.005, 1e40, "12"), and nothing moves.

**Amounts** are parsed with `Decimal`, never `float`. At most 2 decimal places are allowed, so "1.005" is refused rather than rounded.

## 6. Idempotency for forms

A customer double-clicks, or refreshes after a slow answer. The browser sends the same form twice, and they must not pay twice. It's the API's idempotency key, in another form:
- each form gets a random **token** when it's shown;
- `CustomerRequest(customer, token)` is **unique**, and is saved **in the same transaction as the transfer**;
- a second submission breaks the unique rule, which rolls back its own transfer. The code then finds the first one and shows it.

Only a duplicate token is handled this way. Any other database refusal is re-raised, because hiding unexpected errors hides bugs. **The experiment** stopped recording the token: the double-submit test failed, because the money was sent twice.

## 7. The same money path as the API

The web app calls the **same services** as the API: `create_transfer` / `create_payout_transfer`, then `advance_transfer`. It doesn't need its own copy of any rule. Velocity limits, the state machine, the payout worker, recovery and reconciliation all apply automatically. A second implementation of "send money" would be a second place for bugs.

## 8. Also in this bit

- **Registration is an operator command** (`register_customer`), like opening a wallet at an agent. It asks for the password interactively, so it never lands in shell history. `cash_in` is an agent deposit.
- **Tests use a fast password hasher.** Real hashing is slow *on purpose*, to make stolen hashes costly to crack. The customer tests went from 50 s to 10 s, while production keeps the slow hasher.
- **A smoke test on the real container stack** confirmed sign-in, the balance page, and the stylesheet served by the app in production mode.
- **The suite got slower for a reason outside the code.** An unchanged test file went from 4.0 s to 12.1 s. Measuring the database's disk showed about 7 ms per synced write. Measure before blaming your change.

---

## Check your understanding

1. Why must the source wallet come from the signed-in user, never from the form? What would an attacker change?
2. What is an IDOR? Why does Sika answer `404` instead of `403` for someone else's transfer?
3. Explain CSRF with an example. How does the token stop it, and why must sign-out be a POST?
4. Why is the failed-sign-in limit checked *before* the password, and why does that need `peek`?
5. Why do sign-in errors read the same for unknown phones and wrong passwords? What does the confirm page reveal, and why is that accepted?
6. The confirm page's values come back in hidden fields. Why can't they be trusted, and what does the confirm step do about it?
7. Walk through a double-click on "Confirm and send". Which line stops the second payment, and why must other `IntegrityError`s still be raised?
8. Why should the web app call the same services as the API, rather than its own copy? Name three rules it inherits that way.
