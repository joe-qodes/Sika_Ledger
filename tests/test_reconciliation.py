"""Tests for reconciliation (Bit 10): our payouts vs. the provider's settlement report.

Each test makes our records and the provider's disagree in one realistic
way, and checks reconciliation finds exactly that difference, no more.
"""

from datetime import UTC, datetime, timedelta
from io import StringIO

import httpx
import pytest
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from ledger.services import Line, post_entry
from providers.client import CreditResult, Outcome
from providers.payouts import dispatch, finish, record_result
from reconciliation.models import BreakKind, SettlementReport
from reconciliation.services import (
    ReportFormatError,
    fetch_report,
    import_report,
    parse_report,
    reconcile,
)
from tests.test_payouts import UNKNOWN_NUMBER, new_payout, set_chaos

TODAY = datetime.now(UTC).date()
YESTERDAY = TODAY - timedelta(days=1)
HEADER = "reference,provider_reference,account_number,amount,currency,status,processed_at\n"


def import_day(day=TODAY):
    return import_report("volta-wallet", day, fetch_report("volta-wallet", day))


def tamper(provider, transfer, **change):
    httpx.patch(f"{provider.base_url}/_credits/{transfer.id}", json=change).raise_for_status()


def paid_payouts(count=3):
    transfers = [new_payout(amount=1_000 + i) for i in range(count)]
    for t in transfers:
        dispatch(t.id)
    return transfers


def breaks(run):
    return sorted(run.breaks.values_list("kind", "reference", "our_amount", "their_amount"))


# --- Agreement ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_clean_day_matches_everything(volta, ama_has_100):
    paid_payouts(3)
    dispatch(new_payout(amount=500, account=UNKNOWN_NUMBER).id)  # rejected: not in the report

    report = import_day()
    run = reconcile("volta-wallet")

    assert report.line_count == 3
    assert (run.matched, run.breaks_found, run.awaiting_report) == (3, 0, 0)
    assert run.our_total == run.their_total == run.settlement_balance == 3_003


@pytest.mark.django_db
def test_importing_the_same_file_twice_stores_it_once(volta, ama_has_100):
    paid_payouts(1)
    raw = fetch_report("volta-wallet", TODAY)

    first = import_report("volta-wallet", TODAY, raw)
    second = import_report("volta-wallet", TODAY, raw)

    assert first.pk == second.pk
    assert SettlementReport.objects.count() == 1
    assert first.lines.count() == 1


@pytest.mark.django_db
def test_a_payout_reported_on_another_day_still_matches(volta, ama_has_100):
    [transfer] = paid_payouts(1)
    tamper(volta, transfer, processed_on=YESTERDAY.isoformat())  # the provider's business day

    import_day(TODAY)  # doesn't contain it
    assert reconcile("volta-wallet").awaiting_report == 1  # not a break: just not seen yet

    import_day(YESTERDAY)
    run = reconcile("volta-wallet")
    assert (run.matched, run.breaks_found) == (1, 0)  # matched by reference, not by date


# --- One kind of disagreement per test -------------------------------------------------------


@pytest.mark.django_db
def test_provider_paid_a_different_amount(volta, ama_has_100):
    [transfer] = paid_payouts(1)
    tamper(volta, transfer, amount=950)  # e.g. a fee deducted without telling us

    import_day()
    run = reconcile("volta-wallet")

    assert breaks(run) == [(BreakKind.AMOUNT_MISMATCH, str(transfer.id), 1_000, 950)]
    assert run.matched == 0


@pytest.mark.django_db
def test_provider_paid_but_we_refunded_the_sender(volta, ama_has_100):
    """The Bit 9 experiment's bug: treating 'unknown' as 'rejected'. Here it is caught."""
    set_chaos(volta, fail_after_rate=1.0)  # credits Kofi, then answers 500
    transfer = new_payout()
    dispatch(transfer.id)
    # A buggy worker (or a hasty operator) decides "no answer means no":
    finish(record_result(transfer.id, CreditResult(Outcome.REJECTED, "guess"), kind="send"))

    import_day()
    run = reconcile("volta-wallet")

    assert breaks(run) == [(BreakKind.PAID_BUT_REVERSED, str(transfer.id), 3_000, 3_000)]
    assert run.their_total - run.our_total == 3_000  # exactly the money lost


@pytest.mark.django_db
def test_provider_paid_while_we_are_still_waiting(volta, ama_has_100):
    set_chaos(volta, fail_after_rate=1.0)
    transfer = new_payout()
    dispatch(transfer.id)  # UNKNOWN; recovery hasn't run yet

    import_day()
    run = reconcile("volta-wallet")

    [found] = run.breaks.all()
    assert found.kind == BreakKind.PAID_BUT_NOT_COMPLETED
    assert not found.is_critical  # recovery will resolve it; the report is extra evidence


@pytest.mark.django_db
def test_provider_paid_something_we_never_sent(volta, ama_has_100):
    phantom = {"reference": "not-ours", "account_number": "0241234567", "amount": 7_000}
    response = httpx.post(f"{volta.base_url}/_credits/phantom", json=phantom | {"currency": "GHS"})
    response.raise_for_status()

    import_day()
    run = reconcile("volta-wallet")

    assert breaks(run) == [(BreakKind.UNKNOWN_TO_US, "not-ours", None, 7_000)]


