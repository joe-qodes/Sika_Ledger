"""The outbox and the inbox: the two tables behind reliable messaging (Bit 8, ADR-0010).

OUTBOX (sending side)
    A state change and the message announcing it are written in the SAME
    database transaction. Either both exist or neither does. A separate
    relay process later copies unpublished messages to the broker (Redpanda)
    and marks them published.

INBOX (receiving side)
    The relay may send a message more than once (it can crash after sending
    but before marking). So each consumer records the event ids it has
    handled, in the same transaction as its own work, and skips repeats.

At-least-once delivery + idempotent consumers = each event's effect happens once.
"""

import uuid

from django.db import models
from django.db.models import Q


class OutboxMessage(models.Model):
    # Global, unique identity of the event. Consumers deduplicate on this.
    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    topic = models.CharField(max_length=100)
    # Messages with the same key go to the same partition, so the broker keeps them in order.
    key = models.CharField(max_length=100)
    event_type = models.CharField(max_length=100)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            # The relay's query only ever looks at unpublished rows: a "partial"
            # index stays small however many millions of messages were published.
            models.Index(
                fields=["id"],
                condition=Q(published_at__isnull=True),
                name="outbox_unpublished_idx",
            )
        ]

    def __str__(self):
        return f"#{self.pk} {self.event_type} ({'published' if self.published_at else 'pending'})"


class InboxMessage(models.Model):
    """'Consumer X has handled event Y.' One row per (consumer, event)."""

    consumer = models.CharField(max_length=100)
    event_id = models.UUIDField()
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["consumer", "event_id"], name="inbox_once_per_consumer")
        ]

    def __str__(self):
        return f"{self.consumer} handled {self.event_id}"
