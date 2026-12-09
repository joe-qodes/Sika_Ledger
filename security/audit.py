"""Writing and verifying the hash-chained audit log (Bit 12, ADR-0014).

What deserves an audit event: actions that change who can do what, or that
an investigator would ask about later. Creating API clients, adding or
removing webhook endpoints, failed logins, key rotations, payouts sent to
human review. NOT every transfer: those have their own permanent history.

Never put secrets in an audit event. It's read by more people than the secrets are.
"""

import hashlib
import json

from django.db import connection, transaction
from django.utils import timezone

from .models import AuditEvent

GENESIS = "0" * 64
# Any fixed number: all writers take the same PostgreSQL advisory lock, so
# events are chained one at a time (two writers can't both link to the same "previous").
CHAIN_LOCK = 7_123_001


def record(action: str, *, actor: str, target: str = "", ip=None, details=None) -> AuditEvent:
    details = details or {}
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [CHAIN_LOCK])
        last = AuditEvent.objects.order_by("-id").values_list("hash", flat=True).first()
        event = AuditEvent(
            occurred_at=timezone.now(),
            actor=actor,
            action=action,
            target=target,
            ip=ip,
            details=details,
            prev_hash=last or GENESIS,
        )
        event.hash = compute_hash(event)
        event.save()
        return event


def compute_hash(event: AuditEvent) -> str:
    # Canonical JSON (sorted keys, fixed separators): the same content must
    # always give the same bytes. PostgreSQL's jsonb reorders keys (we met
    # that in Bit 5), so we never hash the stored form as-is.
    content = json.dumps(
        [
            event.prev_hash,
            event.occurred_at.isoformat(),
            event.actor,
            event.action,
            event.target,
            event.ip,
            event.details,
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(content.encode()).hexdigest()


def verify_chain() -> list[str]:
    """Recompute every link. Returns a list of problems (empty = intact)."""
    problems = []
    expected_prev = GENESIS
    for event in AuditEvent.objects.order_by("id").iterator():
        if event.prev_hash != expected_prev:
            problems.append(f"event {event.pk}: previous link broken (an event was removed?)")
        if compute_hash(event) != event.hash:
            problems.append(f"event {event.pk}: contents changed after it was written")
        expected_prev = event.hash
    return problems


def client_ip(request) -> str | None:
    """The caller's address. Behind a proxy this needs a trusted X-Forwarded-For (Bit 13)."""
    return request.META.get("REMOTE_ADDR")
