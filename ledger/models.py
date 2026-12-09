"""The ledger's data model: accounts, journal entries and postings.

See docs/notes/bit-02-data-model.md for the reasoning. In short:

- An Account holds money in one currency (customer wallet, settlement, fees).
- A JournalEntry is one business event ("Ama pays Kofi").
- A Posting is one line of an entry: an account and a signed amount in pesewas.

The postings of an entry must sum to zero. That rule, and the rule that
entries and postings are never changed, are enforced by PostgreSQL itself
(migration 0002), not only by Python code.
"""

from django.db import models
from django.db.models import Q


class AccountKind(models.TextChoices):
    # A customer's mobile-money wallet. Its balance must never go negative.
    CUSTOMER_WALLET = "customer_wallet", "Customer wallet"
    # Money held with an outside party (agent network, bank, other provider).
    # May go negative: it mirrors money that entered our system from outside.
    SETTLEMENT = "settlement", "Settlement"
    # The operator's income from fees.
    FEE_REVENUE = "fee_revenue", "Fee revenue"
    # Money in flight: taken from the sender, not yet delivered (Bit 6).
    # Its balance must always equal the total of all reserved transfers.
    SUSPENSE = "suspense", "Suspense"


class Account(models.Model):
    code = models.CharField(
        max_length=64,
        unique=True,
        help_text="Stable, human-readable identifier, e.g. 'wallet:ama'.",
    )
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=32, choices=AccountKind.choices)
    currency = models.CharField(max_length=3, default="GHS", help_text="ISO 4217 code.")
    # Cached sum of this account's postings, in pesewas (Bit 4, ADR-0006).
    # Maintained only by a database trigger when postings are inserted;
    # any other attempt to change it is refused by PostgreSQL.
    balance = models.BigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # INV-3, enforced by the database: a customer wallet is never negative.
            models.CheckConstraint(
                condition=~Q(kind=AccountKind.CUSTOMER_WALLET) | Q(balance__gte=0),
                name="wallet_balance_non_negative",
            ),
            # The database rejects unknown kinds even if code bypasses Django's validation.
            models.CheckConstraint(
                condition=Q(kind__in=AccountKind.values),
                name="account_kind_valid",
            ),
            models.CheckConstraint(
                condition=Q(currency__regex=r"^[A-Z]{3}$"),
                name="account_currency_iso4217_format",
            ),
        ]

    def save(self, *args, **kwargs):
        # Django's save() normally writes every column. For an existing account
        # that would write back a possibly stale in-memory balance, which the
        # database refuses. So updates write every field except the balance.
        if not self._state.adding and kwargs.get("update_fields") is None:
            kwargs["update_fields"] = [
                f.name
                for f in self._meta.concrete_fields
                if not f.primary_key and f.name != "balance"
            ]
        super().save(*args, **kwargs)

    @property
    def may_go_negative(self) -> bool:
        """INV-3: only customer wallets are forbidden from going negative."""
        return self.kind != AccountKind.CUSTOMER_WALLET

    def __str__(self) -> str:
        return f"{self.code} ({self.currency})"


class JournalEntry(models.Model):
    description = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "journal entries"

    def __str__(self) -> str:
        return f"Entry #{self.pk}: {self.description}"


class Posting(models.Model):
    # PROTECT: an entry or account that has postings can never be deleted,
    # because that would erase history (INV-4).
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="postings")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="postings")
    # Signed amount in pesewas (ADR-0002): negative takes money out of the
    # account, positive puts money in. BIGINT holds up to about 9.2 * 10**18.
    amount = models.BigIntegerField()

    class Meta:
        constraints = [
            # A zero posting is meaningless and usually signals a bug.
            models.CheckConstraint(condition=~Q(amount=0), name="posting_amount_nonzero"),
        ]

    def __str__(self) -> str:
        return f"{self.account.code} {self.amount:+d}"
