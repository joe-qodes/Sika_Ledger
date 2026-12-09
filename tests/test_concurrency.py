"""Concurrency tests: many transfers hitting the same wallets at the same instant.

Each test runs real threads, and each thread has its own database connection,
just as separate web requests would. The tests use transaction=True because
the threads must see each other's committed data.

Widening the race window
------------------------
A race needs two requests to interleave between the overdraft check and the
write. On a fast machine that window is microseconds wide, so the race would
show up only occasionally. `slow_overdraft_check` adds a 50 ms pause right after
the check, which makes any interleaving happen on every run. Correct code
must still pass with the pause; incorrect code then fails reliably, not by luck.
"""

import time
from collections import Counter
from unittest import mock

import pytest

from ledger import services
from ledger.services import InsufficientFunds, Line, get_balance, post_entry
from tests.helpers import run_concurrently

THREADS = 10


@pytest.fixture
def slow_overdraft_check():
    original = services._check_wallets_stay_non_negative

    def check_then_pause(*args, **kwargs):
        original(*args, **kwargs)
        time.sleep(0.05)

    with mock.patch.object(services, "_check_wallets_stay_non_negative", check_then_pause):
        yield


def run_transfers_concurrently(jobs):
    """Run the jobs at the same instant; describe each outcome as a short string."""

    def describe(result):
        if isinstance(result, InsufficientFunds):
            return "insufficient_funds"
        if isinstance(result, Exception):  # anything else is a bug the test should report
            return f"{type(result).__name__}: {result}"
        return "ok"

    return [describe(result) for result in run_concurrently(jobs)]


def transfer(source, destination, pesewas):
    return lambda: post_entry(
        f"{source} pays {destination}", [Line(source, -pesewas), Line(destination, pesewas)]
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_transfers_cannot_overdraw_a_wallet(accounts, slow_overdraft_check):
    # Ama has GHS 100.00. Ten requests each try to send GHS 30.00 at once.
    # Exactly three can succeed (90.00); the other seven must be refused.
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])

    outcomes = run_transfers_concurrently([transfer("wallet:ama", "wallet:kofi", 3_000)] * THREADS)

    assert Counter(outcomes) == {"ok": 3, "insufficient_funds": 7}
    assert get_balance(accounts["ama"]) == 1_000
    assert get_balance(accounts["kofi"]) == 9_000


@pytest.mark.django_db(transaction=True)
def test_opposite_transfers_at_the_same_time_do_not_deadlock(accounts, slow_overdraft_check):
    # Ama pays Kofi while Kofi pays Ama, repeatedly and simultaneously. If each
    # request locked "its own" wallet first, they would wait for each other
    # forever (a deadlock), and PostgreSQL would abort one of them.
    post_entry(
        "cash in",
        [
            Line("settlement:agent-network", -20_000),
            Line("wallet:ama", 10_000),
            Line("wallet:kofi", 10_000),
        ],
    )

    jobs = [transfer("wallet:ama", "wallet:kofi", 100), transfer("wallet:kofi", "wallet:ama", 100)]
    outcomes = run_transfers_concurrently(jobs * (THREADS // 2))

    assert outcomes == ["ok"] * THREADS
    assert get_balance(accounts["ama"]) == 10_000
    assert get_balance(accounts["kofi"]) == 10_000
