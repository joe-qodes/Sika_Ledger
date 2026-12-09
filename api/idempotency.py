"""Idempotency keys: a retried request is processed at most once (INV-5, ADR-0007).

A phone sends "pay Kofi GHS 30", the network drops, and the phone retries. Was
the first request processed? The client can't know. With an idempotency key,
it doesn't need to: the same key always gets the same result, and money moves
at most once.

How it works, in one database transaction:

1. INSERT a record for (client, key) ... ON CONFLICT DO NOTHING.
   - Inserted: this request is the first; go on to step 2.
   - Conflict with a committed record: it's a retry; return the stored response.
   - Conflict with a record still in progress in another transaction:
     PostgreSQL makes this INSERT wait until that transaction ends. If it
     commits, this becomes a retry; if it rolls back, this insert goes ahead.
2. Run the operation (e.g. record the ledger entry).
3. Save the response in the record.
4. COMMIT: the entry and the record become visible together, or not at all.

A crash anywhere before COMMIT rolls back both, so the key is free to retry.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass

from django.db import connection, transaction

from .models import ApiClient, IdempotencyRecord


@dataclass
class Outcome:
    status: int
    body: dict
    # The transfer this key created, if any. On a retry the caller looks at the
    # transfer's CURRENT state (and may resume it), rather than only replaying text.
    transfer_id: object | None = None
    replayed: bool = False


class KeyReusedForDifferentRequest(Exception):
    """The same key was sent with a different request: a client bug, never a retry."""


def fingerprint(path: str, body: dict) -> str:
    """A hash of the request. Key order and spacing in the JSON don't matter."""
    canonical = json.dumps({"path": path, "body": body}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def run_once(
    client: ApiClient, key: str, request_fingerprint: str, operation: Callable[[], Outcome]
) -> Outcome:
    """Run `operation` at most once per (client, key); replay its outcome on retries."""
    with transaction.atomic(durable=True):
        record_id = _claim(client, key, request_fingerprint)
        if record_id is None:
            return _replay(client, key, request_fingerprint)

        outcome = operation()
        IdempotencyRecord.objects.filter(pk=record_id).update(
            response_status=outcome.status,
            response_body=outcome.body,
            transfer_id=outcome.transfer_id,
        )
        return outcome


def _claim(client: ApiClient, key: str, request_fingerprint: str) -> int | None:
    """Insert the record; return its id, or None if this key already has one.

    Raw SQL, because Django's ORM can't express INSERT ... ON CONFLICT DO
    NOTHING RETURNING id, and the RETURNING part is what tells us who won.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO api_idempotencyrecord (client_id, key, request_fingerprint, created_at)
            VALUES (%s, %s, %s, now())
            ON CONFLICT (client_id, key) DO NOTHING
            RETURNING id
            """,
            [client.pk, key, request_fingerprint],
        )
        row = cursor.fetchone()
    return row[0] if row else None


def _replay(client: ApiClient, key: str, request_fingerprint: str) -> Outcome:
    record = IdempotencyRecord.objects.get(client=client, key=key)
    if record.request_fingerprint != request_fingerprint:
        raise KeyReusedForDifferentRequest(key)
    return Outcome(record.response_status, record.response_body, record.transfer_id, replayed=True)
