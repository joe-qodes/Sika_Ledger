"""The notifications consumer: turns transfer events into customer notifications.

python manage.py consume_notifications               # run forever
python manage.py consume_notifications --idle 5      # stop after 5 s without messages
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from messaging.inbox import consume
from messaging.shutdown import stop_on_sigterm
from notifications.handlers import CONSUMER_NAME, handle_transfer_event


class Command(BaseCommand):
    help = "Consume transfer events and create customer notifications."

    def add_arguments(self, parser):
        parser.add_argument("--idle", type=float, default=None, help="stop after N idle seconds")

    def handle(self, *args, **opts):
        stop_on_sigterm()  # a container stop must take the clean exit path
        self.stdout.write(f"Consuming {settings.TRANSFER_EVENTS_TOPIC}. Ctrl+C to stop.")
        try:
            stats = consume(
                consumer_name=CONSUMER_NAME,
                topics=[settings.TRANSFER_EVENTS_TOPIC],
                handle=handle_transfer_event,
                bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
                idle_timeout=opts["idle"],
            )
        except KeyboardInterrupt:
            return
        self.stdout.write(
            f"received {stats['received']}, handled {stats['handled']}, "
            f"skipped {stats['duplicates']} duplicate(s)"
        )
