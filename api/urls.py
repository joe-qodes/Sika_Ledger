from django.urls import path

from .views import AccountDetailView, TransferListView

urlpatterns = [
    path("transfers", TransferListView.as_view(), name="transfers"),
    path("accounts/<str:code>", AccountDetailView.as_view(), name="account-detail"),
]
