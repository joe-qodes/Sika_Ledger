"""Payouts: the provider side of a transfer to another wallet operator or bank (Bit 9).

A payout transfer is an ordinary Transfer whose destination is the provider's
settlement account in OUR ledger. The Payout row holds what our ledger
doesn't: who to credit at the provider, and what we know about that credit.

    PENDING ──send──► ACCEPTED   (final)  -> transfer COMPLETED
       ▲    └──────► REJECTED   (final)  -> transfer REVERSED
       │    └──────► UNKNOWN ──status check──► ACCEPTED / REJECTED
       │                 │       └─ provider has no record ─► PENDING (send again)
       │                 └── unresolved too long ──► NEEDS_REVIEW (a human decides)

The golden rule (ADR-0009): only a definite "no" leads to a reversal.
UNKNOWN never does, however long it lasts.
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone


class PayoutStatus(models.TextChoices):
    PENDING = "pending", "Pending"  # no answer recorded yet: may not even have been sent
    UNKNOWN = "unknown", "Unknown"  # sent, but we can't tell whether it was credited
    ACCEPTED = "accepted", "Accepted"  # the provider credited the customer
    REJECTED = "rejected", "Rejected"  # the provider definitely did not
    NEEDS_REVIEW = "needs_review", "Needs review"  # unresolved too long: a person must decide


FINAL_PAYOUT_STATUSES = {PayoutStatus.ACCEPTED, PayoutStatus.REJECTED}


class Payout(models.Model):
    transfer = models.OneToOneField(
        "transfers.Transfer", primary_key=True, on_delete=models.PROTECT, related_name="payout"
    )
    provider = models.CharField(max_length=50)
    account_number = models.CharField(max_length=30)
    status = models.CharField(
        max_length=16, choices=PayoutStatus.choices, default=PayoutStatus.PENDING
    )
    sends = models.PositiveIntegerField(default=0)  # answers recorded from send_credit
    checks = models.PositiveIntegerField(default=0)  # answers recorded from status checks
    last_reason = models.CharField(max_length=100, blank=True)
    provider_reference = models.CharField(max_length=100, blank=True)
    # When the recovery job should next look at this payout.
    next_action_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=PayoutStatus.values), name="payout_status_valid"
            ),
        ]
        indexes = [models.Index(fields=["status", "next_action_at"])]

    @property
    def is_decided(self) -> bool:
        return self.status in FINAL_PAYOUT_STATUSES

    def __str__(self):
        return f"Payout {self.transfer_id} to {self.provider}:{self.account_number} {self.status}"
