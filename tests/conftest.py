"""Shared test fixtures (pytest finds this file automatically)."""

import httpx
import pytest

from ledger.models import Account, AccountKind
from ledger.services import Line, post_entry
from provider_sim.server import BackgroundProvider
from transfers.services import ensure_suspense_account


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
    """The accounts above, with GHS 100.00 cashed in to Ama, plus the suspense account."""
    post_entry("cash in", [Line("settlement:agent-network", -10_000), Line("wallet:ama", 10_000)])
    accounts["suspense"] = ensure_suspense_account()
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
