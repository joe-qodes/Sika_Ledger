"""Velocity rules (FR-11, Bit 14, ADR-0017): how much and how often a wallet can send."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from api.models import ApiClient
from ledger.services import Line, get_balance, post_entry
from security.models import AuditEvent
from tests.helpers import new_transfer, run_concurrently
from tests.test_api import make_http_client, send
from transfers.models import Transfer, TransferState
from transfers.services import (
    find_suspense_mismatch,
    process_internal_transfer,
    reserve,
    reverse,
)


@pytest.fixture
def limits(settings):
    settings.VELOCITY_LIMITS = {"daily_amount": 5_000, "hourly_count": 3}  # GHS 50.00, 3 per hour
    return settings.VELOCITY_LIMITS


def send_internal(amount=1_000):
    return process_internal_transfer(new_transfer(amount=amount).id)


@pytest.mark.django_db
def test_the_hourly_count_is_enforced(ama_has_100, limits):
    results = [send_internal().state for _ in range(4)]

    assert results == ["completed", "completed", "completed", "failed"]
    blocked = Transfer.objects.get(state=TransferState.FAILED)
    assert blocked.failure_reason == "velocity_limit"
    assert get_balance(ama_has_100["ama"]) == 7_000  # the 4th moved no money


@pytest.mark.django_db
def test_the_daily_amount_is_enforced(ama_has_100, limits):
    assert send_internal(4_000).state == "completed"
    assert send_internal(1_001).state == "failed"  # 5,001 > 5,000
    assert send_internal(1_000).state == "completed"  # exactly 5,000 is allowed


@pytest.mark.django_db
def test_reversed_and_old_transfers_do_not_count(ama_has_100, limits):
    transfer = new_transfer(amount=4_000)
    reserve(transfer.id)
    reverse(transfer.id, reason="test")  # the money came back: it doesn't count
    assert send_internal(4_000).state == "completed"
    assert send_internal(4_000).state == "failed"  # 8,000 today > 5,000

    tomorrow = timezone.now() + timedelta(hours=25)  # history can't be edited, so move the clock
    with mock.patch("transfers.services.timezone.now", return_value=tomorrow):
        assert send_internal(4_000).state == "completed"


@pytest.mark.django_db
def test_system_accounts_are_not_limited(accounts, limits):
    for _ in range(5):
        transfer = new_transfer(amount=100, source="settlement:agent-network")
        assert process_internal_transfer(transfer.id).state == "completed"


@pytest.mark.django_db(transaction=True)
def test_simultaneous_transfers_cannot_slip_past_the_limit(ama_has_100, limits):
    post_entry("more", [Line("settlement:agent-network", -90_000), Line("wallet:ama", 90_000)])
    ids = [new_transfer(amount=100).id for _ in range(10)]

    results = run_concurrently([lambda i=i: reserve(i) for i in ids])

    assert not [r for r in results if isinstance(r, Exception)]
    states = sorted(r.state for r in results)
    assert states.count("reserved") == 3  # exactly the limit, never more
    assert states.count("failed") == 7
    assert find_suspense_mismatch() is None


@pytest.mark.django_db
def test_a_blocked_transfer_is_audited_and_reported_by_the_api(ama_has_100, limits):
    _, key = ApiClient.create_with_key("app")
    http = make_http_client(key)
    body = {
        "source": "wallet:ama",
        "destination": "wallet:kofi",
        "amount": 2_000,
        "currency": "GHS",
    }

    responses = [send(http, f"k{i}", body) for i in range(3)]

    assert [r.json()["status"] for r in responses] == ["completed", "completed", "failed"]
    assert responses[2].json()["failure_reason"] == "velocity_limit"
    event = AuditEvent.objects.get(action="transfer.velocity_blocked")
    assert event.target == "wallet:ama"
    assert event.details["rule"] == "daily_amount"
