"""Shared test fixtures (pytest finds this file automatically)."""

import httpx
import pytest

from ledger.models import Account, AccountKind
from ledger.services import Line, post_entry
from provider_sim.client_app import create_client_app
from provider_sim.server import BackgroundProvider, BackgroundServer


@pytest.fixture(autouse=True)
def _plain_http_test_client(settings):
    """With DEBUG off (as in CI), Django redirects http to https. The test client
    speaks http, so the redirect is switched off here; `check --deploy` in CI
    makes sure it stays on in production."""
    settings.SECURE_SSL_REDIRECT = False


@pytest.fixture
def accounts(db):
    """A small set of accounts used across tests: two wallets, a settlement account, fees."""
    return {
        "ama": Account.objects.create(
            code="wallet:ama", name="Ama Mensah", kind=AccountKind.CUSTOMER_WALLET
        ),
        "kofi": Account.objects.create(
            code="wallet:kofi", name="Kofi Boateng", kind=AccountKind.CUSTOMER_WALLET
        ),
        "agents": Account.objects.create(
            code="settlement:agent-network", name="Agent network", kind=AccountKind.SETTLEMENT
        ),
        "fees": Account.objects.create(
            code="fees:transfer", name="Transfer fees", kind=AccountKind.FEE_REVENUE
        ),
    }


@pytest.fixture
def ama_has_100(accounts):
    """The accounts above, with GHS 100.00 cashed in to Ama."""
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])
    return accounts


KOFI = "0241234567"  # Kofi's number at the simulated provider


@pytest.fixture
def provider():
    """A simulated provider (volta-wallet) on a real localhost port, with two customers."""
    provider = BackgroundProvider().start()
    httpx.post(f"{provider.base_url}/_accounts", json={"number": KOFI, "name": "Kofi"})
    httpx.post(
        f"{provider.base_url}/_accounts",
        json={"number": "0200000000", "name": "Blocked", "blocked": True},
    )
    yield provider
    provider.stop()


@pytest.fixture
def volta(provider, settings):
    """Point our "volta-wallet" provider at the simulator, with quick timeouts and no waits."""
    settings.PROVIDERS = {"volta-wallet": {"base_url": provider.base_url, "currency": "GHS"}}
    settings.PAYOUT_CLIENT_OPTIONS = {"timeout": 0.3, "max_attempts": 2, "backoff_base": 0}
    return provider


@pytest.fixture
def receiver(settings):
    settings.WEBHOOK_ALLOW_HTTP = True  # the receiver is plain http on 127.0.0.1
    settings.WEBHOOK_ALLOW_PRIVATE_HOSTS = True
    settings.WEBHOOK_TIMEOUT = 0.5
    server = BackgroundServer(create_client_app()).start()
    yield server
    server.stop()


def configure(receiver, **config):
    httpx.put(f"{receiver.base_url}/_config", json=config).raise_for_status()


@pytest.fixture
def merchant(receiver, ama_has_100):
    """An API client with a registered webhook endpoint; the receiver knows the secret."""
    from api.models import ApiClient
    from tests.test_api import make_http_client

    _, raw_key = ApiClient.create_with_key("merchant")
    http = make_http_client(raw_key)
    response = http.post(
        "/v1/webhook-endpoints", {"url": f"{receiver.base_url}/webhooks"}, format="json"
    )
    assert response.status_code == 201
    configure(receiver, secret=response.json()["secret"])
    return http


@pytest.fixture(autouse=True)
def _fast_password_hashing(settings):
    """Password hashing is slow ON PURPOSE (it makes stolen hashes costly to crack).
    Tests don't need that protection, so they use a fast hasher; production doesn't."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
