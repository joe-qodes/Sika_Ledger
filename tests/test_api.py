"""Tests for the HTTP API: authentication, validation, transfers and idempotency."""

from collections import Counter
from unittest import mock

import pytest
from rest_framework.test import APIClient

from api.models import ApiClient, IdempotencyRecord
from ledger.models import Account, AccountKind, JournalEntry
from ledger.services import Line, get_balance, post_entry
from tests.helpers import run_concurrently
from transfers import services as transfer_services
from transfers.models import Transfer, TransferState

TRANSFERS_URL = "/v1/transfers"


def transfer_body(**overrides):
    body = {
        "source": "wallet:ama",
        "destination": "wallet:kofi",
        "amount": 3_000,
        "currency": "GHS",
        "description": "Lunch",
    }
    body.update(overrides)
    return body


def make_http_client(raw_key):
    http = APIClient()
    http.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_key}")
    return http


def send(http, key, body):
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key is not None else {}
    return http.post(TRANSFERS_URL, body, format="json", **headers)


@pytest.fixture
def api_key(db):
    _, raw_key = ApiClient.create_with_key("test wallet app")
    return raw_key


@pytest.fixture
def http(api_key):
    return make_http_client(api_key)


@pytest.fixture
def ama_has_100(accounts):
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])
    return accounts


# --- Authentication -----------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("authorization", [None, "Bearer sk_wrong", "Basic abc", "Bearer "])
def test_requests_without_a_valid_key_are_refused(ama_has_100, authorization):
    http = APIClient()
    if authorization:
        http.credentials(HTTP_AUTHORIZATION=authorization)

    response = send(http, "k1", transfer_body())

    assert response.status_code == 401
    assert response.json()["error"]["code"] in {"not_authenticated", "authentication_failed"}
    assert response["WWW-Authenticate"] == "Bearer"
    assert get_balance(ama_has_100["ama"]) == 10_000


@pytest.mark.django_db
def test_disabled_client_is_refused(ama_has_100):
    client, raw_key = ApiClient.create_with_key("old app")
    client.is_active = False
    client.save()

    response = send(make_http_client(raw_key), "k1", transfer_body())
    assert response.status_code == 401


@pytest.mark.django_db
def test_only_a_hash_of_the_key_is_stored(api_key):
    client = ApiClient.objects.get()
    assert api_key not in client.key_hash
    assert len(client.key_hash) == 64


# --- Successful transfer --------------------------------------------------------


@pytest.mark.django_db
def test_transfer_moves_money_and_returns_201(http, ama_has_100):
    response = send(http, "order-1001", transfer_body())

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "completed"
    assert body["amount"] == 3_000
    assert body["source"] == "wallet:ama"
    assert get_balance(ama_has_100["ama"]) == 7_000
    assert get_balance(ama_has_100["kofi"]) == 3_000


@pytest.mark.django_db
def test_account_endpoint_shows_balance(http, ama_has_100):
    response = http.get("/v1/accounts/wallet:ama")

    assert response.status_code == 200
    assert response.json()["balance"] == 10_000

    missing = http.get("/v1/accounts/wallet:nobody")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


# --- Validation (400, nothing stored) --------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("key", [None, "", "x" * 256])
def test_idempotency_key_is_required(http, ama_has_100, key):
    response = send(http, key, transfer_body())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "idempotency_key_required"
    assert JournalEntry.objects.count() == 1  # only the cash-in


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides, bad_field",
    [
        ({"amount": 30.5}, "amount"),
        ({"amount": 3000.0}, "amount"),
        ({"amount": "3000"}, "amount"),
        ({"amount": True}, "amount"),
        ({"amount": 0}, "amount"),
        ({"amount": -500}, "amount"),
        ({"currency": "ghs"}, "currency"),
        ({"destination": "wallet:ama"}, "destination"),
        ({"source": ""}, "source"),
    ],
)
def test_invalid_requests_are_rejected_with_field_details(http, ama_has_100, overrides, bad_field):
    response = send(http, "k-invalid", transfer_body(**overrides))

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert bad_field in error["details"]
    assert not IdempotencyRecord.objects.exists()


