"""Tests for the ledger data model and the database rules that protect it.

Each test tries to break an invariant from docs/notes/bit-00-foundations.md
and checks that PostgreSQL refuses. The rules live in the database, so these
tests use the ORM directly, the way a buggy piece of code might.

Two kinds of test appear here:

- @pytest.mark.django_db: the test runs inside a transaction that is rolled
  back at the end. Fast, but the transaction never COMMITs, so the deferred
  "entry must balance" check never runs.
- @pytest.mark.django_db(transaction=True): the test really commits. Needed
  to test the deferred check, which only runs at COMMIT. Slower, because the
  tables are emptied after each such test.
"""

import pytest
from django.db import DataError, IntegrityError, transaction
from django.db.models import ProtectedError

from ledger.models import Account, AccountKind, JournalEntry, Posting
from ledger.services import find_balance_mismatches


def write_entry(description, lines):
    """Create an entry and its postings in one transaction. `lines` is [(account, amount)]."""
    with transaction.atomic():
        entry = JournalEntry.objects.create(description=description)
        for account, amount in lines:
            Posting.objects.create(entry=entry, account=account, amount=amount)
    return entry


# --- Row-level rules (checked immediately) ---------------------------------


@pytest.mark.django_db
def test_posting_amount_cannot_be_zero(accounts):
    # The entry gets two valid postings first. At the end of every test, Django
    # runs all deferred checks (SET CONSTRAINTS ALL IMMEDIATE), so an entry left
    # without postings would fail the "entry must balance" rule at teardown.
    entry = write_entry("valid", [(accounts["agents"], -100), (accounts["ama"], 100)])
    with pytest.raises(IntegrityError, match="posting_amount_nonzero"), transaction.atomic():
        Posting.objects.create(entry=entry, account=accounts["ama"], amount=0)


@pytest.mark.django_db
def test_account_kind_must_be_known():
    with pytest.raises(IntegrityError, match="account_kind_valid"), transaction.atomic():
        Account.objects.create(code="x", name="x", kind="piggy_bank")


@pytest.mark.django_db
@pytest.mark.parametrize("currency", ["ghs", "GH", "12A", "G S"])
def test_account_currency_must_be_three_capital_letters(currency):
    with pytest.raises(IntegrityError, match="currency"), transaction.atomic():
        Account.objects.create(
            code="x", name="x", kind=AccountKind.CUSTOMER_WALLET, currency=currency
        )


@pytest.mark.django_db
def test_account_currency_longer_than_three_characters_is_rejected():
    # The column is VARCHAR(3), so PostgreSQL rejects a longer value as a
    # DataError before the format check even runs.
    with pytest.raises(DataError), transaction.atomic():
        Account.objects.create(
            code="x", name="x", kind=AccountKind.CUSTOMER_WALLET, currency="GHS1"
        )


@pytest.mark.django_db
def test_account_codes_are_unique(accounts):
    with pytest.raises(IntegrityError), transaction.atomic():
        Account.objects.create(code="wallet:ama", name="Duplicate", kind="customer_wallet")


@pytest.mark.django_db
def test_only_customer_wallets_are_forbidden_from_going_negative(accounts):
    assert accounts["ama"].may_go_negative is False
    assert accounts["agents"].may_go_negative is True
    assert accounts["fees"].may_go_negative is True


# --- Append-only rules (INV-4) ---------------------------------------------


@pytest.fixture
def cash_in(accounts):
    """A valid entry: Ama cashes in GHS 100.00 at an agent."""
    return write_entry("cash in", [(accounts["agents"], -10_000), (accounts["ama"], 10_000)])


@pytest.mark.django_db
def test_posting_cannot_be_updated(cash_in):
    posting = cash_in.postings.first()
    posting.amount = 999
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        posting.save()


@pytest.mark.django_db
def test_posting_cannot_be_updated_in_bulk(cash_in):
    # queryset.update() skips model methods entirely; only the database can stop it.
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        Posting.objects.filter(entry=cash_in).update(amount=1)


@pytest.mark.django_db
def test_posting_cannot_be_deleted(cash_in):
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        Posting.objects.filter(entry=cash_in).delete()


@pytest.mark.django_db
def test_entry_cannot_be_edited(cash_in):
    cash_in.description = "something else"
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        cash_in.save()


@pytest.mark.django_db
def test_entry_with_postings_cannot_be_deleted(cash_in):
    # Django's on_delete=PROTECT refuses before the database is even asked.
    with pytest.raises(ProtectedError):
        cash_in.delete()


@pytest.mark.django_db
def test_account_with_postings_cannot_be_deleted(cash_in, accounts):
    with pytest.raises(ProtectedError):
        accounts["ama"].delete()


