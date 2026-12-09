from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from ledger.views import health
from observability.views import metrics

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", health, name="health"),
    path("metrics", metrics, name="metrics"),  # for Prometheus (Bit 13)
    # Versioned API: a future breaking change goes under /v2/ while /v1/ keeps working.
    path("v1/", include("api.urls")),
    # The customer web app (Bit 15). The site's front page goes there too.
    path("app/", include("customers.urls")),
    # The staff operations dashboard (Bit 16). Staff sign in through /admin/.
    path("ops/", include("operations.urls")),
    path("", RedirectView.as_view(pattern_name="customers:home", permanent=False)),
]
