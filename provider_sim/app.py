"""A simulated external payment provider: a wallet operator or bank (Bit 7).

This plays ANOTHER company's system. Sika Ledger can reach it only over HTTP,
just as a real switch reaches a real provider. It deliberately uses a
different framework (FastAPI) and keeps its own state.

What it does
------------
- Holds its own customer accounts (e.g. phone numbers) and their balances.
- POST /credits         credit a customer. IDEMPOTENT by `reference`: the same
                        reference is never credited twice; a repeat gets the
                        original result back.
- GET  /credits/{ref}   "did you receive this credit?" (the status check).

Chaos (failure injection)
-------------------------
PUT /_chaos sets how often each kind of failure happens. Each one matches a
real-world failure, and they differ in the one thing that matters to us:
DID THE CREDIT HAPPEN?

| mode        | what the provider does                    | credited? | what the caller sees |
|-------------|-------------------------------------------|-----------|----------------------|
| fail_before | returns 503 at once                       | no        | 5xx                  |
| fail_after  | credits the customer, then returns 500    | YES       | 5xx                  |
| slow        | waits `slow_ms`, then credits and answers | YES       | a timeout, usually   |

From the caller's side, fail_before and fail_after look identical, which is
exactly the problem Bit 9 has to solve.

Randomness comes from a seeded generator, so a chaos run can be repeated exactly.
"""

import csv
import io
import random
import threading
import time
import uuid
from datetime import UTC, date, datetime

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field


class CreditRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    account_number: str
    amount: int = Field(gt=0, strict=True)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class ChaosConfig(BaseModel):
    fail_before_rate: float = Field(0.0, ge=0, le=1)
    fail_after_rate: float = Field(0.0, ge=0, le=1)
    slow_rate: float = Field(0.0, ge=0, le=1)
    slow_ms: int = Field(3_000, ge=0)
    latency_ms: int = Field(0, ge=0)  # added to every request, to look like a real network
    seed: int | None = None


class CreditChange(BaseModel):
    amount: int | None = None
    processed_on: date | None = None
    forget: bool = False


class AccountSetup(BaseModel):
    number: str
    name: str
    blocked: bool = False


class ProviderState:
    """The provider's own records. A lock keeps concurrent requests consistent."""

    def __init__(self, name: str, currency: str):
        self.name = name
        self.currency = currency
        self.lock = threading.Lock()
        self.accounts: dict[str, dict] = {}
        self.credits: dict[str, dict] = {}  # reference -> stored result
        self.chaos = ChaosConfig()
        self.random = random.Random()  # noqa: S311  (chaos dice, not security)

    def roll(self, rate: float) -> bool:
        with self.lock:
            return self.random.random() < rate


