"""Audit log and rate-limit counters (Bit 12, ADR-0014)."""

from django.db import models


class AuditEvent(models.Model):
    """Who did what, when, from where. Append-only AND hash-chained.

    Append-only (a DB trigger) stops our application changing history.
    The hash chain lets anyone DETECT a change made by someone who could
    bypass the trigger, e.g. a database administrator:

        hash = SHA-256(previous hash + this event's contents)

    Changing or deleting any event breaks every link after it.
    """

    occurred_at = models.DateTimeField()
    actor = models.CharField(max_length=100)  # "api_client:3", "cli", "recovery-job"
    action = models.CharField(max_length=100)  # "webhook_endpoint.created", "auth.failed"
    target = models.CharField(max_length=200, blank=True)
    ip = models.GenericIPAddressField(null=True)
    details = models.JSONField(default=dict)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64, unique=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.occurred_at:%Y-%m-%d %H:%M:%S} {self.actor} {self.action} {self.target}"


class RateLimitCounter(models.Model):
    """Requests per key per time window (fixed window)."""

    key = models.CharField(max_length=150)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["key", "window_start"], name="ratelimit_one_row")
        ]
