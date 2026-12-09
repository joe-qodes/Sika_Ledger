"""Webhook endpoints and deliveries (Bit 11, ADR-0013)."""

import secrets

from django.db import models
from django.db.models import Q
from django.utils import timezone


class WebhookEndpoint(models.Model):
    """A URL where a client wants to hear about its transfers."""

    client = models.ForeignKey("api.ApiClient", on_delete=models.PROTECT, related_name="webhooks")
    url = models.URLField(max_length=500)
    # Unlike API keys (stored hashed, Bit 5), this secret must be stored as-is:
    # we need it to COMPUTE signatures, not just to check them.
    # Encrypting it at rest is part of Bit 12's secrets handling.
    secret = models.CharField(max_length=100, editable=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def new_secret() -> str:
        return "whsec_" + secrets.token_urlsafe(32)

    def __str__(self):
        return f"{self.client} -> {self.url}"


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pending"  # waiting for its (next) attempt
    DELIVERED = "delivered", "Delivered"  # the client answered 2xx
    FAILED = "failed", "Failed"  # every attempt failed: given up


class WebhookDelivery(models.Model):
    """One event to send to one endpoint, retried until delivered or given up."""

    endpoint = models.ForeignKey(
        WebhookEndpoint, on_delete=models.PROTECT, related_name="deliveries"
    )
    event_id = models.UUIDField()  # the outbox event's id; also sent to the client
    event_type = models.CharField(max_length=100)
    payload = models.JSONField()
    status = models.CharField(
        max_length=16, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_status_code = models.PositiveIntegerField(null=True)
    last_error = models.CharField(max_length=200, blank=True)
    delivered_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # A redelivered event never creates a second delivery.
            models.UniqueConstraint(
                fields=["endpoint", "event_id"], name="delivery_once_per_event"
            ),
            models.CheckConstraint(
                condition=Q(status__in=DeliveryStatus.values), name="delivery_status_valid"
            ),
        ]
        indexes = [
            models.Index(
                fields=["next_attempt_at"],
                condition=Q(status="pending"),
                name="delivery_due_idx",
            )
        ]

    def __str__(self):
        return f"{self.event_type} -> {self.endpoint.url} ({self.status})"
