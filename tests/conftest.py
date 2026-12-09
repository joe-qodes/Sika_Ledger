"""Shared test fixtures (pytest finds this file automatically)."""

import pytest

from ledger.models import Account, AccountKind
from ledger.services import Line, post_entry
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
