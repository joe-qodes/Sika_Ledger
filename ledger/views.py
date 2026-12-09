from django.db import connection
from django.http import JsonResponse


def health(request):
    """Report whether the service can reach its database.

    Load balancers and orchestrators (Docker, Kubernetes) call an endpoint like
    this to decide whether to send traffic to an instance. It returns 503 when
    the database is unreachable, so a broken instance is taken out of rotation.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return JsonResponse({"status": "ok", "database": "ok"})
    except Exception:
        return JsonResponse({"status": "degraded", "database": "unreachable"}, status=503)
