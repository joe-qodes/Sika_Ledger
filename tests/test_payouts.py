"""Tests for payout transfers: our ledger + a real simulated provider (Bit 9).

The question behind every test: DO OUR LEDGER AND THE PROVIDER AGREE?
  transfer COMPLETED  <=>  the provider really credited the customer
  transfer REVERSED   <=>  it really did not
...and no payout is ever paid twice, or reversed on a guess.
"""

import time
from collections import Counter
from datetime import timedelta
from unittest import mock

import httpx
import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from ledger.models import Account
from ledger.services import get_balance
from notifications.handlers import handle_transfer_event
from notifications.models import Notification
from providers import payouts
from providers.models import Payout, PayoutStatus
from providers.payouts import (
    UnknownProvider,
    advance_transfer,
    create_payout_transfer,
    dispatch,
    handle_payout_event,
    recover,
)
from tests.conftest import KOFI
from tests.helpers import run_concurrently
from tests.test_api import make_http_client, send
from transfers.models import Transfer, TransferEvent, TransferState
from transfers.services import find_suspense_mismatch, suspense_balance

UNKNOWN_NUMBER = "0999999999"


def set_chaos(provider, **settings):
    httpx.put(f"{provider.base_url}/_chaos", json=settings).raise_for_status()


def new_payout(amount=3_000, account=KOFI) -> Transfer:
    """What the API does: create the payout transfer, then reserve it."""
    with transaction.atomic():
        transfer = create_payout_transfer(
            source="wallet:ama",
            provider="volta-wallet",
            account_number=account,
            amount=amount,
            currency="GHS",
        )
    return advance_transfer(transfer.id)


def recover_now():
    """A recovery pass that treats everything as old enough to need attention."""
    return recover(now=timezone.now() + timedelta(hours=1), stale_after=timedelta(0))


def refreshed(transfer):
    transfer.refresh_from_db()
    return transfer


def payout_of(transfer):
    return Payout.objects.get(pk=transfer.pk)


def provider_credited(provider, transfer) -> bool:
    record = provider.state.credits.get(str(transfer.id))
    return record is not None and record["status_code"] == 201


def kofi_at_provider(provider):
    return provider.state.accounts[KOFI]["balance"]


def balance(code):
    return get_balance(Account.objects.get(code=code))


# --- Clear answers --------------------------------------------------------------------


@pytest.mark.django_db
def test_accepted_payout_completes_the_transfer(volta, ama_has_100):
    transfer = new_payout()
    assert transfer.state == TransferState.RESERVED
    assert payout_of(transfer).status == PayoutStatus.PENDING

    payout = dispatch(transfer.id)

    assert payout.status == PayoutStatus.ACCEPTED
    assert payout.provider_reference.startswith("volta-wallet-")
    assert refreshed(transfer).state == TransferState.COMPLETED
    assert kofi_at_provider(volta) == 3_000  # the customer really got it
    assert balance("wallet:ama") == 7_000
    assert balance("settlement:volta-wallet") == 3_000  # we now owe volta-wallet GHS 30
    assert suspense_balance() == 0


@pytest.mark.django_db
def test_rejected_payout_is_reversed(volta, ama_has_100):
    transfer = new_payout(account=UNKNOWN_NUMBER)

    payout = dispatch(transfer.id)

    assert payout.status == PayoutStatus.REJECTED
    assert refreshed(transfer).state == TransferState.REVERSED
    assert TransferEvent.objects.last().reason == "provider_rejected:account_not_found"
    assert balance("wallet:ama") == 10_000  # money back
    assert suspense_balance() == 0


@pytest.mark.django_db
def test_insufficient_funds_never_reaches_the_provider(volta, ama_has_100):
    transfer = new_payout(amount=50_000)
    assert transfer.state == TransferState.FAILED

    dispatch(transfer.id)  # e.g. a confused worker

    assert volta.state.credits == {}


@pytest.mark.django_db
def test_unknown_provider_is_refused(ama_has_100, settings):
    with pytest.raises(UnknownProvider), transaction.atomic():
        create_payout_transfer(
            source="wallet:ama", provider="nope", account_number=KOFI, amount=1, currency="GHS"
        )


# --- Unknown outcomes: wait, check, and never guess -------------------------------------


@pytest.mark.django_db
def test_unknown_outcome_keeps_the_money_in_suspense(volta, ama_has_100):
    set_chaos(volta, fail_before_rate=1.0)
    transfer = new_payout()

    payout = dispatch(transfer.id)

    assert payout.status == PayoutStatus.UNKNOWN
    assert payout.last_reason == "http_503"
    assert refreshed(transfer).state == TransferState.RESERVED  # NOT reversed
    assert suspense_balance() == 3_000
    assert payout.next_action_at > timezone.now()  # a status check is scheduled


@pytest.mark.django_db
def test_recovery_resends_when_the_provider_never_got_it(volta, ama_has_100):
    set_chaos(volta, fail_before_rate=1.0)
    transfer = new_payout()
    dispatch(transfer.id)
    set_chaos(volta)  # the provider recovers

    done = recover_now()

    assert done["checked"] == 1 and done["sent"] == 1  # "not found" -> safe to send again
    assert refreshed(transfer).state == TransferState.COMPLETED
    assert kofi_at_provider(volta) == 3_000


