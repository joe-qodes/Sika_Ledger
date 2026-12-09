"""Create demo accounts and a few entries so the ledger can be explored in the admin.

Usage:  python manage.py seed_demo
Safe to run more than once: accounts are reused, and entries are only added
when the ledger is empty.
"""

from django.core.management.base import BaseCommand

from ledger.models import Account, AccountKind, JournalEntry
from ledger.services import InsufficientFunds, Line, get_balance, post_entry

DEMO_ACCOUNTS = [
    ("wallet:ama", "Ama Mensah", AccountKind.CUSTOMER_WALLET),
    ("wallet:kofi", "Kofi Boateng", AccountKind.CUSTOMER_WALLET),
    ("wallet:abena", "Abena Owusu", AccountKind.CUSTOMER_WALLET),
    ("settlement:agent-network", "Agent network", AccountKind.SETTLEMENT),
    ("fees:transfer", "Transfer fees", AccountKind.FEE_REVENUE),
]


class Command(BaseCommand):
    help = "Create demo accounts and entries."

    def handle(self, *args, **options):
        for code, name, kind in DEMO_ACCOUNTS:
            Account.objects.get_or_create(code=code, defaults={"name": name, "kind": kind})

        if JournalEntry.objects.exists():
            self.stdout.write("Ledger already has entries; only accounts were checked.")
        else:
            post_entry(
                "Ama cashes in GHS 200.00",
                [Line("settlement:agent-network", -20_000), Line("wallet:ama", 20_000)],
            )
            post_entry(
                "Ama pays Kofi GHS 50.00 (fee GHS 1.00)",
                [
                    Line("wallet:ama", -5_100),
                    Line("wallet:kofi", 5_000),
                    Line("fees:transfer", 100),
                ],
            )
            post_entry(
                "Kofi pays Abena GHS 20.00",
                [Line("wallet:kofi", -2_000), Line("wallet:abena", 2_000)],
            )
            try:
                post_entry(
                    "Abena tries to send GHS 100.00",
                    [Line("wallet:abena", -10_000), Line("wallet:ama", 10_000)],
                )
            except InsufficientFunds as error:
                self.stdout.write(self.style.WARNING(f"Refused as expected: {error}"))

        self.stdout.write("\nBalances:")
        for account in Account.objects.order_by("code"):
            pesewas = get_balance(account)
            self.stdout.write(f"  {account.code:<28} GHS {pesewas / 100:>10,.2f}")
