"""The management commands: the exact entry points each container runs (Bit 14).

Coverage showed these at 0%: every function they call was tested, but not
the commands themselves, so a broken argument or import would only show up
when a container started. The Kafka ones run against the real Redpanda.
"""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from api.models import ApiClient
from ledger.models import Account
from notifications.models import Notification
from providers.models import Payout, PayoutStatus
from providers.payouts import create_payout_transfer
from security.models import AuditEvent, RateLimitCounter
from security.ratelimit import hit
from tests.conftest import KOFI
from tests.helpers import new_transfer
from tests.test_kafka import broker, topic  # noqa: F401  (pytest fixtures)
from transfers.models import Transfer
from transfers.services import process_internal_transfer, reserve


def run(*args, **options):
    out = StringIO()
    call_command(*args, stdout=out, stderr=StringIO(), **options)
    return out.getvalue()


# --- Without Kafka ------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_api_client_prints_a_working_key_once():
    out = run("create_api_client", "merchant-app")

    key = out.strip().splitlines()[-1]
    client = ApiClient.objects.get(name="merchant-app")
    assert key.startswith("sk_") and key not in str(vars(client))  # only the hash is stored
    assert AuditEvent.objects.filter(action="api_client.created").exists()


@pytest.mark.django_db
def test_seed_demo_can_run_twice():
    run("seed_demo")
    out = run("seed_demo")

    assert "already has entries" in out
    assert Account.objects.filter(code__startswith="wallet:").count() == 3


@pytest.mark.django_db
def test_recover_transfers_once(ama_has_100, monkeypatch):
    transfer = new_transfer()
    later = timezone.now() + timezone.timedelta(minutes=5)
    monkeypatch.setattr("providers.payouts.timezone.now", lambda: later)

    out = run("recover_transfers", once=True)

    assert "resumed_initiated" in out
    assert Transfer.objects.get(pk=transfer.pk).state == "completed"


@pytest.mark.django_db
def test_send_webhooks_once_with_nothing_due():
    run("send_webhooks", once=True)  # must start, find nothing, and stop


@pytest.mark.django_db
def test_prune_rate_limits():
    hit("client:9", 60, now=timezone.now() - timezone.timedelta(hours=3))

    assert "Deleted 1" in run("prune_rate_limits")
    assert RateLimitCounter.objects.count() == 0


# --- With Kafka: relay and consumers, as the containers run them ----------------------------


@pytest.mark.kafka
@pytest.mark.django_db(transaction=True)
def test_relay_and_notification_consumer_commands(ama_has_100, topic):  # noqa: F811
    process_internal_transfer(new_transfer().id)  # 3 events in the outbox

    assert "sent 3" in run("relay_outbox", once=True)
    out = run("consume_notifications", idle=10)

    assert "handled 3" in out
    assert Notification.objects.count() >= 2  # sender and receiver hear about it


@pytest.mark.kafka
@pytest.mark.django_db(transaction=True)
def test_payout_and_webhook_consumer_commands(ama_has_100, volta, topic):  # noqa: F811
    with transaction.atomic():
        transfer = create_payout_transfer(
            source="wallet:ama",
            provider="volta-wallet",
            account_number=KOFI,
            amount=2_000,
            currency="GHS",
        )
    reserve(transfer.id)  # as the API does
    run("relay_outbox", once=True)

    run("consume_payouts", idle=10)
    run("consume_webhooks", idle=10)  # no endpoints registered: handles events, queues nothing

    assert Payout.objects.get(pk=transfer.pk).status == PayoutStatus.ACCEPTED
    assert Transfer.objects.get(pk=transfer.pk).state == "completed"


def test_sigterm_takes_the_clean_exit_path():
    """A container stop (SIGTERM) must run `finally:` blocks, so consumers leave their group.

    Without this, a restarted consumer group stayed stalled for 20+ seconds (Bit 14).
    """
    import signal

    from messaging.shutdown import stop_on_sigterm

    original = signal.getsignal(signal.SIGTERM)
    try:
        stop_on_sigterm()
        handler = signal.getsignal(signal.SIGTERM)
        with pytest.raises(KeyboardInterrupt):  # what every worker command already handles
            handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, original)
