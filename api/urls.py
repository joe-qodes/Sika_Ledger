from django.urls import path

from .views import (
    AccountDetailView,
    TransferDetailView,
    TransferListView,
    WebhookEndpointDetailView,
    WebhookEndpointListView,
)

urlpatterns = [
    path("transfers", TransferListView.as_view(), name="transfers"),
    path("transfers/<uuid:transfer_id>", TransferDetailView.as_view(), name="transfer-detail"),
    path("accounts/<str:code>", AccountDetailView.as_view(), name="account-detail"),
    path("webhook-endpoints", WebhookEndpointListView.as_view(), name="webhook-endpoints"),
    path(
        "webhook-endpoints/<int:endpoint_id>",
        WebhookEndpointDetailView.as_view(),
        name="webhook-endpoint-detail",
    ),
]
