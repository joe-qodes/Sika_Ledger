"""End-to-end tests against a real Redpanda broker (Bit 8).

transfer -> outbox -> relay -> Redpanda -> consumer -> inbox -> notifications

These need `docker compose up -d`. Without a broker they are SKIPPED,
unless KAFKA_REQUIRED=1 is set (as CI does), in which case they FAIL: a CI
run must never pass just because the broker was missing.
"""

import os
import uuid

import pytest
from django.conf import settings
from django.db import transaction

from messaging.inbox import consume
from messaging.models import InboxMessage
from messaging.outbox import KafkaPublisher, ensure_topic, relay_batch
from notifications.handlers import handle_transfer_event
from notifications.models import Notification
from providers.models import Payout, PayoutStatus
from providers.payouts import create_payout_transfer, handle_payout_event
from tests.conftest import KOFI
from tests.helpers import new_transfer
from transfers.models import TransferState
from transfers.services import process_internal_transfer, reserve
from webhooks.models import DeliveryStatus, WebhookDelivery
from webhooks.services import deliver_due, enqueue_for_event

pytestmark = pytest.mark.kafka


@pytest.fixture(scope="module")
def broker():
    from confluent_kafka.admin import AdminClient

    servers = settings.KAFKA_BOOTSTRAP_SERVERS
    try:
        AdminClient({"bootstrap.servers": servers}).list_topics(timeout=3)
    except Exception as error:
        if os.environ.get("KAFKA_REQUIRED") == "1":
            pytest.fail(f"KAFKA_REQUIRED=1 but no broker at {servers}: {error}")
        pytest.skip(f"no Kafka broker at {servers} (run: docker compose up -d)")
    return servers


@pytest.fixture
def topic(broker, settings):
    """A fresh topic per test, so tests never see each other's messages."""
    name = f"test-transfer-events-{uuid.uuid4().hex[:8]}"
    ensure_topic(broker, name)
    settings.TRANSFER_EVENTS_TOPIC = name
    yield name
    from confluent_kafka.admin import AdminClient

    admin = AdminClient({"bootstrap.servers": broker})  # keep a reference until the answer arrives
    admin.delete_topics([name])[name].result(timeout=10)  # always wait: see the Bit 8 notes


class CrashAfterPublish:
    """Real publishing, then a 'crash' before the relay can mark the batch."""

    def __init__(self, publisher):
        self.publisher = publisher

    def publish(self, messages):
        self.publisher.publish(messages)
        raise RuntimeError("relay crashed after the broker confirmed")


def consume_all(broker, topic, expected):
    return consume(
        consumer_name=f"test-{uuid.uuid4().hex[:8]}",  # new group: reads the topic from the start
        topics=[topic],
        handle=handle_transfer_event,
        bootstrap_servers=broker,
        max_messages=expected,
        idle_timeout=15,
    )


@pytest.mark.django_db
def test_transfer_events_travel_through_redpanda_to_notifications(broker, topic, ama_has_100):
    process_internal_transfer(new_transfer().id)  # 3 events
    process_internal_transfer(new_transfer(amount=50_000).id)  # 2 events (failed)
    publisher = KafkaPublisher(broker)
    try:
        assert relay_batch(publisher) == 5
    finally:
        publisher.close()

    stats = consume_all(broker, topic, expected=5)

    assert stats == {"received": 5, "handled": 5, "duplicates": 0}
    texts = sorted(Notification.objects.values_list("account_code", "text"))
    assert [code for code, _ in texts] == ["wallet:ama", "wallet:ama", "wallet:kofi"]
    assert any("failed: insufficient funds" in text for _, text in texts)


@pytest.mark.django_db
def test_duplicates_from_a_relay_crash_are_absorbed_by_the_inbox(broker, topic, ama_has_100):
    process_internal_transfer(new_transfer().id)  # 3 events
    publisher = KafkaPublisher(broker)
    try:
        with pytest.raises(RuntimeError):
            relay_batch(CrashAfterPublish(publisher))  # in Redpanda, but not marked
        assert relay_batch(publisher) == 3  # so the relay sends them again
    finally:
        publisher.close()

    stats = consume_all(broker, topic, expected=6)

    assert stats == {"received": 6, "handled": 3, "duplicates": 3}
    assert Notification.objects.count() == 2  # one "sent", one "received": not four
    assert InboxMessage.objects.count() == 3


@pytest.mark.django_db
def test_payout_worker_sends_reserved_payouts_from_redpanda(broker, topic, volta, ama_has_100):
    with transaction.atomic():
        transfer = create_payout_transfer(
            source="wallet:ama",
            provider="volta-wallet",
            account_number=KOFI,
            amount=3_000,
            currency="GHS",
        )
    reserve(transfer.id)  # 2 events: initiated, reserved
    publisher = KafkaPublisher(broker)
    try:
        relay_batch(publisher)
    finally:
        publisher.close()

    stats = consume(
        consumer_name=f"test-payouts-{uuid.uuid4().hex[:8]}",
        topics=[topic],
        handle=handle_payout_event,
        bootstrap_servers=broker,
        max_messages=2,
        idle_timeout=15,
        use_inbox=False,
    )

    assert stats["received"] == 2
    transfer.refresh_from_db()
    assert transfer.state == TransferState.COMPLETED
    assert Payout.objects.get(pk=transfer.pk).status == PayoutStatus.ACCEPTED
    assert volta.state.accounts[KOFI]["balance"] == 3_000


@pytest.mark.django_db
def test_a_transfer_webhook_travels_through_redpanda_to_the_client(
    broker, topic, merchant, receiver
):
    merchant.post(
        "/v1/transfers",
        {"source": "wallet:ama", "destination": "wallet:kofi", "amount": 3_000, "currency": "GHS"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="webhook-e2e",
    )
    publisher = KafkaPublisher(broker)
    try:
        assert relay_batch(publisher) == 3
    finally:
        publisher.close()

    stats = consume(
        consumer_name=f"test-webhooks-{uuid.uuid4().hex[:8]}",
        topics=[topic],
        handle=enqueue_for_event,
        bootstrap_servers=broker,
        max_messages=3,
        idle_timeout=15,
    )
    assert stats["handled"] == 3
    assert deliver_due() == 1

    assert WebhookDelivery.objects.get().status == DeliveryStatus.DELIVERED
    [request] = receiver.app.state.received
    assert request["verified"] is True
