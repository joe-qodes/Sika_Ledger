"""Transfers: a payment with a life cycle (Bit 6, ADR-0008).

    INITIATED ──reserve──► RESERVED ──complete──► COMPLETED
        │                      │
        └──refused──► FAILED   └──reverse───► REVERSED

Every state matches a position of the money in the ledger:

| State     | Where the money is                                  |
|-----------|-----------------------------------------------------|
| INITIATED | still in the sender's account (nothing posted yet)  |
| RESERVED  | in the suspense account (taken, not yet delivered)  |
| COMPLETED | in the destination account                          |
| REVERSED  | back in the sender's account                        |
| FAILED    | still in the sender's account (reservation refused) |

PostgreSQL enforces the allowed transitions and this state/ledger agreement
(migration 0002), so no code can put a transfer in an impossible state.
"""

import uuid

from django.db import models
from django.db.models import Q

from ledger.models import Account, JournalEntry


class TransferState(models.TextChoices):
    INITIATED = "initiated", "Initiated"
    RESERVED = "reserved", "Reserved"
    COMPLETED = "completed", "Completed"
    REVERSED = "reversed", "Reversed"
    FAILED = "failed", "Failed"


TERMINAL_STATES = {TransferState.COMPLETED, TransferState.REVERSED, TransferState.FAILED}


class Transfer(models.Model):
    # A random UUID, not 1, 2, 3...: sequential ids would let anyone guess how
    # many transfers exist and probe other people's transfer ids.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey("api.ApiClient", null=True, on_delete=models.PROTECT)
    source = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="outgoing_transfers")
    destination = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name="incoming_transfers"
    )
    amount = models.BigIntegerField(help_text="Pesewas, always positive.")
    currency = models.CharField(max_length=3)
    description = models.CharField(max_length=200, blank=True)

    state = models.CharField(
        max_length=16, choices=TransferState.choices, default=TransferState.INITIATED
    )
    failure_reason = models.CharField(max_length=64, blank=True)

    # The ledger entries written at each step ("+" = no reverse accessor on JournalEntry).
    reserve_entry = models.OneToOneField(
        JournalEntry, null=True, on_delete=models.PROTECT, related_name="+"
    )
    settle_entry = models.OneToOneField(
        JournalEntry, null=True, on_delete=models.PROTECT, related_name="+"
    )
    reverse_entry = models.OneToOneField(
        JournalEntry, null=True, on_delete=models.PROTECT, related_name="+"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="transfer_amount_positive"),
            models.CheckConstraint(
                condition=~Q(source=models.F("destination")), name="transfer_distinct_accounts"
            ),
            models.CheckConstraint(
                condition=Q(state__in=TransferState.values), name="transfer_state_valid"
            ),
            # Each state must agree with the ledger entries written so far.
            models.CheckConstraint(
                name="transfer_state_matches_ledger",
                condition=(
                    Q(
                        state=TransferState.INITIATED,
                        reserve_entry__isnull=True,
                        settle_entry__isnull=True,
                        reverse_entry__isnull=True,
                    )
                    | Q(
                        state=TransferState.FAILED,
                        reserve_entry__isnull=True,
                        settle_entry__isnull=True,
                        reverse_entry__isnull=True,
                    )
                    | Q(
                        state=TransferState.RESERVED,
                        reserve_entry__isnull=False,
                        settle_entry__isnull=True,
                        reverse_entry__isnull=True,
                    )
                    | Q(
                        state=TransferState.COMPLETED,
                        reserve_entry__isnull=False,
                        settle_entry__isnull=False,
                        reverse_entry__isnull=True,
                    )
                    | Q(
                        state=TransferState.REVERSED,
                        reserve_entry__isnull=False,
                        settle_entry__isnull=True,
                        reverse_entry__isnull=False,
                    )
                ),
            ),
        ]
        indexes = [
            models.Index(fields=["state"]),
            # Velocity rules (Bit 14) ask "what did this wallet send recently?" on every reserve.
            models.Index(fields=["source", "created_at"], name="transfer_source_recent"),
        ]

    @property
    def is_final(self) -> bool:
        return self.state in TERMINAL_STATES

    def __str__(self) -> str:
        return f"Transfer {self.id} {self.source.code}->{self.destination.code} {self.state}"


class TransferEvent(models.Model):
    """Audit trail: one row per state change, never edited or deleted."""

    transfer = models.ForeignKey(Transfer, on_delete=models.PROTECT, related_name="events")
    from_state = models.CharField(max_length=16, null=True)
    to_state = models.CharField(max_length=16)
    reason = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.from_state} -> {self.to_state}"
