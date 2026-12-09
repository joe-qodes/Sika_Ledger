"""The payout worker: sends credits to providers when a payout is reserved.

    python manage.py consume_payouts

It doesn't use the inbox: dispatch() calls a provider, so it can't run inside
a database transaction, and it's idempotent on its own (a decided payout is
never re-sent; the provider deduplicates re-sends). A redelivered event is harmless.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from messaging.inbox import consume
from messaging.shutdown import stop_on_sigterm
from providers.payouts import handle_payout_event


class Command(BaseCommand):
    help = "Consume transfer events and send reserved payouts to their providers."

    def add_arguments(self, parser):
        parser.add_argument("--idle", type=float, default=None, help="stop after N idle seconds")

    def handle(self, *args, **opts):
        stop_on_sigterm()  # a container stop must take the clean exit path
        self.stdout.write(f"Payout worker on {settings.TRANSFER_EVENTS_TOPIC}. Ctrl+C to stop.")
        try:
            stats = consume(
                consumer_name="payouts",
                topics=[settings.TRANSFER_EVENTS_TOPIC],
                handle=handle_payout_event,
                bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
                idle_timeout=opts["idle"],
                use_inbox=False,
            )
        except KeyboardInterrupt:
            return
        self.stdout.write(f"received {stats['received']}")
