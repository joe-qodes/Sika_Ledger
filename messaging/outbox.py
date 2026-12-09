"""Writing to the outbox, and relaying it to the broker (Bit 8, ADR-0010).

Why not just send to Redpanda right after saving the transfer? Because the
two can't be done atomically:

    save transfer, commit  ->  (crash here)  ->  send message      LOST message
    send message           ->  (rollback)    ->  transfer not saved  INVENTED message

The outbox avoids both: the message is a database row, committed with the
state change. Only the RELAY talks to the broker, and it marks a message
published only after the broker confirmed it.
"""

import json
from typing import Protocol

from django.db import transaction
from django.utils import timezone

from observability.context import request_id

from .models import OutboxMessage


def publish_event(*, topic: str, key: str, event_type: str, data: dict) -> OutboxMessage:
    """Add a message to the outbox, inside the caller's transaction.

    Must be called inside transaction.atomic(), together with the state change
    it announces. If that transaction rolls back, the message disappears with it.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "publish_event() must run inside the transaction of the change it announces"
        )
    message = OutboxMessage(topic=topic, key=key, event_type=event_type)
    message.payload = {
        "event_id": str(message.event_id),
        "type": event_type,
        "occurred_at": timezone.now().isoformat(),
        "data": data,
        # The API request that caused this event: lets logs be followed across services.
        "request_id": request_id.get(),
    }
    message.save()
    return message


# --- The relay ---------------------------------------------------------------


class PublishError(Exception):
    """The broker did not confirm every message in the batch."""


class Publisher(Protocol):
    """Anything that can deliver a batch, raising PublishError unless ALL are confirmed."""

    def publish(self, messages: list[OutboxMessage]) -> None: ...


def relay_batch(publisher: Publisher, batch_size: int = 100) -> int:
    """Send the oldest unpublished messages, then mark them published.

    Returns how many were sent (0 means the outbox is empty).

    - FOR UPDATE SKIP LOCKED: a second relay running at the same time skips
      rows the first one is busy with, instead of waiting or sending them too.
    - Marked published only AFTER the broker confirmed. A crash in between
      means the batch is sent again: a duplicate, never a loss.
    - The transaction stays open while the broker is called. That's acceptable
      here (unlike for providers) because it locks only these outbox rows,
      which nothing else updates; inserting new messages isn't blocked.
    """
    with transaction.atomic(durable=True):
        batch = list(
            OutboxMessage.objects.select_for_update(skip_locked=True)
            .filter(published_at__isnull=True)
            .order_by("id")[:batch_size]
        )
        if not batch:
            return 0
        publisher.publish(batch)
        OutboxMessage.objects.filter(id__in=[m.id for m in batch]).update(
            published_at=timezone.now()
        )
    return len(batch)


class KafkaPublisher:
    """Publishes to Redpanda (or any Kafka-compatible broker)."""

    def __init__(self, bootstrap_servers: str, *, timeout: float = 10.0):
        from confluent_kafka import Producer

        self.timeout = timeout
        self.producer = Producer(
            {
                "bootstrap.servers": bootstrap_servers,
                "acks": "all",  # confirmed only once the broker has stored it
                "enable.idempotence": True,  # the producer's own retries can't duplicate
                "delivery.timeout.ms": int(timeout * 1000),
            }
        )

    def publish(self, messages: list[OutboxMessage]) -> None:
        errors = []

        def on_delivery(error, _message):
            if error is not None:
                errors.append(error)

        for message in messages:
            self.producer.produce(
                message.topic,
                key=message.key.encode(),
                value=json.dumps(message.payload).encode(),
                headers={"event_type": message.event_type},
                on_delivery=on_delivery,
            )
        not_delivered = self.producer.flush(self.timeout)  # wait for every confirmation
        if not_delivered or errors:
            raise PublishError(f"{not_delivered} unconfirmed, errors: {errors[:3]}")

    def close(self) -> None:
        self.producer.flush(self.timeout)


def ensure_topic(bootstrap_servers: str, topic: str, partitions: int = 3) -> None:
    """Create a topic if it doesn't exist yet."""
    from confluent_kafka import KafkaException
    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": bootstrap_servers})
    future = admin.create_topics([NewTopic(topic, num_partitions=partitions)])[topic]
    try:
        future.result(timeout=10)  # always wait: an abandoned future blocks interpreter exit
    except KafkaException as error:
        if "TOPIC_ALREADY_EXISTS" not in str(error):
            raise
