"""Creating and delivering webhooks (Bit 11, ADR-0013).

    transfer event (Redpanda) ─► enqueue_for_event() ─► WebhookDelivery rows
                                                         │
                         deliver_due() ◄── every second ─┘
                         sign, POST, record; retry with backoff until 2xx

At least once, like Bit 8: a client may receive the same event twice (e.g.
we crash after it answered 2xx, before we recorded that). Every webhook
carries its event id (Sika-Event-Id), so the client can ignore repeats.
Order isn't guaranteed either; each webhook carries the whole transfer, and
GET /v1/transfers/<id> is always the source of truth.
"""

import json
from datetime import timedelta

import httpx
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from api.representations import transfer_body
from transfers.models import Transfer

from . import signing
from .models import DeliveryStatus, WebhookDelivery, WebhookEndpoint
from .urls_guard import UnsafeWebhookUrl, check_webhook_url

# Only final states are announced: they are what a client waits for.
WEBHOOK_EVENTS = {"transfer.completed", "transfer.failed", "transfer.reversed"}

# Wait before attempt 2, 3, ...: about 3 days in total, then give up.
RETRY_DELAYS = [
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=12),
    timedelta(hours=24),
]
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1


# --- Creating deliveries --------------------------------------------------------


def enqueue_for_event(event: dict) -> int:
    """Create one delivery per active endpoint of the transfer's creator.

    Run inside the inbox transaction (handle_once): a redelivered event is
    skipped there; the unique constraint is a second safety net.
    """
    if event["type"] not in WEBHOOK_EVENTS:
        return 0
    transfer = (
        Transfer.objects.select_related("source", "destination", "created_by")
        .filter(pk=event["data"]["transfer_id"])
        .first()
    )
    if transfer is None or transfer.created_by is None:
        return 0  # e.g. a transfer made by an admin: nobody to notify
    payload = {
        "id": event["event_id"],
        "type": event["type"],
        "created": event["occurred_at"],
        "data": transfer_body(transfer),  # the same shape as GET /v1/transfers/<id>
    }
    endpoints = WebhookEndpoint.objects.filter(client=transfer.created_by, is_active=True)
    created = WebhookDelivery.objects.bulk_create(
        [
            WebhookDelivery(
                endpoint=endpoint,
                event_id=event["event_id"],
                event_type=event["type"],
                payload=payload,
            )
            for endpoint in endpoints
        ],
        ignore_conflicts=True,
    )
    return len(created)


# --- Delivering -------------------------------------------------------------------


def deliver_due(*, now=None, limit: int = 50) -> int:
    """Attempt every delivery that is due. Returns how many attempts were made."""
    attempted = 0
    while attempted < limit and deliver_one(now=now):
        attempted += 1
    return attempted


def deliver_one(*, now=None) -> bool:
    """Attempt the oldest due delivery. Returns False if none is due.

    The delivery row stays locked during the HTTP call, so two senders never
    send it at once (SKIP LOCKED lets them work on different rows). It locks
    only this row, nothing a payment needs.
    """
    now = now or timezone.now()
    with transaction.atomic(durable=True):
        delivery = (
            WebhookDelivery.objects.select_for_update(skip_locked=True)
            .select_related("endpoint")
            .filter(status=DeliveryStatus.PENDING, next_attempt_at__lte=now)
            .order_by("next_attempt_at", "id")
            .first()
        )
        if delivery is None:
            return False
        ok, status_code, error = _post(delivery)
        delivery.attempts += 1
        delivery.last_status_code = status_code
        delivery.last_error = error[:200]
        if ok:
            delivery.status = DeliveryStatus.DELIVERED
            delivery.delivered_at = timezone.now()
        elif delivery.attempts >= MAX_ATTEMPTS:
            delivery.status = DeliveryStatus.FAILED
        else:
            delivery.next_attempt_at = timezone.now() + RETRY_DELAYS[delivery.attempts - 1]
        delivery.save()
    return True


def _post(delivery: WebhookDelivery) -> tuple[bool, int | None, str]:
    endpoint = delivery.endpoint
    if not endpoint.is_active:
        return False, None, "endpoint_disabled"
    try:
        check_webhook_url(endpoint.url)  # again: DNS may have changed since registration
    except UnsafeWebhookUrl as error:
        return False, None, f"blocked: {error}"

    body = json.dumps(delivery.payload, separators=(",", ":")).encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "SikaLedger-Webhooks/1",
        "Sika-Event-Id": str(delivery.event_id),
        "Sika-Event-Type": delivery.event_type,
        signing.HEADER: signing.sign(endpoint.secret, body),  # signed per attempt: fresh time
    }
    try:
        response = httpx.post(
            endpoint.url,
            content=body,
            headers=headers,
            timeout=settings.WEBHOOK_TIMEOUT,
            follow_redirects=False,  # a redirect could lead to a private address
        )
    except httpx.TimeoutException:
        return False, None, "timeout"
    except httpx.HTTPError as error:
        return False, None, f"network_error:{type(error).__name__}"
    if 200 <= response.status_code < 300:
        return True, response.status_code, ""
    return False, response.status_code, f"http_{response.status_code}"
