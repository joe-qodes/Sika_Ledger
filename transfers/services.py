"""Transfer life cycle: create, reserve, complete, reverse (Bit 6, ADR-0008).

Each step is its own committed transaction (a "recovery point"). If the
process crashes between steps, the transfer is left in a well-defined state,
and calling the next step again simply carries on from there.

Every transition is idempotent: asking for a step that has already happened
returns the transfer unchanged instead of doing it twice. That makes it safe
for a retry, or a recovery job (Bit 9), to call the same step again.

Lock order, always: the transfer row first, then account rows (inside
record_entry, in id order). The same order everywhere prevents deadlocks.
"""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ledger.models import Account, AccountKind
from ledger.services import (
    CurrencyMismatch,
    InsufficientFunds,
    Line,
    UnknownAccount,
    record_entry,
)
from messaging.outbox import publish_event
from security.audit import record as audit

from .models import Transfer, TransferEvent, TransferState

# Money in flight is held in one of several suspense accounts ("shards").
# With ONE account, every transfer queued for the same row lock: the Bit 13
# load test plateaued at ~32 transfers/s with 100% of lock waits on that row.
# A transfer's shard comes from its id, so traffic spreads evenly.
SUSPENSE_PREFIX = "suspense:transfers"
SUSPENSE_SHARDS = 16


class InvalidTransition(Exception):
    """The requested step isn't possible from the transfer's current state."""


class VelocityLimitExceeded(Exception):
    """The source wallet has sent too much, or too often, recently (FR-11, ADR-0017)."""

    def __init__(self, rule: str):
        super().__init__(rule)
        self.rule = rule


def suspense_code_for(transfer) -> str:
    return f"{SUSPENSE_PREFIX}:{transfer.id.int % SUSPENSE_SHARDS:02d}"


def ensure_suspense_account(code: str) -> Account:
    account, _ = Account.objects.get_or_create(
        code=code, defaults={"name": "Transfers in flight", "kind": AccountKind.SUSPENSE}
    )
    return account


def suspense_accounts():
    """Every suspense account: the shards, plus the single pre-Bit-13 account if present."""
    return Account.objects.filter(code__startswith=SUSPENSE_PREFIX, kind=AccountKind.SUSPENSE)


def suspense_balance() -> int:
    return sum(account.balance for account in suspense_accounts())


def _reserved_in(transfer) -> str:
    """The suspense account this transfer's money went into, read from the ledger itself.

    Not recomputed from the id: if SUSPENSE_SHARDS ever changes, or the transfer
    was reserved before sharding existed, the money is still where the entry says.
    """
    return transfer.reserve_entry.postings.get(account__kind=AccountKind.SUSPENSE).account.code


# --- Step 0: create ---------------------------------------------------------


def create_transfer(
    *,
    source: str,
    destination: str,
    amount: int,
    currency: str,
    description: str = "",
    created_by=None,
) -> Transfer:
    """Record the intention to pay (state INITIATED). No money moves yet.

    Runs inside the caller's transaction, so the API can commit it together
    with the idempotency record.
    """
    accounts = {a.code: a for a in Account.objects.filter(code__in=[source, destination])}
    missing = sorted({source, destination} - accounts.keys())
    if missing:
        raise UnknownAccount(f"unknown account(s): {', '.join(missing)}")
    for account in accounts.values():
        if account.currency != currency:
            raise CurrencyMismatch(
                f"request is in {currency}, but {account.code} uses {account.currency}"
            )

    transfer = Transfer.objects.create(
        created_by=created_by,
        source=accounts[source],
        destination=accounts[destination],
        amount=amount,
        currency=currency,
        description=description or f"Transfer {source} -> {destination}",
    )
    _record_history(transfer, from_state=None)
    return transfer


# --- Steps 1-3: transitions ---------------------------------------------------


def reserve(transfer_id) -> Transfer:
    """INITIATED -> RESERVED (money moves into suspense), or -> FAILED if refused."""
    with transaction.atomic(durable=True):
        transfer = _lock(transfer_id)
        if transfer.state != TransferState.INITIATED:
            return transfer  # already reserved (or further): nothing to do

        suspense = ensure_suspense_account(suspense_code_for(transfer))
        try:
            with transaction.atomic():  # savepoint: a refusal undoes only this block
                entry = record_entry(
                    f"Reserve transfer {transfer.id}",
                    [
                        Line(transfer.source.code, -transfer.amount),
                        Line(suspense.code, transfer.amount),
                    ],
                )
                # AFTER record_entry, on purpose: it has locked the source wallet's row,
                # so a simultaneous transfer from the same wallet waits here until we
                # commit, then counts this one too. Checking first would be a race.
                _check_velocity(transfer)
        except InsufficientFunds:
            _move(transfer, TransferState.FAILED, reason="insufficient_funds")
            return transfer
        except VelocityLimitExceeded as error:
            _move(transfer, TransferState.FAILED, reason="velocity_limit")
            audit(
                "transfer.velocity_blocked",
                actor="ledger",
                target=transfer.source.code,
                details={
                    "rule": error.rule,
                    "transfer": str(transfer.id),
                    "amount": transfer.amount,
                },
            )
            return transfer

        transfer.reserve_entry = entry
        _move(transfer, TransferState.RESERVED)
        return transfer


