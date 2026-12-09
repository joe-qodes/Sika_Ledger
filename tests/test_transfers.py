"""Tests for the transfer state machine (transfers/services.py, transfers migration 0002)."""

from collections import Counter
from unittest import mock

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError

from ledger.models import JournalEntry
from ledger.services import CurrencyMismatch, UnknownAccount, get_balance
from tests.helpers import new_transfer, run_concurrently
from transfers import services
from transfers.models import Transfer, TransferEvent, TransferState
from transfers.services import (
    InvalidTransition,
    complete,
    create_transfer,
    find_suspense_mismatch,
    process_internal_transfer,
    reserve,
    reverse,
    suspense_balance,
)


def history(transfer):
    return [(e.from_state, e.to_state) for e in TransferEvent.objects.filter(transfer=transfer)]


def balances(accounts):
    found = {name: get_balance(a) for name, a in accounts.items() if name != "agents"}
    # Money in flight, summed over every suspense shard (Bit 13).
    return found | {"suspense": suspense_balance()}


# --- The happy paths ---------------------------------------------------------


@pytest.mark.django_db
def test_internal_transfer_goes_initiated_reserved_completed(ama_has_100):
    transfer = new_transfer()
    assert transfer.state == TransferState.INITIATED
    assert get_balance(ama_has_100["ama"]) == 10_000  # creating a transfer moves no money

    transfer = process_internal_transfer(transfer.id)

    assert transfer.state == TransferState.COMPLETED
    assert balances(ama_has_100) == {"ama": 7_000, "kofi": 3_000, "fees": 0, "suspense": 0}
    assert history(transfer) == [
        (None, "initiated"),
        ("initiated", "reserved"),
        ("reserved", "completed"),
    ]


@pytest.mark.django_db
def test_reserved_money_sits_in_suspense(ama_has_100):
    transfer = reserve(new_transfer().id)

    assert transfer.state == TransferState.RESERVED
    assert balances(ama_has_100) == {"ama": 7_000, "kofi": 0, "fees": 0, "suspense": 3_000}
    assert find_suspense_mismatch() is None  # INV-7: suspense == total reserved


@pytest.mark.django_db
def test_reverse_returns_the_money_to_the_sender(ama_has_100):
    transfer = reserve(new_transfer().id)
    transfer = reverse(transfer.id, reason="destination_rejected")

    assert transfer.state == TransferState.REVERSED
    assert balances(ama_has_100) == {"ama": 10_000, "kofi": 0, "fees": 0, "suspense": 0}
    assert history(transfer)[-1] == ("reserved", "reversed")
    assert TransferEvent.objects.filter(transfer=transfer).last().reason == "destination_rejected"


@pytest.mark.django_db
def test_insufficient_funds_fails_the_transfer_without_touching_the_ledger(ama_has_100):
    entries_before = JournalEntry.objects.count()
    transfer = process_internal_transfer(new_transfer(amount=10_001).id)

    assert transfer.state == TransferState.FAILED
    assert transfer.failure_reason == "insufficient_funds"
    assert JournalEntry.objects.count() == entries_before
    assert get_balance(ama_has_100["ama"]) == 10_000


# --- Creating: checked before anything is stored ---------------------------------


@pytest.mark.django_db
def test_create_refuses_unknown_accounts(ama_has_100):
    with pytest.raises(UnknownAccount, match="wallet:yaw"):
        new_transfer(destination="wallet:yaw")
    assert not Transfer.objects.exists()


@pytest.mark.django_db
def test_create_refuses_a_currency_the_accounts_dont_use(ama_has_100):
    with pytest.raises(CurrencyMismatch), transaction.atomic():
        create_transfer(source="wallet:ama", destination="wallet:kofi", amount=100, currency="USD")


# --- Idempotent transitions --------------------------------------------------


@pytest.mark.django_db
def test_repeating_a_step_does_not_repeat_its_effect(ama_has_100):
    transfer = new_transfer()
    reserve(transfer.id)
    reserve(transfer.id)
    complete(transfer.id)
    complete(transfer.id)
    process_internal_transfer(transfer.id)

    transfer.refresh_from_db()
    assert transfer.state == TransferState.COMPLETED
    assert get_balance(ama_has_100["ama"]) == 7_000  # debited once
    assert len(history(transfer)) == 3


@pytest.mark.django_db
@pytest.mark.parametrize(
    "setup, step",
    [
        (lambda t: None, lambda t: complete(t.id)),  # complete before reserving
        (lambda t: None, lambda t: reverse(t.id, "x")),  # reverse before reserving
        (lambda t: process_internal_transfer(t.id), lambda t: reverse(t.id, "x")),  # undo completed
    ],
    ids=["complete-initiated", "reverse-initiated", "reverse-completed"],
)
def test_impossible_steps_are_refused(ama_has_100, setup, step):
    transfer = new_transfer()
    setup(transfer)
    with pytest.raises(InvalidTransition):
        step(transfer)


@pytest.mark.django_db
def test_a_failed_transfer_cannot_be_completed(ama_has_100):
    transfer = process_internal_transfer(new_transfer(amount=50_000).id)
    with pytest.raises(InvalidTransition, match="failed"):
        complete(transfer.id)


# --- Database rules: hold even if application code is wrong --------------------


