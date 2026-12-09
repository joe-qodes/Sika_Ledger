"""The staff operations dashboard (Bit 16, ADR-0019): who can see, who can act, and what."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.template import Context, Template
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from api.models import ApiClient
from customers.services import register_customer
from providers.models import PayoutStatus
from providers.payouts import dispatch, recover
from security.models import AuditEvent
from tests.test_api import make_http_client
from tests.test_payouts import new_payout, payout_of, refreshed, set_chaos
from transfers.models import TransferState
from webhooks.models import DeliveryStatus, WebhookDelivery, WebhookEndpoint

PASSWORD = "a long staff password"


@pytest.fixture
def viewer(db):
    user = get_user_model().objects.create_user("efua.ops", password=PASSWORD, is_staff=True)
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def operator(db):
    user = get_user_model().objects.create_user("kwame.ops", password=PASSWORD, is_staff=True)
    user.user_permissions.add(
        Permission.objects.get(codename="act", content_type__app_label="operations")
    )
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def payout_in_review(volta, ama_has_100):
    """Credited at the provider, but our side never heard: UNKNOWN, then 24 h later, review."""
    set_chaos(volta, fail_after_rate=1.0)
    transfer = new_payout()
    dispatch(transfer.id)
    set_chaos(volta, fail_after_rate=0.0)
    recover(now=timezone.now() + timedelta(hours=25), stale_after=timedelta(0))
    assert payout_of(transfer).status == PayoutStatus.NEEDS_REVIEW
    return transfer


def url(name, *args):
    return reverse(f"operations:{name}", args=args)


# --- Who can get in ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_signed_out_visitors_are_sent_to_the_staff_sign_in():
    response = Client().get(url("overview"))
    assert response.status_code == 302 and "/admin/login/" in response["Location"]


@pytest.mark.django_db
def test_customers_are_not_staff():
    customer = register_customer("0241112222", "Ama Mensah", PASSWORD)
    client = Client()
    client.force_login(customer.user)

    assert client.get(url("overview")).status_code == 302  # to the staff sign-in, not in


def test_a_viewer_sees_but_cannot_act(viewer, payout_in_review):
    page = viewer.get(url("transfer", payout_in_review.id)).content.decode()
    assert "needs_review" in page
    assert "Ask volta-wallet now" not in page  # no button...

    response = viewer.post(url("check_payout", payout_in_review.id))  # ...and no back door

    assert response.status_code == 403
    assert payout_of(payout_in_review).status == PayoutStatus.NEEDS_REVIEW


def test_actions_need_a_post(operator, payout_in_review):
    assert operator.get(url("check_payout", payout_in_review.id)).status_code == 405


# --- Overview and queues --------------------------------------------------------------------


def test_the_overview_shows_health_and_what_needs_a_person(viewer, payout_in_review):
    page = viewer.get(url("overview")).content.decode()

    assert "Hold" in page  # ledger invariants
    assert "GHS 30.00" in page  # in flight: the payout's money waits in suspense
    assert "1 item needs a person" in page


def test_the_attention_page_lists_the_payout_in_review(viewer, payout_in_review):
    page = viewer.get(url("attention")).content.decode()
    assert str(payout_in_review.id)[:8] in page


@pytest.mark.django_db
def test_a_quiet_system_needs_nobody(viewer):
    assert "Nothing needs a person right now" in viewer.get(url("overview")).content.decode()


# --- The two actions --------------------------------------------------------------------------


def test_an_operator_asks_the_provider_and_its_answer_decides(operator, payout_in_review):
    response = operator.post(url("check_payout", payout_in_review.id))

    assert response.status_code == 302
    assert payout_of(payout_in_review).status == PayoutStatus.ACCEPTED  # it HAD been paid
    assert refreshed(payout_in_review).state == TransferState.COMPLETED  # not refunded: Bit 9
    event = AuditEvent.objects.get(action="ops.payout_checked")
    assert event.actor == "kwame.ops"
    assert event.details == {
        "before": "needs_review",
        "after": "accepted",
        "reason": event.details["reason"],
    }


def test_a_settled_payout_cannot_be_checked_again(operator, payout_in_review):
    operator.post(url("check_payout", payout_in_review.id))
    response = operator.post(url("check_payout", payout_in_review.id), follow=True)

    assert "Only UNKNOWN or needs-review payouts" in response.content.decode()


@pytest.fixture
def failed_delivery(db):
    _, key = ApiClient.create_with_key("merchant")
    client = ApiClient.objects.get(name="merchant")
    endpoint = WebhookEndpoint.objects.create(
        client=client, url="https://example.com/hooks", secret=WebhookEndpoint.new_secret()
    )
    return WebhookDelivery.objects.create(
        endpoint=endpoint, event_id="00000000-0000-0000-0000-000000000001",
        event_type="transfer.completed", payload={}, status=DeliveryStatus.FAILED, attempts=8,
    )  # fmt: skip


def test_an_operator_retries_a_failed_webhook_once(operator, failed_delivery):
    operator.post(url("retry_webhook", failed_delivery.pk))

    failed_delivery.refresh_from_db()
    assert failed_delivery.status == DeliveryStatus.PENDING
    assert failed_delivery.attempts == 8  # so one more failure gives up again: one retry, not 8
    assert AuditEvent.objects.filter(action="ops.webhook_retried").exists()


def test_a_viewer_cannot_retry_webhooks(viewer, failed_delivery):
    assert viewer.post(url("retry_webhook", failed_delivery.pk)).status_code == 403


def test_actions_need_the_csrf_token(failed_delivery):
    user = get_user_model().objects.create_user(
        "x.ops", password=PASSWORD, is_staff=True, is_superuser=True
    )
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)

    assert client.post(url("retry_webhook", failed_delivery.pk)).status_code == 403
    failed_delivery.refresh_from_db()
    assert failed_delivery.status == DeliveryStatus.FAILED


# --- Search and the transfer story --------------------------------------------------------------


def make_transfer(ama_has_100, request_id="support-ticket-42"):
    _, key = ApiClient.create_with_key("app")
    http = make_http_client(key)
    body = {
        "source": "wallet:ama",
        "destination": "wallet:kofi",
        "amount": 3_000,
        "currency": "GHS",
    }
    response = http.post(
        "/v1/transfers",
        body,
        format="json",
        HTTP_IDEMPOTENCY_KEY="k1",
        HTTP_X_REQUEST_ID=request_id,
    )
    return response.json()["id"]


@pytest.mark.parametrize("by", ["transfer id", "request id", "account wallet:ama"])
def test_search_finds_a_transfer(viewer, ama_has_100, by):
    transfer_id = make_transfer(ama_has_100)
    query = {
        "transfer id": transfer_id,
        "request id": "support-ticket-42",
        "account wallet:ama": "wallet:ama",
    }[by]

    page = viewer.get(url("search"), {"q": query}).content.decode()

    assert transfer_id[:8] in page
    assert f"by {by}" in page


def test_search_by_a_customers_phone(viewer, db):
    from ledger.services import Line, post_entry
    from tests.helpers import new_transfer
    from transfers.services import process_internal_transfer

    customer = register_customer("0241112222", "Ama Mensah", PASSWORD)
    register_customer("0551234567", "Kofi Boateng", PASSWORD)
    from ledger.models import Account, AccountKind

    Account.objects.create(
        code="settlement:agent-network", name="Agents", kind=AccountKind.SETTLEMENT
    )
    post_entry(
        "cash in", [Line("settlement:agent-network", -5_000), Line(customer.wallet.code, 5_000)]
    )
    transfer = new_transfer(
        amount=1_000, source=customer.wallet.code, destination="wallet:0551234567"
    )
    process_internal_transfer(transfer.id)

    page = viewer.get(url("search"), {"q": "024 111 2222"}).content.decode()

    assert str(transfer.id)[:8] in page


def test_searches_and_views_are_audited_but_opening_the_page_is_not(viewer, ama_has_100):
    transfer_id = make_transfer(ama_has_100)
    viewer.get(url("search"))  # just opening it
    assert not AuditEvent.objects.filter(action="ops.searched").exists()

    viewer.get(url("search"), {"q": "wallet:ama"})
    viewer.get(url("transfer", transfer_id))

    assert AuditEvent.objects.get(action="ops.searched").details == {"query": "wallet:ama"}
    assert AuditEvent.objects.get(action="ops.transfer_viewed").target == transfer_id


def test_the_transfer_story_shows_history_money_and_events(viewer, ama_has_100):
    transfer_id = make_transfer(ama_has_100)

    page = viewer.get(url("transfer", transfer_id)).content.decode()

    assert "support-ticket-42" in page  # the request id joins logs, events and this page
    assert "-GHS 30.00" in page and "GHS 30.00" in page  # both sides of each entry
    assert "transfer.completed" in page


@pytest.mark.django_db
def test_an_unknown_transfer_is_404(viewer):
    assert viewer.get(url("transfer", "00000000-0000-0000-0000-000000000000")).status_code == 404


# --- Audit log --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_audit_page_verifies_the_chain(viewer):
    from security import audit

    audit.record("test.event", actor="test")
    response = viewer.post(url("audit"))

    assert "Intact" in response.content.decode()


# --- Money formatting --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pesewas, shown",
    [(1250, "GHS 12.50"), (-1250, "-GHS 12.50"), (-1, "-GHS 0.01"), (0, "GHS 0.00")],
)
def test_negative_amounts_are_shown_correctly(pesewas, shown):
    # divmod(-1250, 100) is (-13, 50): a naive format would show "GHS -13.50".
    assert Template("{% load sika %}{{ v|ghs }}").render(Context({"v": pesewas})) == shown
