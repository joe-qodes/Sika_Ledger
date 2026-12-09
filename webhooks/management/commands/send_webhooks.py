"""Sends due webhook deliveries, retrying failures with backoff.

python manage.py send_webhooks            # run forever
python manage.py send_webhooks --once     # send what's due now, then stop
"""

import time

from django.core.management.base import BaseCommand

from messaging.shutdown import stop_on_sigterm
from webhooks.services import deliver_due


class Command(BaseCommand):
    help = "Send due webhook deliveries."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=float, default=1.0)

    def handle(self, *args, **opts):
        stop_on_sigterm()  # a container stop must take the clean exit path
        try:
            while True:
                if sent := deliver_due():
                    self.stdout.write(f"attempted {sent} delivery(ies)")
                if opts["once"]:
                    break
                time.sleep(opts["interval"])
        except KeyboardInterrupt:
            pass