@pytest.mark.django_db
def test_database_refuses_skipping_a_state(ama_has_100):
    transfer = new_transfer()
    with pytest.raises(IntegrityError, match="initiated -> completed is not allowed"):
        Transfer.objects.filter(pk=transfer.pk).update(state="completed")


@pytest.mark.django_db
def test_database_refuses_leaving_a_final_state(ama_has_100):
    transfer = process_internal_transfer(new_transfer().id)
    with pytest.raises(IntegrityError, match="completed -> reserved is not allowed"):
        Transfer.objects.filter(pk=transfer.pk).update(state="reserved")


@pytest.mark.django_db
def test_database_refuses_a_state_that_disagrees_with_the_ledger(ama_has_100):
    # The transition is allowed, but a RESERVED transfer must have a reserve entry.
    transfer = new_transfer()
    with pytest.raises(IntegrityError, match="transfer_state_matches_ledger"):
        Transfer.objects.filter(pk=transfer.pk).update(state="reserved")


@pytest.mark.django_db
def test_database_refuses_changing_the_amount(ama_has_100):
    transfer = new_transfer()
    with pytest.raises(IntegrityError, match="cannot change"):
        Transfer.objects.filter(pk=transfer.pk).update(amount=1)


@pytest.mark.django_db
def test_transfers_and_their_events_are_permanent(ama_has_100):
    transfer = process_internal_transfer(new_transfer().id)

    # Layer 1, Django: on_delete=PROTECT refuses before the database is asked.
    with pytest.raises(ProtectedError), transaction.atomic():
        Transfer.objects.filter(pk=transfer.pk).delete()

    # Layer 2, PostgreSQL: raw SQL bypasses Django entirely; the trigger still refuses.
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM transfers_transfer WHERE id = %s", [transfer.pk])

    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        TransferEvent.objects.filter(transfer=transfer).update(reason="edited")


# --- Crashes between steps ------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_crash_between_reserve_and_complete_can_be_resumed(ama_has_100):
    transfer = new_transfer()

    with (
        mock.patch.object(services, "complete", side_effect=RuntimeError("crash")),
        pytest.raises(RuntimeError),
    ):
        process_internal_transfer(transfer.id)

    # The crash left a well-defined state: reserved, money safely in suspense.
    transfer.refresh_from_db()
    assert transfer.state == TransferState.RESERVED
    assert suspense_balance() == 3_000
    assert find_suspense_mismatch() is None

    # Calling it again carries on from where it stopped.
    assert process_internal_transfer(transfer.id).state == TransferState.COMPLETED
    assert balances(ama_has_100) == {"ama": 7_000, "kofi": 3_000, "fees": 0, "suspense": 0}


# --- Concurrency ---------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_many_transfers_from_one_wallet_at_once(ama_has_100):
    transfer_ids = [new_transfer().id for _ in range(10)]

    results = run_concurrently([lambda i=i: process_internal_transfer(i) for i in transfer_ids])

    assert not [r for r in results if isinstance(r, Exception)]
    assert Counter(r.state for r in results) == {"completed": 3, "failed": 7}
    assert balances(ama_has_100) == {"ama": 1_000, "kofi": 9_000, "fees": 0, "suspense": 0}


@pytest.mark.django_db(transaction=True)
def test_one_transfer_advanced_by_several_workers_at_once_moves_money_once(ama_has_100):
    transfer = new_transfer()

    results = run_concurrently([lambda: process_internal_transfer(transfer.id)] * 5)

    assert not [r for r in results if isinstance(r, Exception)]
    assert {r.state for r in results} == {"completed"}
    assert get_balance(ama_has_100["ama"]) == 7_000
    assert len(history(transfer)) == 3
    assert suspense_balance() == 0


# --- Sharded suspense (Bit 13) ------------------------------------------------------------


@pytest.mark.django_db
def test_transfers_are_spread_over_the_suspense_shards(ama_has_100, settings):
    settings.VELOCITY_LIMITS = {"daily_amount": 10**9, "hourly_count": 10**9}  # not under test
    for _ in range(40):
        reserve(new_transfer(amount=100).id)

    used = {
        t.reserve_entry.postings.get(account__code__startswith="suspense:").account.code
        for t in Transfer.objects.filter(state=TransferState.RESERVED)
    }
    assert len(used) >= 8  # 40 random ids over 16 shards: very unlikely to hit fewer
    assert suspense_balance() == 4_000
    assert find_suspense_mismatch() is None  # INV-7 adds up all the shards


@pytest.mark.django_db
def test_changing_the_shard_count_never_strands_money_in_flight(ama_has_100):
    transfer = new_transfer()
    reserve(transfer.id)

    with mock.patch.object(services, "SUSPENSE_SHARDS", 3):  # a later deploy changes it
        complete(transfer.id)

    # Every shard back to 0: a total of 0 could hide +3,000 in one and -3,000 in another.
    assert {a.code: a.balance for a in services.suspense_accounts() if a.balance} == {}
    assert get_balance(ama_has_100["kofi"]) == 3_000


@pytest.mark.django_db
def test_reversing_twice_returns_the_money_once(ama_has_100):
    transfer = new_transfer()
    reserve(transfer.id)
    reverse(transfer.id, reason="first")

    again = reverse(transfer.id, reason="second")

    assert again.state == "reversed"
    assert get_balance(ama_has_100["ama"]) == 10_000  # not 13,000
