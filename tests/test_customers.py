"""The customer web app (Bit 15, ADR-0018): sign-in, ownership, sending, cashing out."""

import uuid
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import Client
from django.urls import reverse

from customers.models import CustomerRequest
from customers.services import InvalidInput, parse_amount, register_customer
from ledger.services import Line, post_entry
from providers.models import Payout
from security.models import AuditEvent
from tests.conftest import KOFI
from transfers.models import Transfer

PASSWORD = "correct horse battery staple"


@pytest.fixture
def people(db):
    from ledger.models import Account, AccountKind

    Account.objects.create(
        code="settlement:agent-network", name="Agents", kind=AccountKind.SETTLEMENT
    )
    ama = register_customer("0241112222", "Ama Mensah", PASSWORD)
    kofi = register_customer("0551234567", "Kofi Boateng", PASSWORD)
    post_entry(
        "cash in", [Line("settlement:agent-network", -10_000), Line(ama.wallet.code, 10_000)]
    )
    return {"ama": ama, "kofi": kofi}


@pytest.fixture
def ama(people):
    client = Client()
    client.force_login(people["ama"].user)
    return client


def balance(customer):
    customer.wallet.refresh_from_db()
    return customer.wallet.balance


def sign_in(phone, password=PASSWORD, client=None):
    client = client or Client()
    return client, client.post(
        reverse("customers:sign_in"), {"username": phone, "password": password}
    )


def send(client, phone="0551234567", amount="30.00", token=None, note=""):
    data = {"token": token or uuid.uuid4(), "phone": phone, "amount": amount, "note": note}
    return client.post(reverse("customers:send_confirm"), data)


# --- Signing in ---------------------------------------------------------------------------


def test_sign_in_with_phone_and_password(people):
    client, response = sign_in("024 111 2222")  # spaces are fine

    assert response.status_code == 302
    page = client.get(reverse("customers:home")).content.decode()
    assert "GHS 100.00" in page
    assert "Hello, Ama" in page


def test_international_format_works(people):
    _, response = sign_in("+233241112222")
    assert response.status_code == 302


def test_pages_require_signing_in(people):
    response = Client().get(reverse("customers:send"))
    assert response.status_code == 302
    assert reverse("customers:sign_in") in response["Location"]


def test_staff_accounts_cannot_use_the_customer_app(people):
    get_user_model().objects.create_user("admin", password=PASSWORD, is_staff=True)

    _, response = sign_in("admin")

    assert response.status_code == 200  # the form again, with an error
    assert "_auth_user_id" not in response.wsgi_request.session


def test_repeated_failures_lock_the_phone_even_with_the_right_password(people, settings):
    settings.SIGN_IN_FAILURE_LIMITS = (3, 100, 900)
    for _ in range(3):
        _, response = sign_in("0241112222", "wrong")
        assert "Please enter a correct" in response.content.decode()

    _, response = sign_in("0241112222")  # the RIGHT password, too late

    assert "Too many failed sign-in attempts" in response.content.decode()
    assert AuditEvent.objects.filter(action="customer.sign_in_failed").count() == 3
    assert AuditEvent.objects.filter(action="customer.sign_in_locked").count() == 1
    assert PASSWORD not in str(list(AuditEvent.objects.values()))  # never the password


def test_one_address_trying_many_phones_is_stopped(people, settings):
    settings.SIGN_IN_FAILURE_LIMITS = (100, 3, 900)
    for phone in ["0200000001", "0200000002", "0200000003"]:
        sign_in(phone, "Password123")

    _, response = sign_in("0241112222")  # a real customer, same address

    assert "Too many failed sign-in attempts" in response.content.decode()


def test_the_form_does_not_reveal_who_has_a_wallet(people):
    _, unknown = sign_in("0209999999", "wrong")
    _, known = sign_in("0241112222", "wrong")

    def error(response):
        return response.context["form"].non_field_errors()

    assert error(unknown) == error(known)


def test_sign_out_needs_a_post(ama):
    assert ama.get(reverse("customers:sign_out")).status_code == 405  # a link can't sign you out
    ama.post(reverse("customers:sign_out"))
    assert ama.get(reverse("customers:home")).status_code == 302


# --- Sending money ------------------------------------------------------------------------


def test_step_one_only_shows_a_confirmation(ama, people):
    response = ama.post(
        reverse("customers:send"),
        {"token": uuid.uuid4(), "phone": "0551234567", "amount": "30", "note": ""},
    )

    page = response.content.decode()
    assert "Send <strong>GHS 30.00</strong> to <strong>Kofi B.</strong>" in page
    assert "Boateng" not in page  # enough to recognise, not the full name
    assert Transfer.objects.count() == 0  # nothing has moved yet


def test_confirming_sends_the_money(ama, people):
    response = send(ama)

    transfer = Transfer.objects.get()
    assert response["Location"] == reverse("customers:transfer", args=[transfer.id])
    assert transfer.state == "completed"
    assert (balance(people["ama"]), balance(people["kofi"])) == (7_000, 3_000)


