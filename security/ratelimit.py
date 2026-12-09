"""Rate limiting API clients (Bit 12, ADR-0014).

Why: a buggy client in a retry loop, or a stolen API key, shouldn't be able
to flood us, slow everyone else down, or drain a wallet at machine speed.

How: a FIXED WINDOW counter in PostgreSQL, shared by every server process.

    INSERT ... ON CONFLICT (key, window) DO UPDATE SET count = count + 1 RETURNING count

One atomic statement counts AND reads, so two simultaneous requests can't
both see "59" and both get in. It's the same race we fixed in Bit 4,
solved here by letting the database do the arithmetic.

Known trade-offs:
- Fixed windows allow a burst of up to 2x the limit across a window boundary
  (60 at 12:00:59, 60 more at 12:01:00). A sliding window or token bucket smooths that.
- One database write per request. At high volume this belongs in Redis, or at
  the API gateway (Bit 13).
"""

from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone
from rest_framework.throttling import BaseThrottle


def hit(key: str, window_seconds: int, now=None) -> tuple[int, int]:
    """Count one request. Returns (requests so far in this window, seconds until it resets)."""
    now = now or timezone.now()
    window_start, epoch = _window(now, window_seconds)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO security_ratelimitcounter (key, window_start, count)
            VALUES (%s, %s, 1)
            ON CONFLICT (key, window_start)
            DO UPDATE SET count = security_ratelimitcounter.count + 1
            RETURNING count
            """,
            [key, window_start],
        )
        count = cursor.fetchone()[0]
    return count, window_seconds - (epoch % window_seconds)


def peek(key: str, window_seconds: int, now=None) -> int:
    """How many hits this window has so far, WITHOUT counting one (Bit 15: sign-in lockout)."""
    window_start, _ = _window(now or timezone.now(), window_seconds)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count FROM security_ratelimitcounter WHERE key = %s AND window_start = %s",
            [key, window_start],
        )
        row = cursor.fetchone()
    return row[0] if row else 0


def _window(now, window_seconds):
    epoch = int(now.timestamp())
    return now - timedelta(seconds=epoch % window_seconds, microseconds=now.microsecond), epoch


def prune(older_than=timedelta(hours=1)) -> int:
    """Delete finished windows."""
    from .models import RateLimitCounter

    deleted, _ = RateLimitCounter.objects.filter(
        window_start__lt=timezone.now() - older_than
    ).delete()
    return deleted


class ApiClientRateThrottle(BaseThrottle):
    """DRF throttle: separate limits for creating transfers and for everything else."""

    def allow_request(self, request, view):
        client = getattr(request, "user", None)
        if client is None or not getattr(client, "pk", None):
            return True  # unauthenticated requests are refused before this runs
        is_transfer = request.method == "POST" and view.__class__.__name__ == "TransferListView"
        scope = "transfer_create" if is_transfer else "default"
        limit, window = settings.RATE_LIMITS[scope]
        count, self.retry_after = hit(f"client:{client.pk}:{scope}", window)
        if count == limit + 1:  # the first refusal in this window: audit it once, not every time
            from .audit import client_ip, record

            record(
                "ratelimit.exceeded",
                actor=f"api_client:{client.pk}",
                target=scope,
                ip=client_ip(request),
                details={"limit": limit, "window_seconds": window},
            )
        return count <= limit

    def wait(self):
        return self.retry_after
