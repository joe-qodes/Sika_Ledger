"""The posting service: the only way money moves in Sika Ledger.

Every transfer, cash-in, fee or reversal ends up as one call to post_entry().
Keeping a single entry point means the rules are checked in one place.

Checks happen in two layers (ADR-0004):
- here, in Python, to give clear, specific errors that the API can turn into
  helpful responses (Bit 5);
- in PostgreSQL (migrations 0002 and 0003), as a backstop that no code can bypass.

Concurrency (Bit 4, ADR-0006): post_entry locks the rows of every account it
touches (SELECT ... FOR UPDATE) before checking balances, and holds the locks
until COMMIT. A second request for the same wallet waits, then sees the new
balance. Rows are locked in id order so two requests can never each hold a
lock the other needs (a deadlock).
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from django.db import transaction
from django.db.models import F, Sum
from django.db.models.functions import Coalesce

from .models import Account, JournalEntry, Posting

# --- Errors -----------------------------------------------------------------


class LedgerError(Exception):
    """Base class for every rule violation the posting service reports."""


class InvalidEntry(LedgerError):
    """The entry is malformed: too few lines, a bad amount, or it doesn't balance."""


class UnknownAccount(LedgerError):
    """A line refers to an account code that doesn't exist."""


class CurrencyMismatch(LedgerError):
    """The entry's accounts don't all use the same currency."""


class InsufficientFunds(LedgerError):
    """The entry would take a customer wallet below zero (INV-3)."""

    def __init__(self, account_code: str, balance: int, change: int):
        self.account_code = account_code
        self.balance = balance
        self.change = change
        super().__init__(
            f"{account_code} has {balance} pesewas; this entry would change it by {change}"
        )


# --- Input ----------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    """One line of an entry: an account code and a signed amount in pesewas."""

    account_code: str
    amount: int


# --- Writing ----------------------------------------------------------------


def post_entry(description: str, lines: Sequence[Line]) -> JournalEntry:
    """Record one balanced journal entry atomically, or raise a LedgerError.

    On success, the entry is committed by the time this function returns.
    On any error, nothing at all is written.
    """
    # durable=True: this must be the outermost transaction. If post_entry were
    # called inside someone else's transaction, "returned successfully" would
    # not yet mean "committed", and the caller's later failure could undo it.
    with transaction.atomic(durable=True):
        entry = record_entry(description, lines)
    # COMMIT has happened here: the deferred balance check ran, and the row locks are released.
    return entry


def record_entry(description: str, lines: Sequence[Line]) -> JournalEntry:
    """Write an entry as part of a transaction the CALLER controls (ADR-0007).

    For code that must commit the entry together with other rows, such as the
    API saving an idempotency record. The caller owns the outermost
    transaction.atomic(durable=True), so "committed" still means "committed".
    Everything else should call post_entry().
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("record_entry() must run inside transaction.atomic()")

    _validate_shape(lines)
    accounts = _lock_accounts(lines)
    _check_single_currency(accounts)
    net_change = _net_change_per_account(lines)
    _check_wallets_stay_non_negative(accounts, net_change)

    entry = JournalEntry.objects.create(description=description)
    # One INSERT statement for all postings; the database trigger then adds
    # their net amounts to the cached balances (migration 0003).
    Posting.objects.bulk_create(
        Posting(entry=entry, account=accounts[line.account_code], amount=line.amount)
        for line in lines
    )
    return entry


def _validate_shape(lines: Sequence[Line]) -> None:
    if len(lines) < 2:
        raise InvalidEntry(f"an entry needs at least 2 lines, got {len(lines)}")
    for line in lines:
        # bool is a subclass of int in Python (True == 1), so reject it explicitly.
        if not isinstance(line.amount, int) or isinstance(line.amount, bool):
            raise InvalidEntry(
                f"amount for {line.account_code} must be an integer number of pesewas, "
                f"got {line.amount!r}"
            )
        if line.amount == 0:
            raise InvalidEntry(f"amount for {line.account_code} must not be zero")
    total = sum(line.amount for line in lines)
    if total != 0:
        raise InvalidEntry(f"entry is unbalanced: lines sum to {total} pesewas, not 0")


def _lock_accounts(lines: Sequence[Line]) -> dict[str, Account]:
    """Load and lock every account in the entry, in id order, with one query.

    SELECT ... FOR UPDATE ORDER BY id: PostgreSQL locks the rows one by one in
    id order. Another request that needs any of them waits until we commit.
    The balances read here are therefore current, and stay current until then.
    """
    codes = {line.account_code for line in lines}
    locked = Account.objects.select_for_update().filter(code__in=codes).order_by("id")
    accounts = {a.code: a for a in locked}
    missing = sorted(codes - accounts.keys())
    if missing:
        raise UnknownAccount(f"unknown account(s): {', '.join(missing)}")
    return accounts


def _check_single_currency(accounts: dict[str, Account]) -> None:
    currencies = {a.currency for a in accounts.values()}
    if len(currencies) > 1:
        raise CurrencyMismatch(f"entry mixes currencies: {', '.join(sorted(currencies))}")


def _net_change_per_account(lines: Sequence[Line]) -> dict[str, int]:
    # The same account may appear on several lines; what matters is the total change.
    net: dict[str, int] = defaultdict(int)
    for line in lines:
        net[line.account_code] += line.amount
    return net


def _check_wallets_stay_non_negative(
    accounts: dict[str, Account], net_change: dict[str, int]
) -> None:
    for code, change in net_change.items():
        account = accounts[code]
        if change >= 0 or account.may_go_negative:
            continue
        # account.balance was read under a row lock, so no one else can change it now.
        if account.balance + change < 0:
            raise InsufficientFunds(code, account.balance, change)


# --- Reading ----------------------------------------------------------------


def get_balance(account: Account) -> int:
    """An account's current balance in pesewas, read fresh from the database.

    Uses the cached balance column (one row read), not the account object's
    in-memory value, which may be out of date.
    """
    return Account.objects.values_list("balance", flat=True).get(pk=account.pk)


def compute_balance_from_postings(account: Account) -> int:
    """The balance recomputed from scratch: the sum of all postings (ADR-0001)."""
    return account.postings.aggregate(total=Coalesce(Sum("amount"), 0))["total"]


def find_balance_mismatches() -> list[tuple[str, int, int]]:
    """Accounts whose cached balance differs from the sum of their postings.

    Should always return []. Returns (code, cached, computed) for any account
    that disagrees; a non-empty result means a bug, to be investigated at once.
    """
    rows = (
        Account.objects.annotate(computed=Coalesce(Sum("postings__amount"), 0))
        .exclude(balance=F("computed"))
        .values_list("code", "balance", "computed")
    )
    return list(rows)


def get_history(account: Account):
    """The account's postings, oldest first, each with its entry loaded."""
    return account.postings.select_related("entry").order_by("id")


def get_total_of_all_balances() -> int:
    """Sum of every posting in the ledger. INV-2 says this is always exactly 0."""
    return Posting.objects.aggregate(total=Coalesce(Sum("amount"), 0))["total"]
