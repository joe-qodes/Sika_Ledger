"""Per-request observability: request id, one JSON log line, HTTP metrics (Bit 13)."""

import logging
import time

from .context import new_request_id, request_id
from .metrics import HTTP_DURATION, HTTP_REQUESTS

logger = logging.getLogger("sika.request")
HEADER = "X-Request-ID"


class ObservabilityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        rid = new_request_id(request.headers.get(HEADER))
        token = request_id.set(rid)
        started = time.perf_counter()
        status = 500
        try:
            response = self.get_response(request)
            status = response.status_code
            response[HEADER] = rid  # the client can quote it in a support ticket
            return response
        finally:
            duration = time.perf_counter() - started
            match = getattr(request, "resolver_match", None)
            route = match.route if match else "unmatched"  # a pattern, never the raw path
            if route != "metrics":  # Prometheus scraping itself is just noise
                HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
                HTTP_DURATION.labels(request.method, route).observe(duration)
                user = getattr(request, "user", None)  # DRF copies the API client here
                logger.info(
                    "request",
                    extra={
                        "method": request.method,
                        "route": route,
                        "status": status,
                        "duration_ms": round(duration * 1000, 1),
                        "client_id": getattr(user, "pk", None),
                    },
                )
            request_id.reset(token)
