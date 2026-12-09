from django.contrib import admin
from django.urls import include, path

from ledger.views import health

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", health, name="health"),
    # Versioned API: a future breaking change goes under /v2/ while /v1/ keeps working.
    path("v1/", include("api.urls")),
]
