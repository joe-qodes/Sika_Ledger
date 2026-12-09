"""Tests for the posting service (ledger/services.py)."""

from unittest import mock

import pytest
from django.db import transaction

from ledger.models import Account, AccountKind, JournalEntry, Posting
from ledger.services import (
    CurrencyMismatch,
    InsufficientFunds,
    InvalidEntry,
    Line,
    UnknownAccount,
    get_balance,
    get_history,
    get_total_of_all_balances,
    post_entry,
)


def cash_in(code, pesewas):
    """Helper: a customer deposits cash with an agent."""
    return post_entry(
        f"cash in to {code}",
        [Line("settlement:agent-network", -pesewas), Line(code, pesewas)],
    )


def balances(accounts):
    return {name: get_balance(account) for name, account in accounts.items()}


# --- Successful postings ------------------------------------------------------


@pytest.mark.django_db
def test_cash_in_then_transfer_moves_money(accounts):
    cash_in("wallet:ama", 10_000)
    post_entry("Ama pays Kofi", [Line("wallet:ama", -3_000), Line("wallet:kofi", 3_000)])

    assert balances(accounts) == {"ama": 7_000, "kofi": 3_000, "agents": -10_000, "fees": 0}


@pytest.mark.django_db
def test_transfer_with_fee_uses_three_lines(accounts):
    cash_in("wallet:ama", 10_000)
    post_entry(
        "Ama pays Kofi 30.00, fee 1.00",
        [Line("wallet:ama", -3_100), Line("wallet:kofi", 3_000), Line("fees:transfer", 100)],
    )

    assert balances(accounts) == {"ama": 6_900, "kofi": 3_000, "agents": -10_000, "fees": 100}


@pytest.mark.django_db
def test_wallet_may_be_emptied_to_exactly_zero(accounts):
    cash_in("wallet:ama", 5_000)
    post_entry("spend it all", [Line("wallet:ama", -5_000), Line("wallet:kofi", 5_000)])

    assert get_balance(accounts["ama"]) == 0


@pytest.mark.django_db
def test_settlement_account_may_go_negative(accounts):
    cash_in("wallet:ama", 1_000_000)
    assert get_balance(accounts["agents"]) == -1_000_000


@pytest.mark.django_db
def test_same_account_on_several_lines_is_judged_by_its_net_change(accounts):
    # Ama has 0, but -500 and +500 on the same entry net to 0, so no overdraft.
    post_entry(
        "net zero for Ama",
        [
            Line("wallet:ama", -500),
            Line("wallet:ama", 500),
            Line("settlement:agent-network", -100),
            Line("wallet:kofi", 100),
        ],
    )
    assert get_balance(accounts["ama"]) == 0


@pytest.mark.django_db
def test_history_lists_postings_oldest_first(accounts):
    cash_in("wallet:ama", 10_000)
    post_entry("Ama pays Kofi", [Line("wallet:ama", -2_500), Line("wallet:kofi", 2_500)])

    history = [(p.entry.description, p.amount) for p in get_history(accounts["ama"])]
    assert history == [("cash in to wallet:ama", 10_000), ("Ama pays Kofi", -2_500)]


@pytest.mark.django_db
def test_all_balances_always_sum_to_zero(accounts):
    # INV-2: whatever happens, money is only moved, never created or destroyed.
    cash_in("wallet:ama", 10_000)
    cash_in("wallet:kofi", 4_000)
    post_entry(
        "a", [Line("wallet:ama", -3_100), Line("wallet:kofi", 3_000), Line("fees:transfer", 100)]
    )
    post_entry("b", [Line("wallet:kofi", -7_000), Line("wallet:ama", 7_000)])

    assert get_total_of_all_balances() == 0
    assert sum(balances(accounts).values()) == 0


# --- Rejected postings: nothing is written -------------------------------------


@pytest.fixture
def ama_has_100(accounts):
    cash_in("wallet:ama", 10_000)
    return accounts


def assert_nothing_new_written(entries_before):
    assert JournalEntry.objects.count() == entries_before


@pytest.mark.django_db
def test_overdraft_is_refused(ama_has_100):
    before = JournalEntry.objects.count()
    with pytest.raises(InsufficientFunds) as error:
        post_entry("too much", [Line("wallet:ama", -10_001), Line("wallet:kofi", 10_001)])

    assert error.value.balance == 10_000
    assert error.value.change == -10_001
    assert_nothing_new_written(before)
    assert get_balance(ama_has_100["ama"]) == 10_000


@pytest.mark.django_db
def test_unbalanced_entry_is_refused(ama_has_100):
    before = JournalEntry.objects.count()
    with pytest.raises(InvalidEntry, match="unbalanced"):
        post_entry("bug", [Line("wallet:ama", -1_000), Line("wallet:kofi", 999)])
    assert_nothing_new_written(before)


@pytest.mark.django_db
@pytest.mark.parametrize("lines", [[], [Line("wallet:ama", 100)]])
def test_entry_needs_at_least_two_lines(accounts, lines):
    with pytest.raises(InvalidEntry, match="at least 2 lines"):
        post_entry("too short", lines)


@pytest.mark.django_db
@pytest.mark.parametrize("bad_amount", [0, 10.5, "100", None, True])
def test_amount_must_be_a_nonzero_integer(ama_has_100, bad_amount):
    # Each case would otherwise sneak through: 0 is meaningless, 10.5 is a fraction
    # of a pesewa, "100" is text, and True is technically the integer 1 in Python.
    with pytest.raises(InvalidEntry):
        post_entry("bad", [Line("wallet:ama", bad_amount), Line("wallet:kofi", 100)])


@pytest.mark.django_db
def test_unknown_account_is_refused(ama_has_100):
    before = JournalEntry.objects.count()
    with pytest.raises(UnknownAccount, match="wallet:yaw"):
        post_entry("to nobody", [Line("wallet:ama", -100), Line("wallet:yaw", 100)])
    assert_nothing_new_written(before)


@pytest.mark.django_db
def test_mixed_currencies_are_refused(ama_has_100):
    Account.objects.create(
        code="wallet:ama-usd", name="Ama USD", kind=AccountKind.CUSTOMER_WALLET, currency="USD"
    )
    with pytest.raises(CurrencyMismatch):
        post_entry("bad FX", [Line("wallet:ama", -100), Line("wallet:ama-usd", 100)])


# --- Atomicity and durability -------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_crash_halfway_through_leaves_nothing_behind(accounts):
    # Simulate the process failing after the entry row is written but before
    # its postings are: the whole transaction must roll back.
    with (
        mock.patch.object(Posting.objects, "bulk_create", side_effect=RuntimeError("crash")),
        pytest.raises(RuntimeError, match="crash"),
    ):
        cash_in("wallet:ama", 10_000)

    assert JournalEntry.objects.count() == 0
    assert Posting.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_post_entry_refuses_to_run_inside_another_transaction(accounts):
    # durable=True guarantees that when post_entry returns, the money is committed.
    with pytest.raises(RuntimeError, match="durable"), transaction.atomic():
        cash_in("wallet:ama", 10_000)

    assert JournalEntry.objects.count() == 0


@pytest.mark.django_db(transaction=True)  # really outside any transaction, as in production
def test_record_entry_refuses_to_run_outside_a_transaction(accounts):
    from ledger.services import record_entry

    with pytest.raises(RuntimeError, match="inside transaction.atomic"):
        record_entry("no transaction", [Line("wallet:ama", -1), Line("wallet:kofi", 1)])
