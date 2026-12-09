"""Customer actions (Bit 15). The web views only call these.

Money moves through exactly the same services as the API: create_transfer /
create_payout_transfer, then advance_transfer. So the web app inherits the
state machine, velocity rules, the payout worker and recovery, unchanged.
"""

import re
import uuid
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q

from ledger.models import Account, AccountKind
from providers.payouts import advance_transfer, create_payout_transfer
from transfers.models import Transfer
from transfers.services import create_transfer

from .models import Customer, CustomerRequest

PHONE = re.compile(r"^0[0-9]{9}$")  # Ghana: 10 digits, starting with 0
MAX_AMOUNT = 100_000_000  # GHS 1,000,000.00: far above any velocity limit


class InvalidInput(ValueError):
    """Something the customer typed can't be used; the message is safe to show them."""


# --- Registration (done by an agent or operator, not self-service) -------------------------


def normalise_phone(text: str) -> str:
    phone = re.sub(r"[\s-]", "", text or "")
    if phone.startswith("+233"):
        phone = "0" + phone[4:]
    if not PHONE.match(phone):
        raise InvalidInput("Enter a 10-digit phone number, like 0241234567.")
    return phone


@transaction.atomic
def register_customer(phone: str, full_name: str, password: str) -> Customer:
    phone = normalise_phone(phone)
    first, _, last = full_name.strip().partition(" ")
    user = get_user_model().objects.create_user(
        username=phone, password=password, first_name=first, last_name=last
    )
    wallet = Account.objects.create(
        code=f"wallet:{phone}", name=full_name.strip(), kind=AccountKind.CUSTOMER_WALLET
    )
    return Customer.objects.create(user=user, wallet=wallet)


# --- Reading ---------------------------------------------------------------------------------


def parse_amount(text: str) -> int:
    """'12.5' -> 1250 pesewas. Decimal, never float; at most 2 decimal places."""
    cleaned = (text or "").replace(",", "").strip().removeprefix("GHS").strip()
    try:
        value = Decimal(cleaned)
        if not value.is_finite():
            raise InvalidOperation
        exact = value == value.quantize(Decimal("0.01"))  # huge exponents raise here too
    except InvalidOperation:
        raise InvalidInput("Enter an amount like 25 or 12.50.") from None
    if not exact:
        raise InvalidInput("Amounts can have at most 2 decimal places.")
    pesewas = int(value * 100)
    if pesewas <= 0:
        raise InvalidInput("The amount must be more than zero.")
    if pesewas > MAX_AMOUNT:
        raise InvalidInput("That amount is too large.")
    return pesewas


def find_recipient(phone_text: str, sender: Customer) -> Customer:
    phone = normalise_phone(phone_text)
    if phone == sender.phone:
        raise InvalidInput("You can't send money to yourself.")
    recipient = (
        Customer.objects.select_related("user", "wallet").filter(user__username=phone).first()
    )
    if recipient is None:
        raise InvalidInput("There is no Sika wallet for that number.")
    return recipient


def display_name(customer: Customer) -> str:
    """'Kofi B.': enough to confirm the right person, without the full name."""
    first, last = customer.user.first_name, customer.user.last_name
    return f"{first} {last[:1]}." if last else first


def history(customer: Customer, limit: int = 20):
    wallet = customer.wallet
    return (
        Transfer.objects.filter(Q(source=wallet) | Q(destination=wallet))
        .select_related("source", "destination")
        .order_by("-created_at")[:limit]
    )


def get_own_transfer(customer: Customer, transfer_id) -> Transfer | None:
    """A transfer the customer sent or received; anyone else's is 'not found'."""
    wallet = customer.wallet
    return (
        Transfer.objects.filter(Q(source=wallet) | Q(destination=wallet), pk=transfer_id)
        .select_related("source", "destination")
        .first()
    )


# --- Moving money ------------------------------------------------------------------------------


def send_to_wallet(
    customer: Customer, token: uuid.UUID, recipient: Customer, amount: int, note: str
):
    return _submit(
        customer,
        token,
        lambda: create_transfer(
            source=customer.wallet.code,  # ALWAYS the signed-in customer's own wallet
            destination=recipient.wallet.code,
            amount=amount,
            currency="GHS",
            description=note or f"To {display_name(recipient)}",
        ),
    )


def cash_out(customer: Customer, token: uuid.UUID, provider: str, account_number: str, amount: int):
    return _submit(
        customer,
        token,
        lambda: create_payout_transfer(
            source=customer.wallet.code,
            provider=provider,
            account_number=account_number,
            amount=amount,
            currency="GHS",
            description=f"Cash out to {provider} {account_number}",
        ),
    )


def _submit(customer, token, create) -> Transfer:
    """Create the transfer and its form token in ONE commit, then move it forward."""
    try:
        with transaction.atomic():
            transfer = create()
            CustomerRequest.objects.create(customer=customer, token=token, transfer=transfer)
    except IntegrityError:
        # This form was already submitted (double click, refresh, retry): the
        # unique token rolled back our second transfer. Use the first one.
        earlier = CustomerRequest.objects.filter(customer=customer, token=token).first()
        if earlier is None:
            raise  # a different rule was broken: never hide it
        transfer = earlier.transfer
    # Like the API: safe to call again, it resumes whatever is unfinished.
    return advance_transfer(transfer.id)