@pytest.mark.django_db
def test_we_completed_but_the_provider_has_no_record_after_the_grace_period(volta, ama_has_100):
    [transfer] = paid_payouts(1)
    tamper(volta, transfer, forget=True)  # lost or reversed on the provider's side
    import_day()

    soon = reconcile("volta-wallet")
    later = reconcile("volta-wallet", now=timezone.now() + timedelta(days=3))

    assert (soon.awaiting_report, soon.breaks_found) == (1, 0)  # may be in tomorrow's report
    assert breaks(later) == [(BreakKind.MISSING_AT_PROVIDER, str(transfer.id), 1_000, None)]


@pytest.mark.django_db
def test_the_same_reference_reported_twice(volta, ama_has_100):
    [transfer] = paid_payouts(1)
    line = f"{transfer.id},volta-wallet-a,0241234567,1000,GHS,credited,{TODAY}T09:00:00+00:00\n"
    duplicate = line.replace("volta-wallet-a", "volta-wallet-b")
    import_report("volta-wallet", TODAY, HEADER + line + duplicate)

    run = reconcile("volta-wallet")

    assert breaks(run) == [(BreakKind.DUPLICATE_IN_REPORT, str(transfer.id), None, 2_000)]


@pytest.mark.django_db
def test_a_change_to_our_own_settlement_account_is_caught(volta, ama_has_100):
    paid_payouts(1)
    # Someone posts a manual adjustment to the provider's settlement account.
    post_entry(
        "manual adjustment",
        [Line("settlement:volta-wallet", 500), Line("settlement:agent-network", -500)],
    )
    import_day()

    run = reconcile("volta-wallet")

    assert breaks(run) == [(BreakKind.LEDGER_INCONSISTENT, "", 1_000, 1_500)]


@pytest.mark.django_db
def test_a_corrected_report_replaces_the_old_version(volta, ama_has_100):
    [transfer] = paid_payouts(1)
    tamper(volta, transfer, amount=950)
    import_day()
    assert reconcile("volta-wallet").breaks_found == 1

    tamper(volta, transfer, amount=1_000)  # the provider fixes its report and re-sends it
    import_day()
    run = reconcile("volta-wallet")

    assert (run.matched, run.breaks_found) == (1, 0)
    assert SettlementReport.objects.count() == 2  # the old version is kept, as evidence


@pytest.mark.django_db
def test_matching_totals_can_hide_two_errors(volta, ama_has_100):
    """Why we compare line by line: two mistakes can cancel out in the totals."""
    first, second = paid_payouts(2)  # 1,000 + 1,001
    tamper(volta, second, forget=True)  # the provider lost one payout...
    tamper(volta, first, amount=2_001)  # ...and over-reports the other by the same amount
    import_day()

    run = reconcile("volta-wallet", now=timezone.now() + timedelta(days=3))

    assert run.our_total == run.their_total == 2_001  # the totals look perfect
    assert [kind for kind, *_ in breaks(run)] == [
        BreakKind.AMOUNT_MISMATCH,
        BreakKind.MISSING_AT_PROVIDER,
    ]


# --- Strict parsing ------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "raw, message",
    [
        ("ref,amount\nx,1\n", "unexpected columns"),
        (HEADER + "r1,p1,024,30.00,GHS,credited,2026-12-09T09:00:00+00:00\n", "line 2: amount"),
        (HEADER + ",p1,024,3000,GHS,credited,2026-12-09T09:00:00+00:00\n", "line 2: reference"),
        (
            HEADER
            + "r1,p1,024,3000,GHS,credited,2026-12-09T09:00:00+00:00\n"
            + "r2,p2,024,3000,GHS,pending,2026-12-09T09:00:00+00:00\n",
            "line 3: unknown status",
        ),
        (HEADER + "r1,p1,024,3000,GHS,credited,yesterday\n", "line 2"),
    ],
)
def test_a_bad_file_is_rejected_whole(raw, message):
    with pytest.raises(ReportFormatError, match=message):
        import_report("volta-wallet", TODAY, raw)
    assert not SettlementReport.objects.exists()  # nothing half-imported


def test_parsing_a_good_line():
    [line] = parse_report(HEADER + "r1,p1,0241234567,3000,GHS,credited,2026-12-09T09:00:00+00:00\n")
    assert line["amount"] == 3_000
    assert line["line_number"] == 2


# --- Evidence can't be edited, and the command alerts ------------------------------------------


@pytest.mark.django_db
def test_reports_and_results_are_append_only(volta, ama_has_100):
    paid_payouts(1)
    import_day()
    reconcile("volta-wallet")

    for sql in [
        "UPDATE reconciliation_reportline SET amount = 1",
        "UPDATE reconciliation_reconciliationrun SET matched = 99",
        "DELETE FROM reconciliation_settlementreport",
    ]:
        with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql)


@pytest.mark.django_db
def test_the_command_reports_and_fails_on_critical_breaks(volta, ama_has_100):
    [transfer] = paid_payouts(1)
    out = StringIO()
    call_command("reconcile", provider="volta-wallet", stdout=out)
    assert "Matched 1, awaiting report 0, breaks 0" in out.getvalue()

    tamper(volta, transfer, amount=950)
    out = StringIO()
    with pytest.raises(CommandError, match="1 critical break"):
        call_command("reconcile", provider="volta-wallet", stdout=out)
    assert "CRITICAL amount_mismatch" in out.getvalue()
