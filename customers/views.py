"""Customer web app views (Bit 15, ADR-0018). Views only translate HTTP <-> services.

Sending money takes two steps: fill in the form, then confirm. The confirm page
shows who will receive the money (e.g. "Kofi B."), because a wrong digit in a
phone number is the most common way people lose money on mobile money.

The confirm step re-validates EVERYTHING it receives: its hidden fields came
back from the browser, and anything from the browser can be edited.
"""

import uuid
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from notifications.models import Notification
from transfers.models import TransferState

from . import services
from .forms import CashOutForm, PhoneSignInForm, SendForm

FINAL = {TransferState.COMPLETED, TransferState.FAILED, TransferState.REVERSED}


def customer_required(view):
    """Signed in AND a customer: staff users have no wallet, so no customer pages."""

    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        customer = getattr(request.user, "customer", None)
        if customer is None:
            raise Http404
        return view(request, customer, *args, **kwargs)

    return wrapper


class SignInView(LoginView):
    template_name = "customers/sign_in.html"
    authentication_form = PhoneSignInForm
    redirect_authenticated_user = True


@customer_required
def home(request, customer):
    customer.wallet.refresh_from_db()
    return render(
        request,
        "customers/home.html",
        {
            "customer": customer,
            "transfers": services.history(customer),
            "messages_for_me": Notification.objects.filter(
                account_code=customer.wallet.code
            ).order_by("-created_at")[:5],
        },
    )


@customer_required
@require_http_methods(["GET", "POST"])
def send(request, customer):
    """Step 1: the form. On a valid POST, show the confirmation (nothing moves yet)."""
    form = SendForm(request.POST or None, initial={"token": uuid.uuid4()})
    if request.method == "POST" and form.is_valid():
        checked = _check_send(form, customer)
        if checked:
            return render(request, "customers/confirm_send.html", {"form": form, **checked})
    return render(request, "customers/send.html", {"form": form})


@customer_required
@require_POST
def send_confirm(request, customer):
    """Step 2: the customer pressed Confirm. Check everything again, then move the money."""
    form = SendForm(request.POST)
    if not form.is_valid() or not (checked := _check_send(form, customer)):
        return render(request, "customers/send.html", {"form": form})
    transfer = services.send_to_wallet(
        customer,
        form.cleaned_data["token"],
        checked["recipient"],
        checked["amount"],
        form.cleaned_data["note"],
    )
    return redirect("customers:transfer", transfer_id=transfer.id)


def _check_send(form, customer):
    try:
        recipient = services.find_recipient(form.cleaned_data["phone"], customer)
        amount = services.parse_amount(form.cleaned_data["amount"])
    except services.InvalidInput as error:
        form.add_error(None, str(error))
        return None
    return {
        "recipient": recipient,
        "recipient_name": services.display_name(recipient),
        "amount": amount,
    }


@customer_required
@require_http_methods(["GET", "POST"])
def cash_out(request, customer):
    form = CashOutForm(request.POST or None, initial={"token": uuid.uuid4()})
    if request.method == "POST" and form.is_valid():
        amount = _check_amount(form)
        if amount:
            return render(
                request, "customers/confirm_cash_out.html", {"form": form, "amount": amount}
            )
    return render(request, "customers/cash_out.html", {"form": form})


@customer_required
@require_POST
def cash_out_confirm(request, customer):
    form = CashOutForm(request.POST)
    if not form.is_valid() or not (amount := _check_amount(form)):
        return render(request, "customers/cash_out.html", {"form": form})
    transfer = services.cash_out(
        customer,
        form.cleaned_data["token"],
        form.cleaned_data["provider"],
        form.cleaned_data["account_number"],
        amount,
    )
    return redirect("customers:transfer", transfer_id=transfer.id)


def _check_amount(form):
    try:
        return services.parse_amount(form.cleaned_data["amount"])
    except services.InvalidInput as error:
        form.add_error("amount", str(error))
        return None


@customer_required
def transfer(request, customer, transfer_id):
    found = services.get_own_transfer(customer, transfer_id)
    if found is None:
        raise Http404  # someone else's transfer looks exactly like one that doesn't exist
    return render(
        request,
        "customers/transfer.html",
        {
            "transfer": found,
            "outgoing": found.source_id == customer.wallet.pk,
            "finished": found.state in FINAL,
        },
    )
