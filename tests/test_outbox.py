"""Tests for the outbox, the relay and the inbox (Bit 8), with NO broker.

A fake publisher stands in for Redpanda, so we can make "the broker" fail
or "the relay" crash at exact moments. tests/test_kafka.py repeats the key
cases against the real Redpanda.
"""

import time
import uuid
from unittest import mock

import pytest
from django.db import transaction

from messaging.inbox import handle_once
from messaging.models import InboxMessage, OutboxMessage
from messaging.outbox import PublishError, publish_event, relay_batch
from notifications.handlers import CONSUMER_NAME, handle_transfer_event, money
from notifications.models import Notification
from tests.helpers import new_transfer, run_concurrently
from transfers import services
from transfers.models import TransferState
from transfers.services import complete, process_internal_transfer, reserve


class FakeBroker:
    """Records what was 'published'. Can refuse, or 'crash' right after publishing."""

    def __init__(self):
        self.received = []  # every message delivered, including duplicates
        self.refuse = False
        self.crash_after_publish = False
        self.delay = 0.0

    def publish(self, messages):
        if self.refuse:
            raise PublishError("broker unavailable")
        time.sleep(self.delay)
        self.received.extend(m.payload for m in messages)
        if self.crash_after_publish:
            raise RuntimeError("relay crashed after the broker confirmed")


def outbox_types(transfer=None):
    messages = OutboxMessage.objects.order_by("id")
    if transfer is not None:
        messages = messages.filter(key=str(transfer.id))
    return [m.event_type for m in messages]


def relay_everything(broker):
    while relay_batch(broker):
        pass


# --- Writing: the message commits with the change, or not at all -----------------


@pytest.mark.django_db
def test_every_state_change_writes_an_outbox_message(ama_has_100):
    transfer = process_internal_transfer(new_transfer().id)

    assert outbox_types(transfer) == [
        "transfer.initiated",
        "transfer.reserved",
        "transfer.completed",
    ]
    last = OutboxMessage.objects.order_by("id").last()
    assert last.topic == "transfer-events"
    assert last.published_at is None  # written, not yet sent
    assert last.payload["event_id"] == str(last.event_id)
    assert last.payload["data"] == {
        "transfer_id": str(transfer.id),
        "state": "completed",
        "from_state": "reserved",
        "reason": "",
        "source": "wallet:ama",
        "destination": "wallet:kofi",
        "amount": 3_000,
        "currency": "GHS",
        "payout": None,  # an internal transfer (Bit 9 adds payouts)
    }


@pytest.mark.django_db
def test_a_failed_transfer_announces_why(ama_has_100):
    transfer = process_internal_transfer(new_transfer(amount=50_000).id)

    assert outbox_types(transfer) == ["transfer.initiated", "transfer.failed"]
    assert OutboxMessage.objects.last().payload["data"]["reason"] == "insufficient_funds"


@pytest.mark.django_db
def test_rolled_back_change_leaves_no_message(ama_has_100):
    transfer = new_transfer()
    reserve(transfer.id)

    with (
        mock.patch.object(services, "record_entry", side_effect=RuntimeError("crash")),
        pytest.raises(RuntimeError),
    ):
        complete(transfer.id)

    transfer.refresh_from_db()
    assert transfer.state == TransferState.RESERVED
    # No "completed" announcement for a completion that never happened.
    assert outbox_types(transfer) == ["transfer.initiated", "transfer.reserved"]


@pytest.mark.django_db(transaction=True)
def test_publish_event_refuses_to_run_outside_a_transaction():
    with pytest.raises(RuntimeError, match="inside the transaction"):
        publish_event(topic="t", key="k", event_type="x", data={})


# --- Relaying: at least once, in order --------------------------------------------


@pytest.mark.django_db
def test_relay_sends_in_order_and_marks_published(ama_has_100):
    first = process_internal_transfer(new_transfer().id)
    second = process_internal_transfer(new_transfer(amount=50_000).id)
    broker = FakeBroker()

    assert relay_batch(broker) == 5
    assert relay_batch(broker) == 0  # nothing left: each message sent once

    sent = [(p["data"]["transfer_id"], p["type"]) for p in broker.received]
    assert sent == [
        (str(first.id), "transfer.initiated"),
        (str(first.id), "transfer.reserved"),
        (str(first.id), "transfer.completed"),
        (str(second.id), "transfer.initiated"),
        (str(second.id), "transfer.failed"),
    ]
    assert not OutboxMessage.objects.filter(published_at__isnull=True).exists()