@pytest.mark.django_db
def test_account_name_can_change_but_currency_and_kind_cannot(accounts):
    ama = accounts["ama"]
    ama.name = "Ama Mensah-Owusu"
    ama.save()  # allowed: a display name is not part of the account's identity

    ama.currency = "USD"
    with pytest.raises(IntegrityError, match="cannot be changed"), transaction.atomic():
        ama.save()

    ama.refresh_from_db()
    ama.kind = AccountKind.SETTLEMENT
    with pytest.raises(IntegrityError, match="cannot be changed"), transaction.atomic():
        ama.save()


# --- Balanced entries at COMMIT (INV-1) -------------------------------------


@pytest.mark.django_db(transaction=True)
def test_balanced_entry_commits(accounts):
    entry = write_entry(
        "Agent pays Kofi 30, plus 1 fee",
        [(accounts["agents"], -3_100), (accounts["kofi"], 3_000), (accounts["fees"], 100)],
    )
    assert entry.postings.count() == 3


@pytest.mark.django_db(transaction=True)
def test_unbalanced_entry_is_rolled_back_completely(accounts):
    with pytest.raises(IntegrityError, match="unbalanced: postings sum to 500"):
        write_entry(
            "bug: credit too big", [(accounts["agents"], -2_000), (accounts["kofi"], 2_500)]
        )

    # Atomicity: neither the entry nor any of its postings was saved.
    assert JournalEntry.objects.count() == 0
    assert Posting.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_entry_with_single_posting_is_rejected(accounts):
    with pytest.raises(IntegrityError, match="at least 2 are required"):
        write_entry("one-sided", [(accounts["ama"], 1_000)])


@pytest.mark.django_db(transaction=True)
def test_entry_with_no_postings_is_rejected(accounts):
    with pytest.raises(IntegrityError, match="has 0 posting"):
        write_entry("empty", [])


@pytest.mark.django_db(transaction=True)
def test_entry_cannot_mix_currencies(accounts):
    usd_bank = Account.objects.create(
        code="settlement:usd-bank", name="USD bank", kind=AccountKind.SETTLEMENT, currency="USD"
    )
    with pytest.raises(IntegrityError, match="mixes 2 currencies"):
        write_entry("bad FX", [(usd_bank, -1_000), (accounts["kofi"], 1_000)])


@pytest.mark.django_db(transaction=True)
def test_one_bad_entry_does_not_affect_earlier_good_ones(accounts):
    write_entry("good", [(accounts["agents"], -5_000), (accounts["ama"], 5_000)])
    with pytest.raises(IntegrityError):
        write_entry("bad", [(accounts["ama"], -100), (accounts["kofi"], 99)])

    assert JournalEntry.objects.count() == 1
    assert Posting.objects.count() == 2


# --- Cached balances (Bit 4, migration 0003) --------------------------------


@pytest.mark.django_db
def test_cached_balance_follows_postings(accounts):
    write_entry("cash in", [(accounts["agents"], -10_000), (accounts["ama"], 10_000)])

    for account in accounts.values():
        account.refresh_from_db()
    assert accounts["ama"].balance == 10_000
    assert accounts["agents"].balance == -10_000
    assert find_balance_mismatches() == []


@pytest.mark.django_db
def test_wallet_overdraft_is_refused_by_the_database_itself(accounts):
    # Raw ORM writes skip the posting service entirely; the CHECK constraint
    # on the cached balance still refuses to take a wallet below zero (INV-3).
    with pytest.raises(IntegrityError, match="wallet_balance_non_negative"):
        write_entry("overdraft", [(accounts["ama"], -1), (accounts["kofi"], 1)])


@pytest.mark.django_db
def test_postings_in_one_statement_are_applied_as_a_net_change(accounts):
    # -500 then +500 on an empty wallet: row by row it would dip to -500, but
    # the trigger applies one INSERT statement's postings together, as net 0.
    with transaction.atomic():
        entry = JournalEntry.objects.create(description="net zero for Ama")
        Posting.objects.bulk_create(
            [
                Posting(entry=entry, account=accounts["ama"], amount=-500),
                Posting(entry=entry, account=accounts["ama"], amount=500),
            ]
        )
    accounts["ama"].refresh_from_db()
    assert accounts["ama"].balance == 0


@pytest.mark.django_db
def test_balance_cannot_be_set_directly(accounts):
    with pytest.raises(IntegrityError, match="only change through postings"):
        Account.objects.filter(pk=accounts["ama"].pk).update(balance=1_000_000)


@pytest.mark.django_db
def test_new_account_must_start_at_zero():
    with pytest.raises(IntegrityError, match="must start with balance 0"), transaction.atomic():
        Account.objects.create(code="x", name="x", kind=AccountKind.SETTLEMENT, balance=500)


@pytest.mark.django_db
def test_saving_an_account_with_a_stale_balance_does_not_overwrite_it(accounts):
    ama = accounts["ama"]  # in memory: balance 0
    write_entry("cash in", [(accounts["agents"], -10_000), (ama, 10_000)])  # database: 10_000

    ama.name = "Ama M."
    ama.save()  # Account.save() leaves the balance column out of the UPDATE

    ama.refresh_from_db()
    assert (ama.name, ama.balance) == ("Ama M.", 10_000)
