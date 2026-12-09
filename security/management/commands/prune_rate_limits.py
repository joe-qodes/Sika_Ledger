"""Delete finished rate-limit windows (run hourly, e.g. from cron)."""

from django.core.management.base import BaseCommand

from security.ratelimit import prune


class Command(BaseCommand):
    help = "Delete rate-limit counters older than an hour."

    def handle(self, *args, **opts):
        self.stdout.write(f"Deleted {prune()} old rate-limit window(s).")
