"""Receiving messages: the inbox and the consumer loop (Bit 8, ADR-0010)."""

import json
import logging
import time
from collections.abc import Callable

from django.conf import settings
from django.db import connection, transaction

from observability.context import new_request_id, request_id

logger = logging.getLogger(__name__)


def handle_once(consumer: str, event_id: str, handler: Callable[[], None]) -> bool:
    """Run handler() unless this consumer has already handled this event.

    The inbox row and the handler's own writes commit in ONE transaction:
    - handler succeeds -> both are saved; a redelivery is skipped.
    - handler fails    -> both roll back; a redelivery tries again.

    Returns True if the handler ran, False if it was a duplicate.
    """
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO messaging_inboxmessage (consumer, event_id, processed_at)
                VALUES (%s, %s, now())
                ON CONFLICT (consumer, event_id) DO NOTHING
                RETURNING id
                """,
                [consumer, event_id],
            )
            if cursor.fetchone() is None:
                return False  # handled before: skip
        handler()
    return True


def consume(
    *,
    consumer_name: str,
    topics: list[str],
    handle: Callable[[dict], None],
    bootstrap_servers: str,
    max_messages: int | None = None,
    idle_timeout: float | None = None,
    use_inbox: bool = True,
) -> dict:
    """Read events from the broker and handle each one once.

    Order per message:
      1. handle it (inbox + work, one DB transaction, committed);
      2. THEN tell the broker "done" (commit the offset).
    A crash between 1 and 2 makes the broker redeliver; the inbox skips it.
    The reverse order could lose a message: "done" recorded, work never committed.

    Stops after max_messages, or after idle_timeout seconds without messages
    (both None = run forever, as the management command does).

    use_inbox=False: for handlers that are idempotent by themselves and must
    run OUTSIDE a database transaction, e.g. because they call a provider.
    """
    from confluent_kafka import Consumer

    consumer = Consumer(
        {
            "bootstrap.servers": bootstrap_servers,
            # Prefixed per environment (Bit 14): environments sharing a broker must not
            # share consumer groups, or each one's consumers stall the other's.
            "group.id": settings.KAFKA_GROUP_PREFIX + consumer_name,
            "enable.auto.commit": False,  # we decide when a message counts as done
            "auto.offset.reset": "earliest",
        }
    )
    stats = {"received": 0, "handled": 0, "duplicates": 0}
    consumer.subscribe(topics)
    last_message_at = time.monotonic()
    try:
        while max_messages is None or stats["received"] < max_messages:
            message = consumer.poll(1.0)
            if message is None:
                if idle_timeout is not None and time.monotonic() - last_message_at > idle_timeout:
                    break
                continue
            if message.error():
                logger.warning("broker error: %s", message.error())
                continue
            last_message_at = time.monotonic()
            stats["received"] += 1
            event = json.loads(message.value())
            # Continue the original request's id, so this consumer's logs join up with it.
            token = request_id.set(event.get("request_id") or new_request_id())
            if use_inbox:
                ran = handle_once(consumer_name, event["event_id"], lambda e=event: handle(e))
            else:
                handle(event)
                ran = True
            stats["handled" if ran else "duplicates"] += 1
            logger.info(
                "event handled",
                extra={"consumer": consumer_name, "type": event["type"], "duplicate": not ran},
            )
            request_id.reset(token)
            consumer.commit(message=message, asynchronous=False)
    finally:
        consumer.close()  # leave the group cleanly; an unclosed consumer can block exit
    return stats
