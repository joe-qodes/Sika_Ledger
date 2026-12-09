"""API clients and idempotency records.

The ledger app knows nothing about HTTP; everything about the API lives here.
"""

import hashlib
import secrets

from django.db import models

from ledger.models import JournalEntry

KEY_PREFIX = "sk_"


def hash_api_key(raw_key: str) -> str:
    """SHA-256 of the key. Only this hash is stored, never the key itself."""
    return hashlib.sha256(raw_key.encode()).hexdigest()


class ApiClient(models.Model):
    """An application allowed to call the API, such as a wallet app or a merchant."""

    name = models.CharField(max_length=100, unique=True)
    key_hash = models.CharField(max_length=64, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # DRF's IsAuthenticated permission checks request.user.is_authenticated.
    is_authenticated = True

    @classmethod
    def create_with_key(cls, name: str) -> tuple["ApiClient", str]:
        """Create a client and return it with its raw key, which is shown only once."""
        raw_key = KEY_PREFIX + secrets.token_urlsafe(32)  # 256 bits of randomness
        client = cls.objects.create(name=name, key_hash=hash_api_key(raw_key))
        return client, raw_key

    def __str__(self) -> str:
        return self.name


class IdempotencyRecord(models.Model):
    """The stored outcome of one request, so a retry gets the same answer (ADR-0007).

    Created and completed inside the same transaction as the ledger entry, so a
    committed record always has its response; an interrupted request leaves no record.
    """

    client = models.ForeignKey(ApiClient, on_delete=models.PROTECT)
    key = models.CharField(max_length=255)
    # SHA-256 of the request (path + body), to detect a key reused for a different request.
    request_fingerprint = models.CharField(max_length=64)
    # Null only while the request is in progress, inside its own uncommitted transaction.
    response_status = models.PositiveSmallIntegerField(null=True)
    response_body = models.JSONField(null=True)
    entry = models.ForeignKey(JournalEntry, null=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Keys are scoped per client: two clients may use the same key string.
            models.UniqueConstraint(
                fields=["client", "key"], name="idempotency_key_unique_per_client"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.client} / {self.key} -> {self.response_status}"
