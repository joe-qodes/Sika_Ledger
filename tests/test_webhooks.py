"""Tests for signed webhooks (Bit 11): signing, SSRF guard, endpoint API, delivery."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from api.models import ApiClient
from ledger.services import Line, post_entry
from messaging.inbox import handle_once
from messaging.models import OutboxMessage
from tests.conftest import configure
from tests.helpers import run_concurrently
from tests.test_api import make_http_client, send
from webhooks import signing
from webhooks.models import DeliveryStatus, WebhookDelivery, WebhookEndpoint
from webhooks.services import MAX_ATTEMPTS, deliver_due, enqueue_for_event
from webhooks.urls_guard import UnsafeWebhookUrl, check_webhook_url

SECRET = "whsec_test_secret"
LATER = timedelta(days=4)  # far enough for any retry to be due


# --- Signing ------------------------------------------------------------------------------


def test_a_signature_verifies_and_returns_its_timestamp():
    body = b'{"id":"evt_1"}'
    header = signing.sign(SECRET, body, timestamp=1_800_000_000)

    assert header.startswith("t=1800000000,v1=")
    assert signing.verify(SECRET, header, body, now=1_800_000_010) == 1_800_000_000


@pytest.mark.parametrize(
    "secret, body, now, message",
    [
        (SECRET, b'{"id":"evt_2"}', 1_800_000_000, "no signature matches"),  # body changed
        ("whsec_wrong", b'{"id":"evt_1"}', 1_800_000_000, "no signature matches"),
        (SECRET, b'{"id":"evt_1"}', 1_800_000_301, "replay"),  # too old
        (SECRET, b'{"id":"evt_1"}', 1_799_999_000, "replay"),  # from the future
    ],
)
def test_a_signature_fails_when_anything_is_wrong(secret, body, now, message):
    header = signing.sign(SECRET, b'{"id":"evt_1"}', timestamp=1_800_000_000)
    with pytest.raises(signing.InvalidSignature, match=message):
        signing.verify(secret, header, body, now=now)


def test_a_replayed_webhook_cannot_be_made_fresh_by_editing_its_timestamp():
    body = b'{"id":"evt_1"}'
    captured = signing.sign(SECRET, body, timestamp=1_800_000_000)  # captured days ago
    signature = captured.split(",v1=")[1]
    refreshed = f"t=1800500000,v1={signature}"  # the attacker sets a current time

    with pytest.raises(signing.InvalidSignature, match="no signature matches"):
        signing.verify(SECRET, refreshed, body, now=1_800_500_000)


@pytest.mark.parametrize("header", ["", "garbage", "t=abc,v1=00", "v1=00"])
def test_a_malformed_header_is_refused(header):
    with pytest.raises(signing.InvalidSignature, match="malformed"):
        signing.verify(SECRET, header, b"{}")


def test_two_signatures_allow_rotating_the_secret():
    body, t = b"{}", 1_800_000_000
    old, new = signing.compute("whsec_old", t, body), signing.compute("whsec_new", t, body)
    header = f"t={t},v1={old},v1={new}"

    for secret in ("whsec_old", "whsec_new"):  # receivers on either secret accept it
        assert signing.verify(secret, header, body, now=t) == t


# --- SSRF guard ---------------------------------------------------------------------------


@pytest.fixture
def strict(settings):
    settings.WEBHOOK_ALLOW_HTTP = False
    settings.WEBHOOK_ALLOW_PRIVATE_HOSTS = False


@pytest.mark.parametrize(
    "url, message",
    [
        ("http://93.184.216.34/hook", "scheme"),
        ("ftp://93.184.216.34/hook", "scheme"),
        ("https://127.0.0.1/hook", "non-public"),
        ("https://localhost/hook", "non-public"),
        ("https://169.254.169.254/latest/meta-data/", "non-public"),  # cloud credentials
        ("https://10.0.0.7/admin", "non-public"),
        ("https://192.168.1.1/", "non-public"),
        ("https://[::1]/hook", "non-public"),
        ("https://user:pw@93.184.216.34/hook", "credentials"),
    ],
)
def test_dangerous_urls_are_refused(strict, url, message):
    with pytest.raises(UnsafeWebhookUrl, match=message):
        check_webhook_url(url)


def test_a_public_https_url_is_allowed(strict):
    check_webhook_url("https://93.184.216.34/hook")  # an IP literal: no DNS needed


# --- The receiving client app, and a client registered with it -------------------------------


def run_webhook_consumer():
    """What consume_webhooks does for each event, without Redpanda (test_kafka covers that)."""
    for message in OutboxMessage.objects.order_by("id"):
        event = message.payload
        handle_once("webhooks", event["event_id"], lambda e=event: enqueue_for_event(e))


def transfer(http, key="k1", amount=3_000):
    body = {
        "source": "wallet:ama",
        "destination": "wallet:kofi",
        "amount": amount,
        "currency": "GHS",
    }
    return send(http, key, body).json()


def received(receiver):
    return receiver.app.state.received


# --- The endpoint API ----------------------------------------------------------------------


@pytest.mark.django_db
def test_the_secret_is_shown_once(merchant):
    listed = merchant.get("/v1/webhook-endpoints").json()["data"]

    assert len(listed) == 1
    assert "secret" not in listed[0]
    assert WebhookEndpoint.objects.get().secret.startswith("whsec_")


@pytest.mark.django_db
def test_registering_a_private_url_is_refused(settings):
    settings.WEBHOOK_ALLOW_PRIVATE_HOSTS = False
    _, raw_key = ApiClient.create_with_key("merchant")
    response = make_http_client(raw_key).post(
        "/v1/webhook-endpoints", {"url": "https://169.254.169.254/x"}, format="json"
    )

    assert response.status_code == 400
    assert "non-public" in json.dumps(response.json())


@pytest.mark.django_db
def test_only_the_owner_can_disable_an_endpoint(merchant):
    endpoint = WebhookEndpoint.objects.get()
    _, other_key = ApiClient.create_with_key("someone else")

    other = make_http_client(other_key).delete(f"/v1/webhook-endpoints/{endpoint.pk}")
    mine = merchant.delete(f"/v1/webhook-endpoints/{endpoint.pk}")

    assert (other.status_code, mine.status_code) == (404, 204)
    endpoint.refresh_from_db()
    assert endpoint.is_active is False


# --- Delivery --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_completed_transfer_reaches_the_client_signed(merchant, receiver):
    created = transfer(merchant)
    run_webhook_consumer()  # 3 events: only "completed" becomes a webhook

    assert deliver_due() == 1

    [request] = received(receiver)
    assert request["verified"] is True  # the client checked our signature
    assert request["headers"]["sika-event-type"] == "transfer.completed"
    event = json.loads(request["body"])
    assert event["id"] == request["headers"]["sika-event-id"]
    # The webhook carries the same JSON the API returns for this transfer.
    assert event["data"] == merchant.get(f"/v1/transfers/{created['id']}").json()
    assert WebhookDelivery.objects.get().status == DeliveryStatus.DELIVERED


@pytest.mark.django_db
def test_a_failed_transfer_is_announced_too(merchant, receiver):
    transfer(merchant, amount=50_000)  # insufficient funds
    run_webhook_consumer()
    deliver_due()

    [request] = received(receiver)
    assert json.loads(request["body"])["data"]["failure_reason"] == "insufficient_funds"


@pytest.mark.django_db
def test_a_redelivered_event_creates_one_delivery(merchant):
    transfer(merchant)
    completed = OutboxMessage.objects.get(event_type="transfer.completed").payload

    enqueue_for_event(completed)
    enqueue_for_event(completed)  # even bypassing the inbox, the unique constraint holds

    assert WebhookDelivery.objects.count() == 1


@pytest.mark.django_db
def test_transfers_without_an_api_client_send_nothing(merchant):
    post_entry("cash in", [Line("settlement:agent-network", -100), Line("wallet:kofi", 100)])
    from tests.helpers import new_transfer
    from transfers.services import process_internal_transfer

    process_internal_transfer(new_transfer().id)  # created_by is None (e.g. an admin)
    run_webhook_consumer()

    assert WebhookDelivery.objects.count() == 0


@pytest.mark.django_db
def test_a_failing_client_is_retried_with_backoff(merchant, receiver):
    configure(receiver, secret=WebhookEndpoint.objects.get().secret, status_code=500)
    transfer(merchant)
    run_webhook_consumer()

    deliver_due()
    delivery = WebhookDelivery.objects.get()
    assert (delivery.status, delivery.attempts, delivery.last_error) == ("pending", 1, "http_500")
    assert timedelta(seconds=50) < delivery.next_attempt_at - timezone.now() <= timedelta(minutes=1)
    assert deliver_due() == 0  # not due yet

    configure(receiver, secret=WebhookEndpoint.objects.get().secret)  # the client is fixed
    deliver_due(now=timezone.now() + timedelta(minutes=2))

    delivery.refresh_from_db()
    assert (delivery.status, delivery.attempts) == ("delivered", 2)


@pytest.mark.django_db
def test_a_slow_client_gets_the_event_twice_and_processes_it_once(merchant, receiver):
    secret = WebhookEndpoint.objects.get().secret
    configure(receiver, secret=secret, delay_ms=1_000)  # slower than our 0.5 s timeout
    transfer(merchant)
    run_webhook_consumer()

    deliver_due()  # we time out, but the client goes on and processes it
    assert WebhookDelivery.objects.get().last_error == "timeout"
    configure(receiver, secret=secret)
    deliver_due(now=timezone.now() + LATER)  # so we send it again

    assert len(received(receiver)) == 2  # at least once...
    assert len(receiver.app.state.processed) == 1  # ...processed once, by event id


@pytest.mark.django_db
def test_redirects_are_not_followed(merchant, receiver):
    configure(receiver, secret=WebhookEndpoint.objects.get().secret, redirect_to="http://10.0.0.7/")
    transfer(merchant)
    run_webhook_consumer()

    deliver_due()

    assert WebhookDelivery.objects.get().last_error == "http_302"


@pytest.mark.django_db
def test_we_give_up_after_the_last_attempt(merchant, receiver):
    configure(receiver, secret=WebhookEndpoint.objects.get().secret, status_code=503)
    transfer(merchant)
    run_webhook_consumer()

    for _ in range(MAX_ATTEMPTS + 2):
        deliver_due(now=timezone.now() + LATER)

    delivery = WebhookDelivery.objects.get()
    assert (delivery.status, delivery.attempts) == ("failed", MAX_ATTEMPTS)


@pytest.mark.django_db
def test_a_client_with_the_wrong_secret_rejects_us_and_we_keep_retrying(merchant, receiver):
    configure(receiver, secret="whsec_not_the_right_one")
    transfer(merchant)
    run_webhook_consumer()

    deliver_due()

    assert received(receiver)[0]["error"] == "no signature matches"
    delivery = WebhookDelivery.objects.get()
    assert (delivery.status, delivery.last_status_code) == ("pending", 400)


@pytest.mark.django_db
def test_delivery_rechecks_the_address(merchant, receiver, settings):
    transfer(merchant)
    run_webhook_consumer()
    settings.WEBHOOK_ALLOW_PRIVATE_HOSTS = False  # as in production, or after DNS changed

    deliver_due()

    assert received(receiver) == []  # never contacted
    assert WebhookDelivery.objects.get().last_error.startswith("blocked:")


@pytest.mark.django_db(transaction=True)
def test_two_senders_never_send_the_same_delivery(merchant, receiver):
    post_entry("top up", [Line("settlement:agent-network", -90_000), Line("wallet:ama", 90_000)])
    for i in range(6):
        transfer(merchant, key=f"k{i}", amount=100)
    run_webhook_consumer()

    results = run_concurrently([deliver_due, deliver_due])

    assert sum(results) == 6
    ids = [r["headers"]["sika-event-id"] for r in received(receiver)]
    assert len(ids) == len(set(ids)) == 6


def test_a_host_that_does_not_resolve_is_refused(strict):
    with pytest.raises(UnsafeWebhookUrl, match="cannot resolve"):
        check_webhook_url("https://no-such-host.invalid/hook")  # .invalid never resolves (RFC 2606)
