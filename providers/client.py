"""Talking to an external provider over HTTP (Bit 7, ADR-0009).

The most important job of this module is CLASSIFICATION. Every way a call
can end is turned into exactly one of three outcomes:

| Outcome  | Meaning                         | Examples                                  |
|----------|---------------------------------|-------------------------------------------|
| ACCEPTED | the credit definitely happened  | 201 with status "accepted"                |
| REJECTED | it definitely did NOT happen    | 422 "account_not_found", other 4xx        |
| UNKNOWN  | we cannot tell                  | timeout, connection error, 5xx, 408, 429, |
|          |                                 | a 2xx whose body makes no sense           |

The rule behind the table: only call something REJECTED when the provider
told us clearly that it did not do it. Anything else is UNKNOWN. Treating an
UNKNOWN as REJECTED would mean refunding the sender for money the receiver
may already have, which is how a payment system loses money.

Retries: an UNKNOWN is retried with the SAME reference. That's safe only
because the provider is idempotent by reference: it never credits a
reference twice. If every retry is UNKNOWN, the result stays UNKNOWN and the
caller must resolve it later with check_credit() (Bit 9).
"""

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import httpx


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    NOT_FOUND = "not_found"  # status checks only: the provider has no record of it


@dataclass(frozen=True)
class CreditResult:
    outcome: Outcome
    reason: str | None = None  # why it was rejected, or what made it unknown
    provider_reference: str | None = None
    attempts: int = 1


# 4xx codes that mean "not processed, try again later", not a refusal.
RETRYABLE_4XX = {408, 429}


class ProviderClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 2.0,
        max_attempts: int = 3,
        backoff_base: float = 0.2,
        backoff_cap: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ):
        self.http = httpx.Client(base_url=base_url, timeout=timeout)
        self.max_attempts = max_attempts
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.sleep = sleep  # injectable, so tests don't really wait
        self.rng = rng or random.Random()  # noqa: S311  (retry jitter, not security)

    def close(self) -> None:
        self.http.close()

    # --- Sending a credit --------------------------------------------------

    def send_credit(
        self, *, reference: str, account_number: str, amount: int, currency: str
    ) -> CreditResult:
        """Ask the provider to credit a customer. Retries UNKNOWN outcomes."""
        payload = {
            "reference": reference,
            "account_number": account_number,
            "amount": amount,
            "currency": currency,
        }
        result = CreditResult(Outcome.UNKNOWN)
        for attempt in range(1, self.max_attempts + 1):
            result = self._post_credit(payload)
            if result.outcome != Outcome.UNKNOWN:
                break
            if attempt < self.max_attempts:
                self.sleep(self.backoff_delay(attempt))
        return CreditResult(result.outcome, result.reason, result.provider_reference, attempt)

    def backoff_delay(self, attempt: int) -> float:
        """Exponential backoff with full jitter: random between 0 and base * 2^(attempt-1).

        Exponential: each wait is longer, giving a struggling provider room to recover.
        Jitter: randomness spreads retries out, so thousands of clients that
        failed at the same moment don't all retry at the same moment too.
        """
        ceiling = min(self.backoff_cap, self.backoff_base * 2 ** (attempt - 1))
        return self.rng.uniform(0, ceiling)

    def _post_credit(self, payload: dict) -> CreditResult:
        try:
            response = self.http.post("/credits", json=payload)
        except httpx.HTTPError as error:
            return CreditResult(Outcome.UNKNOWN, _transport_failure_reason(error))
        return _classify(response)

    # --- Asking what happened ----------------------------------------------

    def check_credit(self, reference: str) -> CreditResult:
        """Ask the provider whether it has a credit with this reference."""
        try:
            response = self.http.get(f"/credits/{reference}")
        except httpx.HTTPError as error:
            return CreditResult(Outcome.UNKNOWN, _transport_failure_reason(error))
        if response.status_code == 404:
            return CreditResult(Outcome.NOT_FOUND)
        if response.status_code == 200:
            return _classify_body(response)
        return CreditResult(Outcome.UNKNOWN, f"http_{response.status_code}")


def _transport_failure_reason(error: httpx.HTTPError) -> str:
    """Name the failure precisely; WHEN it happened matters.

    - not_connected: the TCP connection was never made (refused, or connecting
      timed out). The request certainly never reached the provider.
    - timeout: the request was sent, but no answer arrived in time. The
      provider may well have done the work.
    - network_error: the connection broke mid-way; anything is possible.

    All three are UNKNOWN for now, and retried. Bit 9 can use the difference.
    """
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return f"not_connected:{type(error).__name__}"
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    return f"network_error:{type(error).__name__}"


def _classify(response: httpx.Response) -> CreditResult:
    code = response.status_code
    if code in (200, 201):
        return _classify_body(response)
    if code in RETRYABLE_4XX or code >= 500:
        return CreditResult(Outcome.UNKNOWN, f"http_{code}")
    if 400 <= code < 500:
        # The provider refused the request, so it was not processed.
        body = _json_or_empty(response)
        return CreditResult(Outcome.REJECTED, body.get("reason") or f"http_{code}")
    return CreditResult(Outcome.UNKNOWN, f"http_{code}")  # 1xx/3xx: unexpected


def _classify_body(response: httpx.Response) -> CreditResult:
    body = _json_or_empty(response)
    status = body.get("status")
    if status == "accepted":
        return CreditResult(Outcome.ACCEPTED, provider_reference=body.get("provider_reference"))
    if status == "rejected":
        return CreditResult(Outcome.REJECTED, body.get("reason"))
    # A success code with a body we don't understand: we can't tell what happened.
    return CreditResult(Outcome.UNKNOWN, "unreadable_response")


def _json_or_empty(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
