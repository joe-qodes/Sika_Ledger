"""Customers of the web app, and the wallets they own (Bit 15, ADR-0018).

Until Bit 15 nothing tied a wallet to a person: any API client could debit
any wallet it named (threat model R1). A customer signs in, and can only
ever move money out of the one wallet linked here.
"""

from django.conf import settings
from django.db import models

from ledger.models import Account
from transfers.models import Transfer


class Customer(models.Model):
    # The phone number is the user's username: that's how customers sign in.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        primary_key=True,
        related_name="customer",
    )
    wallet = models.OneToOneField(Account, on_delete=models.PROTECT, related_name="owner")
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def phone(self) -> str:
        return self.user.username

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.phone})"


class CustomerRequest(models.Model):
    """One submitted form = one transfer, however many times it is submitted.

    The web version of an idempotency key: each form carries a random token.
    A double click, a refresh or a retry after a timeout finds the transfer
    the first submission created, instead of sending the money again.
    """

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT)
    token = models.UUIDField()
    transfer = models.OneToOneField(Transfer, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["customer", "token"], name="one_transfer_per_form")
        ]