def create_app(name: str = "volta-wallet", currency: str = "GHS") -> FastAPI:
    app = FastAPI(title=f"Simulated provider: {name}")
    state = ProviderState(name, currency)
    app.state.provider = state  # tests can inspect the provider's "truth"

    @app.post("/credits")
    def credit(request: CreditRequest):
        chaos = state.chaos
        if chaos.latency_ms:
            time.sleep(chaos.latency_ms / 1000)
        if state.roll(chaos.fail_before_rate):
            return JSONResponse({"error": "temporarily unavailable"}, status_code=503)
        if state.roll(chaos.slow_rate):
            time.sleep(chaos.slow_ms / 1000)  # the caller has probably given up by now

        status_code, body = _apply_credit(state, request)

        if status_code == 201 and state.roll(chaos.fail_after_rate):
            # The credit IS done, but the caller never learns it.
            return JSONResponse({"error": "internal error"}, status_code=500)
        return JSONResponse(body, status_code=status_code)

    @app.get("/credits/{reference}")
    def credit_status(reference: str):
        with state.lock:
            stored = state.credits.get(reference)
        if stored is None:
            raise HTTPException(404, detail={"status": "not_found"})
        return stored["body"]

    # --- Test-only controls (a real provider has nothing like these) ---------

    @app.put("/_chaos")
    def set_chaos(config: ChaosConfig):
        with state.lock:
            state.chaos = config
            state.random = random.Random(config.seed)  # noqa: S311  (seeded on purpose)
        return config

    @app.post("/_accounts", status_code=201)
    def add_account(account: AccountSetup):
        with state.lock:
            state.accounts[account.number] = {
                "name": account.name,
                "blocked": account.blocked,
                "balance": 0,
            }
        return {"number": account.number}

    @app.get("/_accounts/{number}")
    def get_account(number: str):
        with state.lock:
            if number not in state.accounts:
                raise HTTPException(404)
            return state.accounts[number]

    # --- The daily settlement report (Bit 10) ----------------------------------

    @app.get("/reports/settlement")
    def settlement_report(date: date):
        """Every credit the provider made on `date` (UTC), as CSV, as real providers send."""
        with state.lock:
            rows = sorted(
                (
                    (ref, c)
                    for ref, c in state.credits.items()
                    if c["status_code"] == 201 and c["processed_at"].date() == date
                ),
                key=lambda item: item[1]["processed_at"],
            )
            out = io.StringIO()
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(REPORT_COLUMNS)
            for ref, c in rows:
                writer.writerow(
                    [
                        ref,
                        c["body"]["provider_reference"],
                        c["account_number"],
                        c["amount"],
                        c["currency"],
                        "credited",
                        c["processed_at"].isoformat(),
                    ]
                )
        return Response(out.getvalue(), media_type="text/csv")

    # --- Test-only: make the provider's records disagree with ours -----------
    # Each matches something that really happens between companies.

    @app.patch("/_credits/{reference}")
    def tamper_with_credit(reference: str, change: CreditChange):
        with state.lock:
            credit = state.credits.get(reference)
            if credit is None:
                raise HTTPException(404)
            if change.forget:  # the provider lost the record, or reversed it on its side
                del state.credits[reference]
                return {"forgotten": reference}
            if change.amount is not None:  # e.g. the provider deducted a fee
                credit["amount"] = change.amount
            if change.processed_on is not None:  # processed on another business day
                credit["processed_at"] = datetime.combine(
                    change.processed_on, datetime.min.time(), tzinfo=UTC
                )
            return {"reference": reference}

    @app.post("/_credits/phantom", status_code=201)
    def phantom_credit(request: CreditRequest):
        """A credit the provider made with our name on it that we never asked for."""
        with state.lock:
            state.credits[request.reference] = {
                "status_code": 201,
                "body": {"provider_reference": f"{state.name}-{uuid.uuid4().hex[:12]}"},
                "account_number": request.account_number,
                "amount": request.amount,
                "currency": request.currency,
                "processed_at": datetime.now(UTC),
            }
        return {"reference": request.reference}

    return app


REPORT_COLUMNS = [
    "reference",
    "provider_reference",
    "account_number",
    "amount",
    "currency",
    "status",
    "processed_at",
]


def _apply_credit(state: ProviderState, request: CreditRequest) -> tuple[int, dict]:
    """Credit once per reference. A repeated reference gets its first result back."""
    with state.lock:
        stored = state.credits.get(request.reference)
        if stored is not None:
            return stored["status_code"], stored["body"]

        account = state.accounts.get(request.account_number)
        if request.currency != state.currency:
            result = (422, {"status": "rejected", "reason": "currency_not_supported"})
        elif account is None:
            result = (422, {"status": "rejected", "reason": "account_not_found"})
        elif account["blocked"]:
            result = (422, {"status": "rejected", "reason": "account_blocked"})
        else:
            account["balance"] += request.amount
            result = (
                201,
                {
                    "status": "accepted",
                    "reference": request.reference,
                    "provider_reference": f"{state.name}-{uuid.uuid4().hex[:12]}",
                    "amount": request.amount,
                },
            )

        status_code, body = result
        body = {**body, "reference": request.reference}
        state.credits[request.reference] = {
            "status_code": status_code,
            "body": body,
            # What the provider itself remembers; its settlement report is built from this.
            "account_number": request.account_number,
            "amount": request.amount,
            "currency": request.currency,
            "processed_at": datetime.now(UTC),
        }
        return status_code, body
