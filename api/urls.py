from django.urls import path

from .views import AccountDetailView, TransferDetailView, TransferListView

urlpatterns = [
    path("transfers", TransferListView.as_view(), name="transfers"),
    path("transfers/<uuid:transfer_id>", TransferDetailView.as_view(), name="transfer-detail"),
    path("accounts/<str:code>", AccountDetailView.as_view(), name="account-detail"),
]
