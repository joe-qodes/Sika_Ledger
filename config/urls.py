from django.contrib import admin
from django.urls import include, path

from ledger.views import health
from observability.views import metrics

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", health, name="health"),
    path("metrics", metrics, name="metrics"),  # for Prometheus (Bit 13)
    # Versioned API: a future breaking change goes under /v2/ while /v1/ keeps working.
    path("v1/", include("api.urls")),
]
