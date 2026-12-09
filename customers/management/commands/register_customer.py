"""Open a wallet for a customer, as an agent would (Bit 15).

    python manage.py register_customer 0241234567 "Ama Mensah"

The password is asked for interactively, so it never lands in shell history.
"""

import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from customers.services import InvalidInput, register_customer
from security import audit


class Command(BaseCommand):
    help = "Register a customer and open their wallet."

    def add_arguments(self, parser):
        parser.add_argument("phone")
        parser.add_argument("full_name")

    def handle(self, *args, phone, full_name, **opts):
        password = getpass.getpass("Password for the customer: ")
        if password != getpass.getpass("Same password again: "):
            raise CommandError("The passwords don't match.")
        try:
            validate_password(password)
            customer = register_customer(phone, full_name, password)
        except (InvalidInput, ValidationError) as error:
            raise CommandError(" ".join(getattr(error, "messages", [str(error)]))) from error
        audit.record("customer.registered", actor="operator", target=customer.phone)
        self.stdout.write(f"Opened wallet {customer.wallet.code} for {customer}.")
