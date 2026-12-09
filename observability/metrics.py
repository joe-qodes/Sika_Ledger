"""Prometheus metrics (Bit 13, ADR-0015).

Two kinds:

1. HTTP metrics, counted by the API process as requests happen:
     sika_http_requests_total{method, route, status}
     sika_http_request_duration_seconds{method, route}   (a histogram: gives p50/p95/p99)

   `route` is the URL PATTERN ("v1/transfers/<uuid:transfer_id>"), never the
   actual path. Each label value creates a separate time series; real paths
   with UUIDs would create millions ("cardinality explosion") and sink Prometheus.

2. Business metrics, read FROM THE DATABASE when Prometheus scrapes:
     transfers by state, payouts by status, outbox backlog, webhook backlog,
     money in suspense, open reconciliation breaks.
   The workers (relay, consumers, recovery) run as separate processes in
   separate containers; the database is the one place that sees all their work.
"""

import os

from django.db import connection
from prometheus_client import Counter, Histogram
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

HTTP_REQUESTS = Counter(
    "sika_http_requests_total", "HTTP requests handled", ["method", "route", "status"]
)
HTTP_DURATION = Histogram(
    "sika_http_request_duration_seconds",
    "Time to handle an HTTP request",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


class DatabaseCollector:
    """Computes business metrics with a few cheap queries at scrape time."""

    def collect(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT state, count(*) FROM transfers_transfer GROUP BY state")
            by_state = dict(cursor.fetchall())

            cursor.execute("SELECT status, count(*) FROM providers_payout GROUP BY status")
            payouts = dict(cursor.fetchall())

            cursor.execute(
                """SELECT count(*), coalesce(extract(epoch FROM now() - min(created_at)), 0)
                   FROM messaging_outboxmessage WHERE published_at IS NULL"""
            )
            outbox_pending, outbox_age = cursor.fetchone()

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
                """SELECT coalesce(sum(breaks_found), 0) FROM reconciliation_reconciliationrun r
                   WHERE id IN (SELECT max(id) FROM reconciliation_reconciliationrun
                                GROUP BY provider)"""
            )
            open_breaks = cursor.fetchone()[0]

        # Final states never change again, so their counts only grow: a true counter.
        finished = CounterMetricFamily(
            "sika_transfers_finished", "Transfers that reached a final state", labels=["state"]
        )
        in_state = GaugeMetricFamily(
            "sika_transfers_in_state", "Transfers currently in each state", labels=["state"]
        )
        for state in ("initiated", "reserved", "completed", "failed", "reversed"):
            count = by_state.get(state, 0)
            in_state.add_metric([state], count)
            if state in ("completed", "failed", "reversed"):
                finished.add_metric([state], count)
        yield finished
        yield in_state

        payout_gauge = GaugeMetricFamily("sika_payouts", "Payouts by status", labels=["status"])
        for status in ("pending", "unknown", "accepted", "rejected", "needs_review"):
            payout_gauge.add_metric([status], payouts.get(status, 0))
        yield payout_gauge

        yield GaugeMetricFamily(
            "sika_outbox_unpublished", "Outbox messages not yet relayed", value=outbox_pending
        )
        yield GaugeMetricFamily(
            "sika_outbox_oldest_unpublished_seconds",
            "Age of the oldest unrelayed message (relay lag)",
            value=float(outbox_age),
        )
        webhook_gauge = GaugeMetricFamily(
            "sika_webhook_deliveries", "Webhook deliveries by status", labels=["status"]
        )
        for status in ("pending", "delivered", "failed"):
            webhook_gauge.add_metric([status], webhooks.get(status, 0))
        yield webhook_gauge
        yield GaugeMetricFamily(
            "sika_suspense_balance_pesewas", "Money in flight (suspense account)", value=suspense
        )
        yield GaugeMetricFamily(
            "sika_reconciliation_open_breaks",
            "Breaks in the latest reconciliation run per provider",
            value=open_breaks,
        )


def multiprocess_dir() -> str | None:
    """Set when running under gunicorn with several worker processes."""
    return os.environ.get("PROMETHEUS_MULTIPROC_DIR")
