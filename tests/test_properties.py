"""Property-based tests (NFR-1, Bit 14): invariants hold for ANY sequence of operations.

Example tests check situations we thought of. Here Hypothesis invents the
situations: random cash-ins, transfers (often too large), and transfers left
in flight then completed or reversed, in random order. Beside the real
ledger, the test keeps a tiny MODEL in plain dictionaries. After every
sequence, the real ledger must match the model and every invariant must hold.

When a property fails, Hypothesis shrinks the sequence to the shortest one
that still fails, and prints it: a ready-made bug report.
"""

import pytest
from django.db import connection
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

from ledger.models import Account, AccountKind
from ledger.services import (
    Line,
    find_balance_mismatches,
    get_balance,
    get_total_of_all_balances,
    post_entry,
)
from tests.helpers import new_transfer
from transfers.services import (
    complete,
    find_suspense_mismatch,
    process_internal_transfer,
    reserve,
    reverse,
    suspense_accounts,
)

WALLETS = ["wallet:ama", "wallet:kofi"]
amounts = st.integers(min_value=1, max_value=15_000)  # up to GHS 150: often more than a balance
# Bugs hide at boundaries, and random amounts almost never land on one: a first
# version of this test MISSED a planted off-by-one. So half the time the amount
# is "the source's balance, plus or minus 2": exactly enough, one too many...
transfer_amount = st.one_of(
    st.tuples(st.just("fixed"), amounts),
    st.tuples(st.just("balance+"), st.integers(min_value=-2, max_value=2)),
)
wallet_pair = st.permutations(WALLETS)

operation = st.one_of(
    st.tuples(st.just("cash_in"), st.sampled_from(WALLETS), amounts),
    st.tuples(st.just("transfer"), wallet_pair, transfer_amount),
    st.tuples(st.just("reserve"), wallet_pair, transfer_amount),
    st.tuples(st.just("finish"), st.integers(min_value=0, max_value=50), st.booleans()),
)


def assert_invariants():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT entry_id FROM ledger_posting GROUP BY entry_id HAVING sum(amount) <> 0"
        )
        assert cursor.fetchall() == [], "INV-1: an entry doesn't balance"
    assert get_total_of_all_balances() == 0, "INV-2"
    for wallet in Account.objects.filter(kind=AccountKind.CUSTOMER_WALLET):
        assert wallet.balance >= 0, f"INV-3: {wallet.code} is negative"
    assert find_balance_mismatches() == [], "a cached balance differs from its postings"
    assert find_suspense_mismatch() is None, "INV-7"
    for shard in suspense_accounts():
        assert shard.balance >= 0, f"{shard.code} is negative: money stranded"


@pytest.mark.django_db
@hypothesis_settings(
    max_examples=60,
    deadline=None,  # database calls vary in speed; we test correctness here, not timing
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(operations=st.lists(operation, min_size=1, max_size=12))
def test_the_ledger_always_agrees_with_a_simple_model(accounts, settings, operations):
    # Velocity limits are tested elsewhere; here they would only hide paths.
    settings.VELOCITY_LIMITS = {"daily_amount": 10**12, "hourly_count": 10**9}
    # Examples share one database, so the model starts from whatever is there now.
    model = {code: get_balance(Account.objects.get(code=code)) for code in WALLETS}
    in_flight = []  # (transfer id, source, destination, amount)

    for op in operations:
        if op[0] == "cash_in":
            _, wallet, amount = op
            post_entry("cash in", [Line("settlement:agent-network", -amount), Line(wallet, amount)])
            model[wallet] += amount

        elif op[0] in ("transfer", "reserve"):
            kind, (source, destination), (how, value) = op
            amount = value if how == "fixed" else max(1, model[source] + value)
            transfer = new_transfer(amount=amount, source=source, destination=destination)
            enough = model[source] >= amount  # the MODEL decides; the ledger must agree
            result = (process_internal_transfer if kind == "transfer" else reserve)(transfer.id)

            if not enough:
                assert result.state == "failed" and result.failure_reason == "insufficient_funds"
                continue
            assert result.state == ("completed" if kind == "transfer" else "reserved")
            model[source] -= amount
            if kind == "transfer":
                model[destination] += amount
            else:
                in_flight.append((transfer.id, source, destination, amount))

        elif op[0] == "finish" and in_flight:
            _, index, deliver = op
            transfer_id, source, destination, amount = in_flight.pop(index % len(in_flight))
            if deliver:
                assert complete(transfer_id).state == "completed"
                model[destination] += amount
            else:
                assert reverse(transfer_id, reason="property test").state == "reversed"
                model[source] += amount

    assert {code: get_balance(Account.objects.get(code=code)) for code in WALLETS} == model
    assert_invariants()

    # Leave nothing in flight for the next example (INV-6: everything finishes).
    for transfer_id, *_ in in_flight:
        reverse(transfer_id, reason="cleanup")
    assert_invariants()
