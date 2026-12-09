"""The recovery job: pushes every unfinished transfer towards a final state (INV-6).

python manage.py recover_transfers           # run every 30 seconds, forever
python manage.py recover_transfers --once    # one pass, then stop
"""

import time

from django.core.management.base import BaseCommand

from messaging.shutdown import stop_on_sigterm
from providers.payouts import find_unfinished, recover


class Command(BaseCommand):
    help = "Finish transfers left unfinished by crashes, lost events or unknown outcomes."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=float, default=30.0)

    def handle(self, *args, **opts):
        stop_on_sigterm()  # a container stop must take the clean exit path
        try:
            while True:
                done = recover()
                if done:
                    self.stdout.write(f"recovery: {dict(done)}")
                stuck = find_unfinished()
                if stuck:
                    self.stderr.write(f"{len(stuck)} transfer(s) unfinished for over 5 minutes")
                if opts["once"]:
                    break
                time.sleep(opts["interval"])
        except KeyboardInterrupt:
            pass