@pytest.mark.django_db
def test_relay_works_in_batches(ama_has_100):
    for _ in range(3):
        process_internal_transfer(new_transfer(amount=100).id)  # 3 messages each
    broker = FakeBroker()

    assert [relay_batch(broker, batch_size=4) for _ in range(4)] == [4, 4, 1, 0]
    assert len(broker.received) == 9


@pytest.mark.django_db
def test_broker_down_loses_nothing(ama_has_100):
    process_internal_transfer(new_transfer().id)
    broker = FakeBroker()
    broker.refuse = True

    with pytest.raises(PublishError):
        relay_batch(broker)
    assert OutboxMessage.objects.filter(published_at__isnull=True).count() == 3

    broker.refuse = False  # the broker comes back
    assert relay_batch(broker) == 3
    assert len(broker.received) == 3


@pytest.mark.django_db
def test_crash_after_publishing_causes_duplicates_not_loss(ama_has_100):
    process_internal_transfer(new_transfer().id)
    broker = FakeBroker()
    broker.crash_after_publish = True

    with pytest.raises(RuntimeError):
        relay_batch(broker)  # the broker has them, but they were never marked
    broker.crash_after_publish = False
    relay_batch(broker)  # so they are sent again

    ids = [p["event_id"] for p in broker.received]
    assert len(ids) == 6
    assert len(set(ids)) == 3  # every message twice: at-least-once delivery


@pytest.mark.django_db(transaction=True)
def test_two_relays_at_once_never_send_the_same_message(ama_has_100):
    for _ in range(6):
        process_internal_transfer(new_transfer(amount=100).id)  # 18 messages
    broker = FakeBroker()
    broker.delay = 0.05  # each batch takes a while, so the relays really overlap

    def relay():
        sent = 0
        while batch := relay_batch(broker, batch_size=3):
            sent += batch
        return sent

    results = run_concurrently([relay, relay])

    assert sum(results) == 18
    assert all(r > 0 for r in results)  # both relays did some of the work
    ids = [p["event_id"] for p in broker.received]
    assert len(ids) == len(set(ids)) == 18


# --- Receiving: the inbox makes duplicates harmless --------------------------------


@pytest.mark.django_db
def test_inbox_runs_each_event_once():
    calls = []
    event_id = str(uuid.uuid4())

    assert handle_once("c", event_id, lambda: calls.append(1)) is True
    assert handle_once("c", event_id, lambda: calls.append(1)) is False  # duplicate skipped
    assert handle_once("other", event_id, lambda: calls.append(1)) is True  # separate consumer
    assert len(calls) == 2


@pytest.mark.django_db
def test_failed_handler_is_retried_on_redelivery():
    event_id = str(uuid.uuid4())

    def broken():
        raise RuntimeError("SMS gateway down")

    with pytest.raises(RuntimeError):
        handle_once("c", event_id, broken)
    assert not InboxMessage.objects.exists()  # rolled back together with the work

    assert handle_once("c", event_id, lambda: None) is True


@pytest.mark.django_db
def test_duplicate_deliveries_produce_one_set_of_notifications(ama_has_100):
    transfer = process_internal_transfer(new_transfer().id)
    broker = FakeBroker()
    broker.crash_after_publish = True
    with pytest.raises(RuntimeError):
        relay_batch(broker)
    broker.crash_after_publish = False
    relay_everything(broker)
    assert len(broker.received) == 6  # every event delivered twice

    for event in broker.received:
        handle_once(CONSUMER_NAME, event["event_id"], lambda e=event: handle_transfer_event(e))

    texts = sorted(Notification.objects.values_list("account_code", "text"))
    ref = str(transfer.id)[:8]
    assert texts == [
        ("wallet:ama", f"You sent GHS 30.00 to wallet:kofi. Ref {ref}."),
        ("wallet:kofi", f"You received GHS 30.00 from wallet:ama. Ref {ref}."),
    ]


@pytest.mark.parametrize(
    "amount, text", [(3_000, "GHS 30.00"), (5, "GHS 0.05"), (123_456_789, "GHS 1,234,567.89")]
)
def test_money_formatting_uses_integers(amount, text):
    assert money(amount, "GHS") == text


@pytest.mark.django_db
def test_outbox_message_is_part_of_the_api_request_transaction(ama_has_100):
    """The outbox row is written even when the transfer is created inside another transaction."""
    with transaction.atomic():
        transfer = new_transfer()
        assert outbox_types(transfer) == ["transfer.initiated"]
        transaction.set_rollback(True)
    assert outbox_types() == []
