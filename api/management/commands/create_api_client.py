"""Create an API client and print its key once.

Usage:  python manage.py create_api_client "Demo wallet app"
"""

from django.core.management.base import BaseCommand

from api.models import ApiClient
from security.audit import record


class Command(BaseCommand):
    help = "Create an API client and print its secret key (shown only once)."

    def add_arguments(self, parser):
        parser.add_argument("name")

    def handle(self, *args, name, **options):
        client, raw_key = ApiClient.create_with_key(name)
        record(
            "api_client.created",
            actor="cli",
            target=f"api_client:{client.pk}",
            details={"name": name},
        )
        self.stdout.write(f"Created API client #{client.pk}: {client.name}")
        self.stdout.write(self.style.WARNING("Key (store it now; it cannot be shown again):"))
        self.stdout.write(raw_key)