@pytest.mark.django_db
def test_fixing_an_invalid_request_and_resending_with_the_same_key_works(http, ama_has_100):
    assert send(http, "k1", transfer_body(amount="3000")).status_code == 400
    assert send(http, "k1", transfer_body(amount=3_000)).status_code == 201


# --- Business refusals (422, stored like any outcome) -----------------------------


@pytest.mark.django_db
def test_insufficient_funds_creates_a_failed_transfer(http, ama_has_100):
    # Since Bit 6 a transfer record exists even when it can't be paid, so the
    # answer is 201 with status "failed" (as payment APIs such as Paystack do).
    response = send(http, "k1", transfer_body(amount=10_001))

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "failed"
    assert body["failure_reason"] == "insufficient_funds"
    assert get_balance(ama_has_100["ama"]) == 10_000


@pytest.mark.django_db
def test_unknown_account_returns_422(http, ama_has_100):
    response = send(http, "k1", transfer_body(destination="wallet:yaw"))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_account"


@pytest.mark.django_db
def test_currency_must_match_the_accounts(http, ama_has_100):
    response = send(http, "k1", transfer_body(currency="USD"))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "currency_mismatch"


# --- Idempotency ---------------------------------------------------------------


@pytest.mark.django_db
def test_retry_with_same_key_returns_same_response_and_moves_money_once(http, ama_has_100):
    first = send(http, "order-1001", transfer_body())
    retry = send(http, "order-1001", transfer_body())

    assert first.status_code == retry.status_code == 201
    assert retry.json() == first.json()
    assert retry["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in first
    assert get_balance(ama_has_100["ama"]) == 7_000  # debited once, not twice


@pytest.mark.django_db
def test_key_order_in_the_json_does_not_matter_for_a_retry(http, ama_has_100):
    body = transfer_body()
    reordered = dict(reversed(list(body.items())))
    send(http, "k1", body)

    assert send(http, "k1", reordered)["Idempotent-Replayed"] == "true"


@pytest.mark.django_db
def test_same_key_with_a_different_request_is_refused(http, ama_has_100):
    send(http, "order-1001", transfer_body(amount=3_000))
    response = send(http, "order-1001", transfer_body(amount=5_000))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert get_balance(ama_has_100["ama"]) == 7_000


@pytest.mark.django_db
def test_a_refusal_is_also_replayed_even_after_the_wallet_is_topped_up(http, ama_has_100):
    # Same key, same answer: the outcome of a key never changes. To try again
    # after topping up, the client sends a NEW key.
    assert send(http, "k1", transfer_body(amount=15_000)).json()["status"] == "failed"
    post_entry("top up", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])

    replay = send(http, "k1", transfer_body(amount=15_000))
    assert replay.json()["status"] == "failed"  # a final state never changes
    assert replay["Idempotent-Replayed"] == "true"
    assert send(http, "k2", transfer_body(amount=15_000)).json()["status"] == "completed"


@pytest.mark.django_db
def test_keys_are_scoped_per_client(ama_has_100, api_key):
    _, other_key = ApiClient.create_with_key("merchant app")

    first = send(make_http_client(api_key), "same-key", transfer_body(amount=1_000))
    second = send(make_http_client(other_key), "same-key", transfer_body(amount=1_000))

    assert first.status_code == second.status_code == 201
    assert "Idempotent-Replayed" not in second
    assert get_balance(ama_has_100["ama"]) == 8_000


