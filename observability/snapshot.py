"""The system's state in numbers, from a few cheap queries (Bit 16).

ONE place computes these, and both Prometheus (/metrics) and the staff
dashboard (/ops/) read them. Two copies of a query drift apart, and then
the dashboard and the alerts disagree about the same system.
"""

from django.db import connection

TRANSFER_STATES = ("initiated", "reserved", "completed", "failed", "reversed")
PAYOUT_STATUSES = ("pending", "unknown", "accepted", "rejected", "needs_review")
DELIVERY_STATUSES = ("pending", "delivered", "failed")


def snapshot() -> dict:
    with connection.cursor() as cursor:
        cursor.execute("SELECT state, count(*) FROM transfers_transfer GROUP BY state")
        transfers = dict(cursor.fetchall())

        cursor.execute("SELECT status, count(*) FROM providers_payout GROUP BY status")
        payouts = dict(cursor.fetchall())

        cursor.execute(
            """SELECT count(*), coalesce(extract(epoch FROM now() - min(created_at)), 0)
               FROM messaging_outboxmessage WHERE published_at IS NULL"""
        )
        outbox_unpublished, outbox_lag = cursor.fetchone()

        cursor.execute("SELECT status, count(*) FROM webhooks_webhookdelivery GROUP BY status")
        webhooks = dict(cursor.fetchall())

        # All suspense shards together (Bit 13 sharded the one hot account into 16).
        cursor.execute(
            "SELECT coalesce(sum(balance), 0) FROM ledger_account "
            "WHERE kind = 'suspense' AND code LIKE %s",
            ["suspense:transfers%"],
        )
        suspense = cursor.fetchone()[0]

        cursor.execute(
            """SELECT coalesce(sum(breaks_found), 0) FROM reconciliation_reconciliationrun
               WHERE id IN (SELECT max(id) FROM reconciliation_reconciliationrun
                            GROUP BY provider)"""
        )
        open_breaks = cursor.fetchone()[0]

    return {
        "transfers": {s: transfers.get(s, 0) for s in TRANSFER_STATES},
        "payouts": {s: payouts.get(s, 0) for s in PAYOUT_STATUSES},
        "outbox_unpublished": outbox_unpublished,
        "outbox_lag_seconds": float(outbox_lag),
        "webhooks": {s: webhooks.get(s, 0) for s in DELIVERY_STATUSES},
        "suspense_balance": suspense,
        "open_breaks": open_breaks,
    }
