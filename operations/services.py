"""What the operations dashboard reads and does (Bit 16). Views only call these.

Reading: the same snapshot as Prometheus, the queues that need a person, search,
and everything about one transfer in one place.

Acting: only two things, both safe to repeat:
  - ask a provider again about an UNKNOWN / needs-review payout (never a guess:
    the provider's answer decides, exactly as the recovery job would);
  - give a failed webhook delivery one more attempt.
There is deliberately no "mark as paid" or "refund" button: deciding a payout
without the provider's answer is the mistake Bit 9 measured at 20% loss.
"""

import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from customers.models import Customer
from customers.services import InvalidInput, normalise_phone
from ledger.models import Account, JournalEntry
from ledger.services import get_total_of_all_balances
from messaging.models import OutboxMessage
from notifications.models import Notification
from observability.snapshot import snapshot
from providers import payouts
from providers.models import Payout, PayoutStatus
from reconciliation.models import CRITICAL_KINDS, Break, ReconciliationRun
from security import audit
from transfers.models import Transfer, TransferEvent
from transfers.services import find_suspense_mismatch
from webhooks.models import DeliveryStatus, WebhookDelivery

OUTBOX_LAG_LIMIT = 60  # seconds; the same threshold as the OutboxRelayStuck alert
CHECKABLE = {PayoutStatus.UNKNOWN, PayoutStatus.NEEDS_REVIEW}


class NotAllowed(Exception):
    """The action doesn't apply to this record (in its current state)."""


# --- Reading ---------------------------------------------------------------------------------


def overview() -> dict:
    now = snapshot()
    mismatch = find_suspense_mismatch()
    return {
        **now,
        "ledger_total": get_total_of_all_balances(),  # INV-2: must be 0
        "suspense_matches": mismatch is None,  # INV-7
        "outbox_stuck": now["outbox_lag_seconds"] > OUTBOX_LAG_LIMIT,
        "attention_count": sum(len(items) for items in needs_attention().values()),
    }


def needs_attention() -> dict:
    """Every queue that needs a person. Empty lists mean nothing to do."""
    # The latest run per provider: older runs' breaks were either fixed or are repeated there.
    latest_runs = ReconciliationRun.objects.values("provider").annotate(latest=Max("id"))
    return {
        "needs_review": list(
            Payout.objects.filter(status=PayoutStatus.NEEDS_REVIEW)
            .select_related("transfer")
            .order_by("created_at")
        ),
        "unknown": list(
            Payout.objects.filter(
                status=PayoutStatus.UNKNOWN, created_at__lt=timezone.now() - timedelta(hours=1)
            )
            .select_related("transfer")
            .order_by("created_at")
        ),
        "stuck": payouts.find_unfinished(),
        "failed_webhooks": list(
            WebhookDelivery.objects.filter(status=DeliveryStatus.FAILED)
            .select_related("endpoint")
            .order_by("-created_at")[:50]
        ),
        "breaks": list(
            Break.objects.filter(
                run_id__in=latest_runs.values("latest"), kind__in=CRITICAL_KINDS
            ).select_related("run")
        ),
    }


def search(query: str, *, staff) -> tuple[str, list[Transfer]]:
    """Find transfers by transfer id, request id, phone number or account code."""
    query = query.strip()
    if not query:
        return "", []
    # Who looked up whose money is itself worth recording.
    audit.record("ops.searched", actor=staff.username, details={"query": query[:100]})
    found = Transfer.objects.none()
    kind = "nothing matched"
    try:
        found = Transfer.objects.filter(pk=uuid.UUID(query))
        kind = "transfer id"
    except ValueError:
        pass
    if not found.exists():
        # A request id (Bit 13): find the transfers whose events carry it.
        keys = OutboxMessage.objects.filter(payload__request_id=query).values_list("key", flat=True)
        if keys:
            found, kind = Transfer.objects.filter(pk__in=set(keys)), "request id"
    if not found.exists():
        account = _account_for(query)
        if account:
            found = Transfer.objects.filter(Q(source=account) | Q(destination=account))
            kind = f"account {account.code}"
    return kind, list(found.select_related("source", "destination").order_by("-created_at")[:50])


def _account_for(query: str) -> Account | None:
    if ":" in query:
        return Account.objects.filter(code=query).first()
    try:
        phone = normalise_phone(query)
    except InvalidInput:
        return None
    customer = Customer.objects.select_related("wallet").filter(user__username=phone).first()
    return customer.wallet if customer else None


def transfer_story(transfer_id, *, staff) -> dict | None:
    """Everything about one transfer, in one place: the first page in any investigation."""
    transfer = (
        Transfer.objects.select_related("source", "destination").filter(pk=transfer_id).first()
    )
    if transfer is None:
        return None
    audit.record("ops.transfer_viewed", actor=staff.username, target=str(transfer.id))
    events = list(OutboxMessage.objects.filter(key=str(transfer.id)).order_by("created_at"))
    entry_ids = [transfer.reserve_entry_id, transfer.settle_entry_id, transfer.reverse_entry_id]
    return {
        "transfer": transfer,
        "history": TransferEvent.objects.filter(transfer=transfer).order_by("id"),
        "entries": JournalEntry.objects.filter(pk__in=[i for i in entry_ids if i])
        .prefetch_related("postings__account")
        .order_by("id"),
        "payout": Payout.objects.filter(pk=transfer.pk).first(),
        "events": events,
        "request_ids": sorted({e.payload.get("request_id") for e in events} - {None}),
        "deliveries": WebhookDelivery.objects.filter(
            event_id__in=[e.event_id for e in events]
        ).select_related("endpoint"),
        "notifications": Notification.objects.filter(transfer_id=transfer.id).order_by(
            "created_at"
        ),
        "owner": Customer.objects.select_related("user").filter(wallet=transfer.source).first(),
    }


# --- Acting (operators only; every action is audited) -----------------------------------------


def check_payout_now(transfer_id, *, staff) -> Payout:
    payout = Payout.objects.filter(pk=transfer_id).first()
    if payout is None or payout.status not in CHECKABLE:
        raise NotAllowed("Only UNKNOWN or needs-review payouts can be checked.")
    before = payout.status
    payout = payouts.check(transfer_id)  # the provider's answer decides; nothing is guessed
    audit.record(
        "ops.payout_checked",
        actor=staff.username,
        target=str(transfer_id),
        details={"before": before, "after": payout.status, "reason": payout.last_reason},
    )
    return payout


def retry_webhook(delivery_id, *, staff) -> WebhookDelivery:
    with transaction.atomic():
        delivery = WebhookDelivery.objects.select_for_update().filter(pk=delivery_id).first()
        if delivery is None or delivery.status != DeliveryStatus.FAILED:
            raise NotAllowed("Only failed deliveries can be retried.")
        delivery.status = DeliveryStatus.PENDING
        delivery.next_attempt_at = timezone.now()  # the sender picks it up on its next pass
        delivery.save(update_fields=["status", "next_attempt_at"])
        audit.record(
            "ops.webhook_retried",
            actor=staff.username,
            target=str(delivery.pk),
            details={"endpoint": delivery.endpoint_id, "attempts_so_far": delivery.attempts},
        )
    return delivery


def audit_trail(limit: int = 100):
    from security.models import AuditEvent

    return AuditEvent.objects.order_by("-id")[:limit]
