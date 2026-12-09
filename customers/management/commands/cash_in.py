"""An agent takes cash and credits a customer's wallet (Bit 15).

python manage.py cash_in 0241234567 200.00
"""

from django.core.management.base import BaseCommand, CommandError

from customers.models import Customer
from customers.services import InvalidInput, normalise_phone, parse_amount
from ledger.models import Account, AccountKind
from ledger.services import Line, post_entry
from notifications.handlers import money


class Command(BaseCommand):
    help = "Credit a customer's wallet from the agent network (cash in)."

    def add_arguments(self, parser):
        parser.add_argument("phone")
        parser.add_argument("amount", help="in GHS, e.g. 200 or 12.50")

    def handle(self, *args, phone, amount, **opts):
        try:
            customer = Customer.objects.get(user__username=normalise_phone(phone))
            pesewas = parse_amount(amount)
        except (InvalidInput, Customer.DoesNotExist) as error:
            raise CommandError(str(error) or "No customer with that phone number.") from error
        Account.objects.get_or_create(
            code="settlement:agent-network",
            defaults={"name": "Agent network", "kind": AccountKind.SETTLEMENT},
        )
        post_entry(
            f"Cash in at agent for {customer.phone}",
            [Line("settlement:agent-network", -pesewas), Line(customer.wallet.code, pesewas)],
        )
        customer.wallet.refresh_from_db()
        self.stdout.write(
            f"Credited {money(pesewas, 'GHS')}. Balance: {money(customer.wallet.balance, 'GHS')}."
        )