@pytest.mark.django_db
def test_recovery_discovers_a_credit_that_happened_despite_the_error(volta, ama_has_100):
    set_chaos(volta, fail_after_rate=1.0)  # credits, then answers 500
    transfer = new_payout()
    assert dispatch(transfer.id).status == PayoutStatus.UNKNOWN
    assert provider_credited(volta, transfer)  # the truth we couldn't see

    done = recover_now()

    assert done["checked"] == 1 and done["sent"] == 0  # found by asking; not re-sent
    payout = payout_of(transfer)
    assert payout.status == PayoutStatus.ACCEPTED
    assert (payout.sends, payout.checks) == (1, 1)
    assert refreshed(transfer).state == TransferState.COMPLETED
    assert kofi_at_provider(volta) == 3_000


@pytest.mark.django_db
def test_a_timeout_is_resolved_by_a_status_check(volta, ama_has_100):
    set_chaos(volta, slow_rate=1.0, slow_ms=500)
    transfer = new_payout()
    assert dispatch(transfer.id).last_reason == "timeout"
    time.sleep(0.7)  # the provider finishes what we stopped waiting for

    recover_now()

    assert refreshed(transfer).state == TransferState.COMPLETED
    assert kofi_at_provider(volta) == 3_000  # sent twice, credited once


@pytest.mark.django_db
def test_unresolved_for_a_day_goes_to_a_human_never_to_a_reversal(volta, ama_has_100):
    set_chaos(volta, fail_after_rate=1.0)
    transfer = new_payout()
    dispatch(transfer.id)
    volta.stop()  # and the provider stays unreachable

    done = recover(now=timezone.now() + timedelta(hours=25), stale_after=timedelta(0))

    assert done["needs_review"] == 1
    assert payout_of(transfer).status == PayoutStatus.NEEDS_REVIEW
    assert refreshed(transfer).state == TransferState.RESERVED  # money held, not refunded
    assert suspense_balance() == 3_000
    dispatch(transfer.id)  # workers keep out of payouts under review
    assert payout_of(transfer).status == PayoutStatus.NEEDS_REVIEW


# --- Crashes and duplicates --------------------------------------------------------------


@pytest.mark.django_db
def test_crash_after_the_provider_accepted_but_before_we_recorded_it(volta, ama_has_100):
    transfer = new_payout()
    with (
        mock.patch.object(payouts, "record_result", side_effect=RuntimeError("crash")),
        pytest.raises(RuntimeError),
    ):
        dispatch(transfer.id)
    assert provider_credited(volta, transfer)
    assert payout_of(transfer).status == PayoutStatus.PENDING  # we learned nothing

    done = recover_now()

    assert done["sent"] == 1  # sent again with the same reference...
    assert refreshed(transfer).state == TransferState.COMPLETED
    assert kofi_at_provider(volta) == 3_000  # ...and the provider didn't pay twice


@pytest.mark.django_db
def test_crash_after_recording_but_before_finishing(volta, ama_has_100):
    transfer = new_payout()
    with (
        mock.patch.object(payouts, "complete", side_effect=RuntimeError("crash")),
        pytest.raises(RuntimeError),
    ):
        dispatch(transfer.id)
    assert payout_of(transfer).status == PayoutStatus.ACCEPTED
    assert refreshed(transfer).state == TransferState.RESERVED

    done = recover_now()

    assert done["finished_decided"] == 1 and done["sent"] == 0
    assert refreshed(transfer).state == TransferState.COMPLETED


@pytest.mark.django_db
def test_a_redelivered_event_does_not_pay_twice(volta, ama_has_100):
    transfer = new_payout()
    payout = {"provider": "volta-wallet", "account_number": KOFI}
    event = {
        "type": "transfer.reserved",
        "data": {"transfer_id": str(transfer.id), "payout": payout},
    }

    handle_payout_event(event)
    handle_payout_event(event)  # the broker delivers it again

    assert payout_of(transfer).sends == 1  # the second one saw a decided payout: no call
    assert kofi_at_provider(volta) == 3_000


@pytest.mark.django_db(transaction=True)
def test_four_workers_at_once_pay_once(volta, ama_has_100):
    transfer = new_payout()

    results = run_concurrently([lambda: dispatch(transfer.id)] * 4)

    assert all(isinstance(r, Payout) for r in results), results
    assert refreshed(transfer).state == TransferState.COMPLETED
    assert kofi_at_provider(volta) == 3_000
    assert payout_of(transfer).sends == 1  # first answer decides; later ones change nothing


# --- The database guards decided payouts ---------------------------------------------------


@pytest.mark.django_db
def test_a_decided_payout_cannot_be_changed_or_deleted(volta, ama_has_100):
    transfer = new_payout()
    dispatch(transfer.id)
    payouts_table = Payout.objects.filter(pk=transfer.pk)

    with pytest.raises(IntegrityError, match="final"), transaction.atomic():
        payouts_table.update(status=PayoutStatus.REJECTED)
    with pytest.raises(IntegrityError, match="cannot change"), transaction.atomic():
        payouts_table.update(account_number="0200000000")
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM providers_payout WHERE transfer_id = %s", [transfer.pk])


