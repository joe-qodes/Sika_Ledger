"""The outbox relay: copies committed outbox messages to Redpanda.

    python manage.py relay_outbox            # run forever
    python manage.py relay_outbox --once     # empty the outbox, then stop

Run ONE relay. Two would never send a message twice (SKIP LOCKED), but they
could send a transfer's events out of order, as each holds a different batch.
"""

import time

from django.conf import settings
from django.core.management.base import BaseCommand

from messaging.outbox import KafkaPublisher, PublishError, ensure_topic, relay_batch
from messaging.shutdown import stop_on_sigterm


class Command(BaseCommand):
    help = "Relay outbox messages to the message broker."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="stop when the outbox is empty")
        parser.add_argument("--interval", type=float, default=0.5, help="seconds between polls")
        parser.add_argument("--batch-size", type=int, default=100)

    def handle(self, *args, **opts):
        stop_on_sigterm()  # a container stop must take the clean exit path
        servers = settings.KAFKA_BOOTSTRAP_SERVERS
        ensure_topic(servers, settings.TRANSFER_EVENTS_TOPIC)
        publisher = KafkaPublisher(servers)
        self.stdout.write(f"Relaying outbox to {servers}. Ctrl+C to stop.")
        total = 0
        try:
            while True:
                try:
                    sent = relay_batch(publisher, opts["batch_size"])
                except PublishError as error:
                    # Nothing was marked published, so nothing is lost: just try again.
                    self.stderr.write(f"broker did not confirm, will retry: {error}")
                    time.sleep(opts["interval"] * 4)
                    continue
                total += sent
                if sent:
                    self.stdout.write(f"sent {sent} (total {total})")
                elif opts["once"]:
                    break
                else:
                    time.sleep(opts["interval"])
        except KeyboardInterrupt:
            pass
        finally:
            publisher.close()
        self.stdout.write(f"Relayed {total} message(s).")