def _check_velocity(transfer) -> None:
    """Velocity rules: limit how much and how often a customer wallet can send.

    They cap the damage from a stolen phone or API key: even with the PIN, a
    thief can't empty a wallet in one burst. Only customer wallets are limited.
    Reversed and failed transfers don't count: no money left.
    """
    if transfer.source.kind != AccountKind.CUSTOMER_WALLET:
        return
    limits = settings.VELOCITY_LIMITS
    now = timezone.now()
    recent = Transfer.objects.filter(
        source=transfer.source,
        state__in=[TransferState.RESERVED, TransferState.COMPLETED],
        created_at__gte=now - timedelta(hours=24),
    ).exclude(pk=transfer.pk)

    sent_today = recent.aggregate(total=Sum("amount"))["total"] or 0
    if sent_today + transfer.amount > limits["daily_amount"]:
        raise VelocityLimitExceeded("daily_amount")
    if recent.filter(created_at__gte=now - timedelta(hours=1)).count() + 1 > limits["hourly_count"]:
        raise VelocityLimitExceeded("hourly_count")


def complete(transfer_id) -> Transfer:
    """RESERVED -> COMPLETED: deliver the money from suspense to the destination."""
    with transaction.atomic(durable=True):
        transfer = _lock(transfer_id)
        if transfer.state == TransferState.COMPLETED:
            return transfer
        _require_state(transfer, TransferState.RESERVED, "complete")

        transfer.settle_entry = record_entry(
            f"Settle transfer {transfer.id}",
            [
                Line(_reserved_in(transfer), -transfer.amount),
                Line(transfer.destination.code, transfer.amount),
            ],
        )
        _move(transfer, TransferState.COMPLETED)
        return transfer


def reverse(transfer_id, reason: str) -> Transfer:
    """RESERVED -> REVERSED: return the money from suspense to the sender."""
    with transaction.atomic(durable=True):
        transfer = _lock(transfer_id)
        if transfer.state == TransferState.REVERSED:
            return transfer
        _require_state(transfer, TransferState.RESERVED, "reverse")

        transfer.reverse_entry = record_entry(
            f"Reverse transfer {transfer.id} ({reason})",
            [
                Line(_reserved_in(transfer), -transfer.amount),
                Line(transfer.source.code, transfer.amount),
            ],
        )
        _move(transfer, TransferState.REVERSED, reason=reason)
        return transfer


def process_internal_transfer(transfer_id) -> Transfer:
    """Drive a transfer between two of our own accounts as far as it can go.

    Safe to call any number of times, from any state: each step is skipped if
    already done. This is what lets a retry resume a half-finished transfer.
    """
    transfer = reserve(transfer_id)
    if transfer.state == TransferState.RESERVED:
        transfer = complete(transfer_id)
    return transfer


# --- Checks ----------------------------------------------------------------


def find_suspense_mismatch() -> tuple[int, int] | None:
    """INV-7: total of all suspense accounts == total of RESERVED transfers. None if they agree."""
    from django.db.models import Sum

    in_suspense = suspense_balance()
    in_flight = (
        Transfer.objects.filter(state=TransferState.RESERVED).aggregate(total=Sum("amount"))[
            "total"
        ]
        or 0
    )
    return None if in_suspense == in_flight else (in_suspense, in_flight)


# --- Internals ----------------------------------------------------------------


def _lock(transfer_id) -> Transfer:
    # FOR UPDATE: two workers can't advance the same transfer at the same time.
    # of=("self",) locks only the transfer row here; accounts are locked later, in id order.
    return (
        Transfer.objects.select_for_update(of=("self",))
        .select_related("source", "destination")
        .get(pk=transfer_id)
    )


def _require_state(transfer: Transfer, expected: str, action: str) -> None:
    if transfer.state != expected:
        raise InvalidTransition(f"cannot {action} a transfer that is {transfer.state}")


def _move(transfer: Transfer, new_state: str, reason: str = "") -> None:
    old_state = transfer.state
    transfer.state = new_state
    transfer.failure_reason = reason if new_state == TransferState.FAILED else ""
    transfer.save()
    _record_history(transfer, from_state=old_state, reason=reason)


def _record_history(transfer: Transfer, from_state: str | None, reason: str = "") -> None:
    """Record a state change twice, in the same transaction as the change itself:

    - TransferEvent: our own permanent audit history;
    - an outbox message: the announcement other services receive (Bit 8).
    """
    TransferEvent.objects.create(
        transfer=transfer, from_state=from_state, to_state=transfer.state, reason=reason
    )
    publish_event(
        topic=settings.TRANSFER_EVENTS_TOPIC,
        key=str(transfer.id),  # one transfer's events share a partition, so stay in order
        event_type=f"transfer.{transfer.state}",
        data={
            "transfer_id": str(transfer.id),
            "state": transfer.state,
            "from_state": from_state,
            "reason": reason,
            "source": transfer.source.code,
            "destination": transfer.destination.code,
            "amount": transfer.amount,
            "currency": transfer.currency,
            "payout": _payout_details(transfer),
        },
    )


def _payout_details(transfer: Transfer) -> dict | None:
    """Who is paid at another provider, if this is a payout (Bit 9)."""
    payout = getattr(transfer, "payout", None)  # reverse one-to-one: None if absent
    return payout and {"provider": payout.provider, "account_number": payout.account_number}
