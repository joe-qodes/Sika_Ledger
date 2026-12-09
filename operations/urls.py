from django.urls import path

from . import views

app_name = "operations"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("attention/", views.attention, name="attention"),
    path("search/", views.search, name="search"),
    path("transfers/<uuid:transfer_id>/", views.transfer, name="transfer"),
    path("transfers/<uuid:transfer_id>/check/", views.check_payout, name="check_payout"),
    path("webhooks/<int:delivery_id>/retry/", views.retry_webhook, name="retry_webhook"),
    path("audit/", views.audit_log, name="audit"),
]