def test_a_double_submitted_form_sends_once(ama, people):
    token = uuid.uuid4()
    first = send(ama, token=token)
    second = send(ama, token=token)  # double click, or refresh after a slow answer

    assert first["Location"] == second["Location"]
    assert Transfer.objects.count() == 1
    assert balance(people["ama"]) == 7_000


@pytest.mark.parametrize(
    "phone, amount, message",
    [
        ("0241112222", "30", "to yourself"),
        ("0209999999", "30", "no Sika wallet"),
        ("0551234567", "-5", "more than zero"),
        ("0551234567", "1.005", "2 decimal places"),
        ("0551234567", "1e40", "like 25 or 12.50"),
        ("12", "30", "10-digit"),
    ],
)
def test_the_confirm_step_checks_everything_again(ama, people, phone, amount, message):
    # The confirm form's hidden fields come back from the browser, so they can be edited.
    response = send(ama, phone=phone, amount=amount)

    assert message in response.content.decode()
    assert Transfer.objects.count() == 0


def test_not_enough_money_is_explained(ama, people):
    response = send(ama, amount="500")

    page = ama.get(response["Location"]).content.decode()
    assert "Failed" in page
    assert "enough money" in page
    assert balance(people["ama"]) == 10_000


def test_forms_need_the_csrf_token(people):
    client = Client(enforce_csrf_checks=True)
    client.force_login(people["ama"].user)

    response = send(client)

    assert response.status_code == 403  # another site can't make Ama's browser send money
    assert Transfer.objects.count() == 0


# --- Who can see what -------------------------------------------------------------------------


def test_the_recipient_sees_an_incoming_transfer(ama, people):
    location = send(ama)["Location"]
    kofi = Client()
    kofi.force_login(people["kofi"].user)

    page = kofi.get(location).content.decode()
    assert "You received" in page
    assert "+GHS 30.00" in kofi.get(reverse("customers:home")).content.decode()


def test_nobody_else_can_see_a_transfer(ama, people):
    location = send(ama)["Location"]
    abena = register_customer("0207654321", "Abena Owusu", PASSWORD)
    other = Client()
    other.force_login(abena.user)

    assert other.get(location).status_code == 404  # same as a transfer that doesn't exist


# --- Cashing out ------------------------------------------------------------------------------


def test_cash_out_creates_a_payout_and_the_page_follows_it(ama, people, volta):
    data = {
        "token": uuid.uuid4(),
        "provider": "volta-wallet",
        "account_number": KOFI,
        "amount": "20",
    }
    response = ama.post(reverse("customers:cash_out_confirm"), data)

    transfer = Transfer.objects.get()
    assert transfer.state == "reserved"  # the payout worker takes it from here
    assert Payout.objects.get(pk=transfer.pk).account_number == KOFI
    page = ama.get(response["Location"]).content.decode()
    assert 'http-equiv="refresh"' in page  # keeps checking until the transfer is final
    assert "Processing" in page


def test_an_unknown_provider_is_refused(ama, people):
    data = {
        "token": uuid.uuid4(),
        "provider": "not-a-provider",
        "account_number": KOFI,
        "amount": "20",
    }
    response = ama.post(reverse("customers:cash_out_confirm"), data)

    assert response.status_code == 200 and Transfer.objects.count() == 0


# --- Amounts, commands, settings -----------------------------------------------------------


@pytest.mark.parametrize(
    "text, pesewas",
    [("25", 2_500), ("12.5", 1_250), ("0.01", 1), ("1,000.00", 100_000), ("GHS 3", 300)],
)
def test_amounts_are_parsed_exactly(text, pesewas):
    assert parse_amount(text) == pesewas


@pytest.mark.parametrize("text", ["", "abc", "NaN", "Infinity", "0", "0.001"])
def test_bad_amounts_are_refused(text):
    with pytest.raises(InvalidInput):
        parse_amount(text)


@pytest.mark.django_db
def test_register_and_cash_in_commands(monkeypatch):
    monkeypatch.setattr("getpass.getpass", lambda prompt: PASSWORD)
    call_command("register_customer", "0241112222", "Ama Mensah", stdout=StringIO())
    out = StringIO()
    call_command("cash_in", "0241112222", "200", stdout=out)

    assert "Balance: GHS 200.00" in out.getvalue()
    assert AuditEvent.objects.filter(action="customer.registered").exists()


@pytest.mark.django_db
def test_weak_passwords_are_refused(monkeypatch):
    monkeypatch.setattr("getpass.getpass", lambda prompt: "1234")
    with pytest.raises(CommandError, match="too short|too common|numeric"):
        call_command("register_customer", "0241112222", "Ama Mensah", stdout=StringIO())


def test_sessions_expire_after_15_idle_minutes(settings):
    assert settings.SESSION_COOKIE_AGE == 15 * 60
    assert settings.SESSION_SAVE_EVERY_REQUEST  # each request restarts the clock


def test_customer_requests_link_forms_to_transfers(ama, people):
    token = uuid.uuid4()
    send(ama, token=token)
    assert CustomerRequest.objects.get(token=token).transfer == Transfer.objects.get()
