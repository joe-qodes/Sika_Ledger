"""Payout transfers: sending money to another provider (Bit 9, ADR-0011).

The life of a payout transfer:

  1. API: create the Transfer + Payout, reserve the money      (one request, fast)
  2. Payout worker: on the `transfer.reserved` event, send the credit to the provider
  3. Record the answer, then finish the transfer:
        ACCEPTED -> complete      REJECTED -> reverse      UNKNOWN -> wait
  4. Recovery job: finish anything a crash, a lost event or an UNKNOWN left
     behind: status checks, re-sends, and finally "needs review".

Every function here is safe to run twice, or at the same time as another
worker. Three things make that true:
  - the provider credits each reference (our transfer id) at most once;
  - a decided payout (ACCEPTED/REJECTED) never changes (a DB trigger guards it);
  - complete() and reverse() are idempotent (Bit 6).

No database lock is held while the provider is being called.
"""

from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ledger.models import Account, AccountKind
from ledger.services import LedgerError
from security import audit
from transfers.models import Transfer, TransferState
from transfers.services import complete, create_transfer, process_internal_transfer, reserve
from transfers.services import reverse as reverse_transfer

from .client import CreditResult, Outcome, ProviderClient
from .models import FINAL_PAYOUT_STATUSES, Payout, PayoutStatus

# Status checks back off: 30 s, 1 min, 2 min, ... at most every 30 minutes.
CHECK_DELAY_BASE = timedelta(seconds=30)
CHECK_DELAY_CAP = timedelta(minutes=30)
# Unresolved for longer than this: stop guessing, ask a human.
REVIEW_AFTER = timedelta(hours=24)


class UnknownProvider(LedgerError):
    pass


def settlement_code(provider: str) -> str:
    return f"settlement:{provider}"


def get_client(provider: str) -> ProviderClient:
    config = settings.PROVIDERS[provider]
    return ProviderClient(config["base_url"], **settings.PAYOUT_CLIENT_OPTIONS)


# --- 1. Creating ----------------------------------------------------------------


def create_payout_transfer(
    *,
    source: str,
    provider: str,
    account_number: str,
    amount: int,
    currency: str,
    description: str = "",
    created_by=None,
) -> Transfer:
    """Record a transfer to a customer of another provider. Runs in the caller's transaction."""
    if provider not in settings.PROVIDERS:
        raise UnknownProvider(f"unknown provider: {provider}")
    settlement, _ = Account.objects.get_or_create(
        code=settlement_code(provider),
        defaults={
            "name": f"Settlement with {provider}",
            "kind": AccountKind.SETTLEMENT,
            "currency": settings.PROVIDERS[provider]["currency"],
        },
    )
    transfer = create_transfer(
        source=source,
        destination=settlement.code,
        amount=amount,
        currency=currency,
        description=description or f"Payout to {provider} {account_number}",
        created_by=created_by,
    )
    Payout.objects.create(transfer=transfer, provider=provider, account_number=account_number)
    return transfer


def advance_transfer(transfer_id) -> Transfer:
    """Move any transfer as far as it can go WITHOUT calling a provider.

    Internal transfers finish right away. Payouts stop at RESERVED; the
    payout worker takes over from the `transfer.reserved` event.
    """
    if Payout.objects.filter(pk=transfer_id).exists():
        return reserve(transfer_id)
    return process_internal_transfer(transfer_id)


# --- 2-3. Sending, recording, finishing ---------------------------------------------


def dispatch(transfer_id, client: ProviderClient | None = None) -> Payout:
    """Send the credit for a reserved payout and act on the answer.

    Safe to repeat: a decided payout is only finished, never re-sent; a
    re-send of an undecided one is harmless because the provider deduplicates.
    """
    payout = Payout.objects.select_related("transfer__source").get(pk=transfer_id)
    if payout.is_decided:
        return finish(payout)
    if payout.status == PayoutStatus.NEEDS_REVIEW:
        return payout  # a person is deciding; workers keep out
    if payout.transfer.state != TransferState.RESERVED:
        return payout  # not reserved yet, or refused (FAILED): nothing to send

    client = client or get_client(payout.provider)
    result = client.send_credit(
        reference=str(payout.transfer_id),  # the same reference on every attempt, forever
        account_number=payout.account_number,
        amount=payout.transfer.amount,
        currency=payout.transfer.currency,
    )
    return finish(record_result(transfer_id, result, kind="send"))


