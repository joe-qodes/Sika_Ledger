"""Turns final transfer events into webhook deliveries (one per client endpoint).

python manage.py consume_webhooks
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from messaging.inbox import consume
from messaging.shutdown import stop_on_sigterm
from webhooks.services import enqueue_for_event


class Command(BaseCommand):
    help = "Consume transfer events and queue webhook deliveries."

    def add_arguments(self, parser):
        parser.add_argument("--idle", type=float, default=None, help="stop after N idle seconds")

    def handle(self, *args, **opts):
        stop_on_sigterm()  # a container stop must take the clean exit path
        self.stdout.write(f"Webhook consumer on {settings.TRANSFER_EVENTS_TOPIC}. Ctrl+C to stop.")
        try:
            stats = consume(
                consumer_name="webhooks",
                topics=[settings.TRANSFER_EVENTS_TOPIC],
                handle=enqueue_for_event,  # DB only: runs inside the inbox transaction
                bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
                idle_timeout=opts["idle"],
            )
        except KeyboardInterrupt:
            return
        self.stdout.write(
            f"received {stats['received']}, skipped {stats['duplicates']} duplicate(s)"
        )
