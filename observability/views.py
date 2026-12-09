"""GET /metrics for Prometheus (Bit 13).

Protected by a bearer token when METRICS_TOKEN is set: metrics reveal
volumes, error rates and internal names (threat model: information disclosure).
"""

import hmac

from django.conf import settings
from django.http import HttpResponse
from prometheus_client import REGISTRY, CollectorRegistry, generate_latest, multiprocess
from prometheus_client.exposition import CONTENT_TYPE_LATEST

from .metrics import DatabaseCollector, multiprocess_dir


def metrics(request):
    token = settings.METRICS_TOKEN
    if token:
        sent = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(sent.encode(), token.encode()):
            return HttpResponse(status=401)

    # HTTP metrics: under gunicorn each worker process counts separately, and
    # prometheus_client adds them up from files in PROMETHEUS_MULTIPROC_DIR.
    if multiprocess_dir():
        process_registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(process_registry)
    else:
        process_registry = REGISTRY
    database_registry = CollectorRegistry()
    database_registry.register(DatabaseCollector())

    body = generate_latest(process_registry) + generate_latest(database_registry)
    return HttpResponse(body, content_type=CONTENT_TYPE_LATEST)