def record_result(transfer_id, result: CreditResult, *, kind: str) -> Payout:
    """Save what the provider told us. kind is "send" or "check".

    A decided payout is never overwritten: if two workers race, the first
    definite answer wins, and the provider guarantees they agree anyway.
    """
    with transaction.atomic(durable=True):
        payout = Payout.objects.select_for_update().get(pk=transfer_id)
        if payout.is_decided:
            return payout
        if kind == "send":
            payout.sends += 1
        else:
            payout.checks += 1

        match result.outcome:
            case Outcome.ACCEPTED:
                payout.status = PayoutStatus.ACCEPTED
                payout.provider_reference = result.provider_reference or ""
                payout.last_reason = ""
            case Outcome.REJECTED:
                payout.status = PayoutStatus.REJECTED
                payout.last_reason = result.reason or "rejected"
            case Outcome.NOT_FOUND:
                # The provider never received it, so sending again is safe.
                payout.status = PayoutStatus.PENDING
                payout.last_reason = "not_found_at_provider"
                payout.next_action_at = timezone.now()
            case _:  # UNKNOWN
                payout.status = PayoutStatus.UNKNOWN
                payout.last_reason = result.reason or "unknown"
                payout.next_action_at = timezone.now() + _check_delay(payout.checks)
        payout.save()
        return payout


def finish(payout: Payout) -> Payout:
    """Make the transfer agree with a decided payout. Idempotent."""
    if payout.status == PayoutStatus.ACCEPTED:
        complete(payout.transfer_id)
    elif payout.status == PayoutStatus.REJECTED:
        reverse_transfer(payout.transfer_id, reason=f"provider_rejected:{payout.last_reason}"[:64])
    return payout


def check(transfer_id, client: ProviderClient | None = None) -> Payout:
    """Ask the provider what happened to an UNKNOWN payout, and act on the answer."""
    payout = Payout.objects.get(pk=transfer_id)
    client = client or get_client(payout.provider)
    return finish(record_result(transfer_id, client.check_credit(str(transfer_id)), kind="check"))


def _check_delay(checks_so_far: int) -> timedelta:
    return min(CHECK_DELAY_CAP, CHECK_DELAY_BASE * 2**checks_so_far)


# --- 4. Recovery: INV-6, every transfer eventually reaches a final state -------------


def recover(*, now=None, stale_after=timedelta(seconds=30), client_factory=get_client) -> Counter:
    """Find transfers that something left unfinished, and push each one forward.

    stale_after: leave recent transfers alone; the normal path may still be
    working on them. Returns a count of what was done.
    """
    now = now or timezone.now()
    stale = now - stale_after
    done = Counter()

    # a) Created, never reserved (crashed before step 1 finished).
    for transfer_id in Transfer.objects.filter(
        state=TransferState.INITIATED, updated_at__lt=stale
    ).values_list("id", flat=True):
        advance_transfer(transfer_id)
        done["resumed_initiated"] += 1

    # b) Internal transfers reserved but never completed.
    for transfer_id in Transfer.objects.filter(
        state=TransferState.RESERVED, updated_at__lt=stale, payout__isnull=True
    ).values_list("id", flat=True):
        complete(transfer_id)
        done["completed_internal"] += 1

    # c) Payouts decided, but the transfer wasn't finished (crash after recording).
    for payout in Payout.objects.filter(
        status__in=FINAL_PAYOUT_STATUSES, transfer__state=TransferState.RESERVED
    ):
        finish(payout)
        done["finished_decided"] += 1

    undecided = Payout.objects.filter(
        transfer__state=TransferState.RESERVED, next_action_at__lte=now, created_at__lt=stale
    )

    # d) Unresolved for too long: stop, and let a person decide. NEVER reverse a guess.
    too_old = undecided.filter(
        status__in=[PayoutStatus.PENDING, PayoutStatus.UNKNOWN], created_at__lt=now - REVIEW_AFTER
    )
    for payout_id in list(too_old.values_list("pk", flat=True)):
        moved = Payout.objects.filter(
            pk=payout_id, status__in=[PayoutStatus.PENDING, PayoutStatus.UNKNOWN]
        ).update(status=PayoutStatus.NEEDS_REVIEW, updated_at=now)
        if moved:
            done["needs_review"] += 1
            audit.record(
                "payout.needs_review", actor="recovery-job", target=f"transfer:{payout_id}"
            )

    # e) Sent, outcome unknown: ask the provider. (Before f, so a "not found" is re-sent
    #    in this same pass.)
    for payout in undecided.filter(status=PayoutStatus.UNKNOWN):
        check(payout.pk, client_factory(payout.provider))
        done["checked"] += 1

    # f) Never answered (event lost, worker crashed, or "not found" at the provider): send.
    for payout in undecided.filter(status=PayoutStatus.PENDING):
        dispatch(payout.pk, client_factory(payout.provider))
        done["sent"] += 1

    return done


def find_unfinished(older_than=timedelta(minutes=5)) -> list[Transfer]:
    """INV-6 check: transfers still not final after a reasonable time."""
    return list(
        Transfer.objects.filter(
            state__in=[TransferState.INITIATED, TransferState.RESERVED],
            created_at__lt=timezone.now() - older_than,
        )
    )


# --- The payout worker's event handler ----------------------------------------------


def handle_payout_event(event: dict) -> None:
    """On `transfer.reserved` for a payout, send it. Every other event is ignored."""
    if event["type"] == "transfer.reserved" and event["data"].get("payout"):
        dispatch(event["data"]["transfer_id"])
