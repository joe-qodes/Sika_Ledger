from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views

app_name = "customers"

urlpatterns = [
    path("", views.home, name="home"),
    path("sign-in/", views.SignInView.as_view(), name="sign_in"),
    path("sign-out/", LogoutView.as_view(next_page="customers:sign_in"), name="sign_out"),
    path("send/", views.send, name="send"),
    path("send/confirm/", views.send_confirm, name="send_confirm"),
    path("cash-out/", views.cash_out, name="cash_out"),
    path("cash-out/confirm/", views.cash_out_confirm, name="cash_out_confirm"),
    path("transfers/<uuid:transfer_id>/", views.transfer, name="transfer"),
]
