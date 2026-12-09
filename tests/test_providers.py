"""Tests for the provider client against the simulated provider (Bit 7).

Every test talks to a real simulator over real HTTP on localhost, so
timeouts and connection errors are real, not mocked.

The key question in each failure test: DID THE CREDIT ACTUALLY HAPPEN?
We can answer it because the simulator lets tests see its "truth"
(provider.state), which a real system never gets to see.
"""

import random
import time
from collections import Counter

import httpx
import pytest

from provider_sim.server import BackgroundProvider
from providers.client import Outcome, ProviderClient

KOFI = "0241234567"


@pytest.fixture
def provider():
    provider = BackgroundProvider().start()
    httpx.post(f"{provider.base_url}/_accounts", json={"number": KOFI, "name": "Kofi"})
    httpx.post(
        f"{provider.base_url}/_accounts",
        json={"number": "0200000000", "name": "Blocked", "blocked": True},
    )
    yield provider
    provider.stop()


def set_chaos(provider, **settings):
    httpx.put(f"{provider.base_url}/_chaos", json=settings).raise_for_status()


def make_client(provider, **options):
    defaults = {"timeout": 1.0, "max_attempts": 3, "sleep": lambda seconds: None}
    return ProviderClient(provider.base_url, **(defaults | options))


def credit(client, reference="t-1", account=KOFI, amount=3_000, currency="GHS"):
    return client.send_credit(
        reference=reference, account_number=account, amount=amount, currency=currency
    )


def kofi_balance(provider):
    return provider.state.accounts[KOFI]["balance"]


# --- Clear answers ------------------------------------------------------------


def test_accepted_credit(provider):
    result = credit(make_client(provider))

    assert result.outcome == Outcome.ACCEPTED
    assert result.provider_reference.startswith("volta-wallet-")
    assert result.attempts == 1
    assert kofi_balance(provider) == 3_000


@pytest.mark.parametrize(
    "account, currency, reason",
    [
        ("0999999999", "GHS", "account_not_found"),
        ("0200000000", "GHS", "account_blocked"),
        (KOFI, "USD", "currency_not_supported"),
    ],
)
def test_rejected_credit(provider, account, currency, reason):
    result = credit(make_client(provider), account=account, currency=currency)

    assert result.outcome == Outcome.REJECTED
    assert result.reason == reason
    assert result.attempts == 1  # a clear "no" is never retried
    assert kofi_balance(provider) == 0


def test_same_reference_is_credited_only_once(provider):
    client = make_client(provider)
    first = credit(client)
    second = credit(client)

    assert first == second  # same provider_reference: the provider recognised the repeat
    assert kofi_balance(provider) == 3_000


# --- Failures: what the caller sees vs. what really happened -------------------


def test_fail_before_processing_is_unknown_and_nothing_happened(provider):
    set_chaos(provider, fail_before_rate=1.0)
    client = make_client(provider)

    result = credit(client)

    assert result.outcome == Outcome.UNKNOWN
    assert result.reason == "http_503"
    assert result.attempts == 3
    assert kofi_balance(provider) == 0  # truth: NOT credited
    assert client.check_credit("t-1").outcome == Outcome.NOT_FOUND


def test_fail_after_processing_is_unknown_but_the_credit_happened(provider):
    set_chaos(provider, fail_after_rate=1.0)
    client = make_client(provider)

    result = credit(client)

    # From the outside this looks exactly like the previous test...
    assert result.outcome == Outcome.UNKNOWN
    assert result.reason == "http_500"
    # ...but this time the money WAS delivered, once, despite 3 attempts.
    assert kofi_balance(provider) == 3_000
    assert client.check_credit("t-1").outcome == Outcome.ACCEPTED


def test_timeout_is_unknown_and_the_credit_happens_later(provider):
    set_chaos(provider, slow_rate=1.0, slow_ms=400)
    client = make_client(provider, timeout=0.1, max_attempts=2)

    result = credit(client)

    assert result.outcome == Outcome.UNKNOWN
    assert result.reason == "timeout"
    time.sleep(0.6)  # the provider finishes the work we stopped waiting for
    assert kofi_balance(provider) == 3_000  # once, although we sent it twice
    assert client.check_credit("t-1").outcome == Outcome.ACCEPTED


def test_provider_down_is_unknown(provider):
    client = make_client(provider, max_attempts=2)
    provider.stop()

    result = credit(client)

    assert result.outcome == Outcome.UNKNOWN
    # Refused (Linux) or a connect timeout (Windows retries closed ports): either way
    # the request never reached the provider, and the reason says so.
    assert result.reason.startswith("not_connected:")


# --- Retries ---------------------------------------------------------------------


def test_retry_recovers_from_a_temporary_failure(provider):
    set_chaos(provider, fail_before_rate=1.0)

    def provider_recovers_while_we_wait(seconds):
        set_chaos(provider)  # all failure rates back to 0

    result = credit(make_client(provider, sleep=provider_recovers_while_we_wait))

    assert result.outcome == Outcome.ACCEPTED
    assert result.attempts == 2
    assert kofi_balance(provider) == 3_000


def test_backoff_grows_exponentially_with_jitter_and_is_capped(provider):
    client = make_client(provider, backoff_base=0.2, backoff_cap=1.0, rng=random.Random(7))

    for attempt, ceiling in [(1, 0.2), (2, 0.4), (3, 0.8), (4, 1.0), (10, 1.0)]:
        delays = [client.backoff_delay(attempt) for _ in range(200)]
        assert all(0 <= d <= ceiling for d in delays)
        assert max(delays) > ceiling * 0.8  # jitter spreads them across the whole range


@pytest.mark.parametrize(
    "status, expected",
    [
        (408, Outcome.UNKNOWN),
        (429, Outcome.UNKNOWN),
        (502, Outcome.UNKNOWN),
        (400, Outcome.REJECTED),
    ],
)
def test_status_codes_are_classified_correctly(status, expected):
    from providers.client import _classify

    response = httpx.Response(status, json={"error": "x"})
    assert _classify(response).outcome == expected


def test_success_code_with_unreadable_body_is_unknown():
    from providers.client import _classify

    assert _classify(httpx.Response(201, text="<html>oops</html>")).outcome == Outcome.UNKNOWN


# --- A chaos run: hundreds of credits under random failures --------------------


def test_chaos_run_never_double_credits_and_never_lies(provider):
    set_chaos(
        provider, fail_before_rate=0.15, fail_after_rate=0.15, slow_rate=0.05, slow_ms=300, seed=42
    )
    client = make_client(provider, timeout=0.1, max_attempts=2)

    results = {f"ref-{i}": credit(client, reference=f"ref-{i}", amount=100) for i in range(150)}
    time.sleep(0.4)  # let any slow requests finish on the provider's side

    truth = provider.state.credits
    credited = {ref for ref, c in truth.items() if c["status_code"] == 201}
    outcomes = Counter(r.outcome for r in results.values())

    # Never lies: ACCEPTED was really credited.
    assert all(ref in credited for ref, r in results.items() if r.outcome == Outcome.ACCEPTED)
    # Never double-credits: total money equals 100 per credited reference.
    assert kofi_balance(provider) == 100 * len(credited)
    # The ambiguity is real: some UNKNOWNs were credited, some were not.
    unknown = [ref for ref, r in results.items() if r.outcome == Outcome.UNKNOWN]
    assert any(ref in credited for ref in unknown)
    assert any(ref not in credited for ref in unknown)
    assert outcomes[Outcome.ACCEPTED] > 0
