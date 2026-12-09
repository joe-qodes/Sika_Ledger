"""The posting service: the only way money moves in Sika Ledger.

Every transfer, cash-in, fee or reversal ends up as one call to post_entry().
Keeping a single entry point means the rules are checked in one place.

Checks happen in two layers (ADR-0004):
- here, in Python, to give clear, specific errors that the API can turn into
  helpful responses (Bit 5);
- in PostgreSQL (migration 0002), as a backstop that no code can bypass.

KNOWN LIMITATION (fixed in Bit 4): the overdraft check reads a balance and
then writes postings. Two transfers from the same wallet running at the same
time can both read the old balance, both pass, and together overdraw it.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Sum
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
    _validate_shape(lines)

    # durable=True: this must be the outermost transaction. If post_entry were
    # called inside someone else's transaction, "returned successfully" would
    # not yet mean "committed", and the caller's later failure could undo it.
    with transaction.atomic(durable=True):
        accounts = _load_accounts(lines)
        _check_single_currency(accounts)
        net_change = _net_change_per_account(lines)
        _check_wallets_stay_non_negative(accounts, net_change)

        entry = JournalEntry.objects.create(description=description)
        Posting.objects.bulk_create(
            Posting(entry=entry, account=accounts[line.account_code], amount=line.amount)
            for line in lines
        )
    # COMMIT has happened here; PostgreSQL's deferred balance check ran just before it.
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


def _load_accounts(lines: Sequence[Line]) -> dict[str, Account]:
    codes = {line.account_code for line in lines}
    accounts = {a.code: a for a in Account.objects.filter(code__in=codes)}  # one query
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
        balance = get_balance(account)  # see KNOWN LIMITATION at the top of this file
        if balance + change < 0:
            raise InsufficientFunds(code, balance, change)


# --- Reading ----------------------------------------------------------------


def get_balance(account: Account) -> int:
    """An account's balance in pesewas: the sum of all its postings (ADR-0001)."""
    return account.postings.aggregate(total=Coalesce(Sum("amount"), 0))["total"]


def get_history(account: Account):
    """The account's postings, oldest first, each with its entry loaded."""
    return account.postings.select_related("entry").order_by("id")


def get_total_of_all_balances() -> int:
    """Sum of every posting in the ledger. INV-2 says this is always exactly 0."""
    return Posting.objects.aggregate(total=Coalesce(Sum("amount"), 0))["total"]