@pytest.mark.django_db(transaction=True)
def test_concurrent_retries_with_the_same_key_move_money_exactly_once(accounts, api_key):
    # A flaky network makes the phone send the same request 10 times at once.
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])

    def retry():
        return send(make_http_client(api_key), "order-1001", transfer_body())

    responses = run_concurrently([retry] * 10)

    errors = [r for r in responses if isinstance(r, Exception)]
    assert errors == []
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1  # all describe the same transfer
    assert Counter(r.get("Idempotent-Replayed") for r in responses) == {None: 1, "true": 9}
    assert get_balance(accounts["ama"]) == 7_000
    assert Transfer.objects.count() == 1
    assert JournalEntry.objects.count() == 3  # cash-in, then the transfer's reserve + settle


@pytest.mark.django_db(transaction=True)
def test_a_crash_mid_request_leaves_the_key_free_to_retry(accounts, api_key):
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])
    http = make_http_client(api_key)

    # The server crashes after the ledger entry is written, before the response
    # is saved. Both are in one transaction, so both are rolled back.
    with (
        mock.patch("api.idempotency.IdempotencyRecord.objects.filter", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        send(http, "order-1001", transfer_body())

    assert not IdempotencyRecord.objects.exists()
    assert get_balance(accounts["ama"]) == 10_000

    retry = send(http, "order-1001", transfer_body())
    assert retry.status_code == 201
    assert "Idempotent-Replayed" not in retry
    assert get_balance(accounts["ama"]) == 7_000


@pytest.mark.django_db
def test_customer_wallet_kind_is_used_for_destination_too(http, ama_has_100):
    # Sending to a settlement account (e.g. cashing out) uses the same endpoint.
    response = send(http, "k1", transfer_body(destination="settlement:agent-network"))
    assert response.status_code == 201
    assert Account.objects.get(code="settlement:agent-network").kind == AccountKind.SETTLEMENT


# --- Transfers as resources (Bit 6) -------------------------------------------


@pytest.mark.django_db
def test_completed_transfer_response_describes_the_transfer(http, ama_has_100):
    body = send(http, "k1", transfer_body()).json()

    assert body["status"] == "completed"
    assert body["failure_reason"] is None
    assert len(body["id"]) == 36  # a UUID, not a guessable 1, 2, 3...
    assert Transfer.objects.get(pk=body["id"]).state == TransferState.COMPLETED


@pytest.mark.django_db
def test_client_can_fetch_its_own_transfer(http, ama_has_100):
    created = send(http, "k1", transfer_body()).json()

    fetched = http.get(f"{TRANSFERS_URL}/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "completed"


@pytest.mark.django_db
def test_client_cannot_see_another_clients_transfer(http, ama_has_100):
    created = send(http, "k1", transfer_body()).json()
    _, other_key = ApiClient.create_with_key("someone else")

    response = make_http_client(other_key).get(f"{TRANSFERS_URL}/{created['id']}")
    assert response.status_code == 404  # 404, not 403: don't reveal that it exists


@pytest.mark.django_db(transaction=True)
def test_retry_resumes_a_transfer_the_crashed_attempt_left_unfinished(accounts, api_key):
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])
    http = make_http_client(api_key)

    # First attempt: the transfer is created and reserved, then the server
    # crashes before completing it. The money waits in suspense.
    with (
        mock.patch.object(transfer_services, "complete", side_effect=RuntimeError("crash")),
        pytest.raises(RuntimeError),
    ):
        send(http, "order-1001", transfer_body())

    transfer = Transfer.objects.get()
    assert transfer.state == TransferState.RESERVED
    assert get_balance(accounts["ama"]) == 7_000

    # The phone retries with the same key: the transfer is finished, not duplicated.
    retry = send(http, "order-1001", transfer_body())
    assert retry.status_code == 201
    assert retry["Idempotent-Replayed"] == "true"
    assert retry.json()["id"] == str(transfer.id)
    assert retry.json()["status"] == "completed"
    assert Transfer.objects.count() == 1
    assert get_balance(accounts["ama"]) == 7_000
    assert get_balance(accounts["kofi"]) == 3_000