# --- The big one: chaos, then recovery ------------------------------------------------------


@pytest.mark.django_db
def test_chaos_every_payout_ends_final_and_the_ledger_agrees_with_the_provider(volta, ama_has_100):
    set_chaos(volta, fail_before_rate=0.2, fail_after_rate=0.2, slow_rate=0.1, slow_ms=400, seed=3)
    transfers = [
        new_payout(amount=100 + i, account=KOFI if i % 5 else UNKNOWN_NUMBER) for i in range(30)
    ]
    first_answers = Counter(dispatch(t.id).status for t in transfers)
    time.sleep(0.6)  # slow requests finish at the provider
    set_chaos(volta)  # the provider recovers

    for _ in range(3):
        recover_now()

    transfers = [refreshed(t) for t in transfers]
    assert first_answers[PayoutStatus.UNKNOWN] > 0  # chaos really happened
    # INV-6: every transfer reached a final state.
    assert {t.state for t in transfers} <= {TransferState.COMPLETED, TransferState.REVERSED}
    # Ledger and provider agree, transfer by transfer.
    for t in transfers:
        assert (t.state == TransferState.COMPLETED) == provider_credited(volta, t), t.id
    # And in total: nothing paid twice, nothing stuck in suspense.
    paid = sum(t.amount for t in transfers if t.state == TransferState.COMPLETED)
    assert kofi_at_provider(volta) == paid
    assert balance("settlement:volta-wallet") == paid
    assert suspense_balance() == 0
    assert find_suspense_mismatch() is None
    assert balance("wallet:ama") == 10_000 - paid


# --- API and notifications ------------------------------------------------------------------


@pytest.mark.django_db
def test_payout_through_the_api(volta, ama_has_100):
    from api.models import ApiClient

    _, raw_key = ApiClient.create_with_key("test wallet app")
    http = make_http_client(raw_key)
    body = {
        "source": "wallet:ama",
        "payout": {"provider": "volta-wallet", "account_number": KOFI},
        "amount": 3_000,
        "currency": "GHS",
    }

    response = send(http, "payout-1", body)

    assert response.status_code == 202  # accepted for processing; not finished yet
    data = response.json()
    assert data["status"] == "reserved"
    assert data["destination"] == "settlement:volta-wallet"
    assert data["payout"] == {
        "provider": "volta-wallet",
        "account_number": KOFI,
        "status": "pending",
        "provider_reference": None,
    }

    dispatch(data["id"])  # the payout worker's job
    later = http.get(f"/v1/transfers/{data['id']}").json()
    assert later["status"] == "completed"
    assert later["payout"]["status"] == "accepted"

    refused = send(
        http, "payout-2", body | {"payout": {"provider": "nope", "account_number": KOFI}}
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "unknown_provider"
    both = send(http, "payout-3", body | {"destination": "wallet:kofi"})
    assert both.status_code == 400


@pytest.mark.django_db
def test_payout_notification_names_the_real_recipient(volta, ama_has_100):
    transfer = new_payout()
    dispatch(transfer.id)
    from messaging.models import OutboxMessage

    completed = OutboxMessage.objects.get(event_type="transfer.completed").payload
    handle_transfer_event(completed)

    assert list(Notification.objects.values_list("account_code", "text")) == [
        ("wallet:ama", f"You sent GHS 30.00 to {KOFI} (volta-wallet). Ref {str(transfer.id)[:8]}.")
    ]


# --- Recovery of INTERNAL transfers (found untested by the Bit 14 coverage review) -------


@pytest.mark.django_db
def test_recovery_finishes_an_internal_transfer_that_was_never_reserved(ama_has_100):
    from tests.helpers import new_transfer

    transfer = new_transfer()  # the process crashed right after creating it

    done = recover(now=timezone.now() + timedelta(hours=1), stale_after=timedelta(0))

    assert done["resumed_initiated"] == 1
    assert Transfer.objects.get(pk=transfer.pk).state == "completed"
    assert balance("wallet:kofi") == 3_000


@pytest.mark.django_db
def test_recovery_completes_an_internal_transfer_left_reserved(ama_has_100):
    from tests.helpers import new_transfer
    from transfers.services import reserve

    transfer = new_transfer()
    reserve(transfer.id)  # crashed between reserve and complete

    done = recover(now=timezone.now() + timedelta(hours=1), stale_after=timedelta(0))

    assert done["completed_internal"] == 1
    assert Transfer.objects.get(pk=transfer.pk).state == "completed"
    assert suspense_balance() == 0
    assert find_suspense_mismatch() is None


@pytest.mark.django_db
def test_recovery_leaves_recent_transfers_to_the_normal_path(ama_has_100):
    from tests.helpers import new_transfer

    transfer = new_transfer()

    assert recover() == Counter()  # younger than 30 s: someone may still be working on it
    assert Transfer.objects.get(pk=transfer.pk).state == "initiated"
